#!/usr/bin/env python3
"""Fetch, filter and merge MoonTV/LunaTV API subscriptions."""
from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import unicodedata
from collections import OrderedDict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "sources.json"
OUTPUT_JSON = ROOT / "config.json"
OUTPUT_BASE58 = ROOT / "full.txt"
BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BASE58_INDEX = {char: index for index, char in enumerate(BASE58_ALPHABET)}
USER_AGENT = "MoonTV-Config-Aggregator/1.0 (+GitHub Actions)"


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant: {value}")


def strict_json_loads(text: str) -> Any:
    return json.loads(text, object_pairs_hook=reject_duplicate_keys, parse_constant=reject_json_constant)


def b58decode(text: str) -> bytes:
    text = "".join(text.split())
    if not text:
        return b""
    number = 0
    for char in text:
        if char not in BASE58_INDEX:
            raise ValueError(f"invalid Base58 character: {char!r}")
        number = number * 58 + BASE58_INDEX[char]
    leading_zeroes = len(text) - len(text.lstrip("1"))
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    return bytes(leading_zeroes) + body


def b58encode(data: bytes) -> str:
    if not data:
        return ""
    number = int.from_bytes(data, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = BASE58_ALPHABET[remainder] + encoded
    leading_zeroes = len(data) - len(data.lstrip(b"\x00"))
    return "1" * leading_zeroes + encoded


def parse_subscription(raw: bytes, source_name: str) -> dict[str, Any]:
    """Accept plain JSON or the MoonTV Base58(JSON UTF-8) format."""
    text = raw.decode("utf-8-sig").strip()
    errors: list[str] = []
    candidates = [text] if text.startswith(("{", "[")) else []
    if text:
        try:
            candidates.append(b58decode(text).decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as exc:
            errors.append(str(exc))
    for candidate in candidates:
        try:
            document = strict_json_loads(candidate)
        except (json.JSONDecodeError, ValueError) as exc:
            errors.append(str(exc))
            continue
        if not isinstance(document, dict):
            errors.append("top-level JSON value is not an object")
            continue
        api_site = document.get("api_site")
        if isinstance(api_site, dict):
            return document
        errors.append("JSON object has no api_site mapping")
    raise ValueError(f"{source_name}: not a supported MoonTV JSON/Base58 subscription ({'; '.join(errors)})")


def normalized_api(api: str) -> str:
    """Canonicalize only URL differences that cannot affect an API route.

    Scheme, path spelling, repeated slashes, trailing slashes and query values are
    preserved because some providers use them for routing or signatures. Fragments
    are removed because they are never sent to an HTTP server.
    """
    parsed = urllib.parse.urlsplit(api.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("api must be an absolute http(s) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("api URL must not contain credentials")
    host = parsed.hostname.lower()
    port = parsed.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        host = f"{host}:{port}"
    path = parsed.path or "/"
    return urllib.parse.urlunsplit((scheme, host, path, parsed.query, ""))


SENSITIVE_QUERY_KEYS = {"key", "apikey", "api_key", "token", "access_token", "password", "passwd", "auth", "authorization", "secret", "sign", "signature"}


def api_has_sensitive_query(api: str) -> bool:
    try:
        query_keys = urllib.parse.parse_qsl(urllib.parse.urlsplit(api).query, keep_blank_values=True)
    except ValueError:
        return False
    return any(key.casefold() in SENSITIVE_QUERY_KEYS for key, _ in query_keys)


def searchable_text(key: str, entry: dict[str, Any]) -> str:
    parts = [unicodedata.normalize("NFKC", key)]
    def collect(value: Any) -> None:
        if isinstance(value, str):
            parts.append(unicodedata.normalize("NFKC", value))
        elif isinstance(value, dict):
            for child_key, child in value.items():
                parts.append(unicodedata.normalize("NFKC", str(child_key)))
                collect(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                collect(child)
    collect(entry)
    return " ".join(parts)


def is_excluded(key: str, entry: dict[str, Any], patterns: list[re.Pattern[str]], exclude_keys: set[str], exclude_apis: set[str]) -> bool:
    api = entry.get("api", "")
    if key.casefold() in exclude_keys:
        return True
    if isinstance(api, str):
        if api.strip().casefold() in exclude_apis:
            return True
        try:
            if normalized_api(api) in exclude_apis:
                return True
        except ValueError:
            pass
    text = searchable_text(key, entry)
    return any(pattern.search(text) for pattern in patterns)


def stable_key(key: str, api: str, existing: dict[str, Any]) -> str:
    if key not in existing:
        return key
    suffix = hashlib.sha256(api.encode("utf-8")).hexdigest()[:8]
    candidate = f"{key}_{suffix}"
    counter = 2
    while candidate in existing:
        candidate = f"{key}_{suffix}_{counter}"
        counter += 1
    return candidate


def fetch_bytes(url: str, timeout: int, max_bytes: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/plain,*/*"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"response exceeds configured limit of {max_bytes} bytes")
    return data


def aggregate(config: dict[str, Any], fetcher=fetch_bytes) -> tuple[dict[str, Any], dict[str, int]]:
    timeout = int(config.get("timeout_seconds", 25))
    max_bytes = int(config.get("max_download_bytes", 5_000_000))
    sources = config.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("sources.json must define a non-empty sources list")
    raw_patterns = config.get("exclude_patterns", [])
    patterns = [re.compile(pattern, re.IGNORECASE) for pattern in raw_patterns]
    excluded_keys = {str(key).casefold() for key in config.get("exclude_keys", [])}
    excluded_apis: set[str] = set()
    for api in config.get("exclude_apis", []):
        raw_api = str(api).strip()
        excluded_apis.add(raw_api.casefold())
        try:
            excluded_apis.add(normalized_api(raw_api))
        except ValueError:
            pass

    candidates: list[tuple[str, dict[str, Any], str, str]] = []
    adult_api_ids: set[str] = set()
    stats = {"sources_ok": 0, "sources_failed": 0, "entries_seen": 0, "excluded_adult": 0, "excluded_invalid": 0, "duplicates": 0, "included": 0}
    failures: list[str] = []

    for source in sources:
        if not isinstance(source, dict):
            stats["sources_failed"] += 1
            failures.append("source entry must be an object")
            continue
        name = str(source.get("name") or source.get("url") or "unnamed source")
        url = source.get("url")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            stats["sources_failed"] += 1
            failures.append(f"{name}: source URL must use http(s)")
            continue
        try:
            document = parse_subscription(fetcher(url, timeout, max_bytes), name)
        except (OSError, urllib.error.URLError, TimeoutError, ValueError, UnicodeError) as exc:
            stats["sources_failed"] += 1
            failures.append(str(exc))
            print(f"WARN: {exc}", file=sys.stderr)
            continue
        stats["sources_ok"] += 1
        for key, entry in document["api_site"].items():
            stats["entries_seen"] += 1
            if not isinstance(key, str) or not isinstance(entry, dict):
                stats["excluded_invalid"] += 1
                continue
            api = entry.get("api")
            identity = None
            if isinstance(api, str):
                try:
                    identity = normalized_api(api)
                except (ValueError, UnicodeError):
                    pass
            excluded_by_rule = is_excluded(key, entry, patterns, excluded_keys, excluded_apis)
            if excluded_by_rule:
                stats["excluded_adult"] += 1
                # If any alias marks an API as adult, suppress every duplicate alias too.
                if identity:
                    adult_api_ids.add(identity)
                continue
            if identity is None or api_has_sensitive_query(api):
                stats["excluded_invalid"] += 1
                continue
            candidates.append((key, entry, api, identity))

    # Apply adult API blocks after all inputs are examined, so a later 18+ alias
    # cannot leave an earlier safe-looking duplicate in the published output.
    merged: OrderedDict[str, dict[str, Any]] = OrderedDict()
    seen_apis: set[str] = set()
    for key, entry, api, identity in candidates:
        if identity in adult_api_ids:
            stats["excluded_adult"] += 1
            continue
        if identity in seen_apis:
            stats["duplicates"] += 1
            continue
        seen_apis.add(identity)
        output_key = stable_key(key, api, merged)
        merged[output_key] = entry
        stats["included"] += 1

    minimum_sources = int(config.get("min_sources_ok", 1))
    if stats["sources_ok"] < minimum_sources:
        raise RuntimeError(
            f"Only {stats['sources_ok']} source(s) succeeded; at least {minimum_sources} required. "
            "Refusing to overwrite published output. " + " | ".join(failures)
        )
    minimum_entries = int(config.get("min_entries", 1))
    if len(merged) < minimum_entries:
        raise RuntimeError(
            f"Only {len(merged)} valid API entries remain; at least {minimum_entries} required. "
            "Refusing to publish a possibly incomplete config."
        )
    return {"cache_time": 7200, "api_site": merged}, stats


def main() -> int:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    result, stats = aggregate(config)
    json_bytes = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    base58_text = b58encode(json_bytes) + "\n"
    # Stage both generated files before replacing the published pair.
    json_tmp = OUTPUT_JSON.with_suffix(".json.tmp")
    base58_tmp = OUTPUT_BASE58.with_suffix(".txt.tmp")
    json_tmp.write_bytes(json_bytes)
    base58_tmp.write_text(base58_text, encoding="ascii")
    # Guard the encoding and JSON bytes before publishing.
    decoded = b58decode(base58_tmp.read_text(encoding="ascii").strip())
    if decoded != json_tmp.read_bytes():
        raise RuntimeError("Base58 output did not round-trip to the generated JSON bytes")
    json_tmp.replace(OUTPUT_JSON)
    base58_tmp.replace(OUTPUT_BASE58)
    print("Aggregation completed:")
    for name, value in stats.items():
        print(f"  {name}: {value}")
    print(f"  output: {OUTPUT_JSON.name}, {OUTPUT_BASE58.name}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
