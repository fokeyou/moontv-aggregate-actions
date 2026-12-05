"""Verify playlist freshness using file history or a source Last-Modified header.

GitHub-backed files use the official commits API for the exact path and ref.
An unavailable update timestamp is a rejection, never evidence of freshness.
"""
import calendar
import concurrent.futures as cf
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request

UTC = timezone.utc
SSL_CTX = ssl.create_default_context()
MAX_READ = 200_000
CLOCK_SKEW = timedelta(minutes=5)
USER_AGENT = "TVBox-Source-Freshness/1.0"
_LOCK = threading.Lock()
_COMMIT_CACHE = {}
_HTTP_CACHE = {}
_API_RATE_LIMITED = False


def _now_utc(now=None):
    value = now if now is not None else datetime.now(UTC)
    # Explicit naive values are interpreted as UTC, never as host local time.
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def month_cutoff(now=None):
    """Return one calendar month before now in UTC, clamping the day if needed."""
    current = _now_utc(now)
    year, month = current.year, current.month - 1
    if month == 0:
        year, month = year - 1, 12
    day = min(current.day, calendar.monthrange(year, month)[1])
    return current.replace(year=year, month=month, day=day)


def _github_host(url):
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        host = (parsed.hostname or "").lower()
        return (host in ("github.com", "www.github.com", "raw.githubusercontent.com") or
                (host.endswith(".jsdelivr.net") and parsed.path.startswith("/gh/")))
    except ValueError:
        return False


def github_file_identity(url):
    """Parse common GitHub raw/blob and jsDelivr /gh/ file URL identities.

    A ref containing slashes must be URL encoded as one path component; an
    unversioned jsDelivr URL uses GitHub HEAD rather than guessing a branch.
    """
    try:
        parsed = urllib.parse.urlsplit(str(url or ""))
        if parsed.scheme.lower() not in ("http", "https"):
            return None
        host = (parsed.hostname or "").lower()
        parts = parsed.path.strip("/").split("/")
        if host == "raw.githubusercontent.com" and len(parts) >= 4:
            owner, repo, *rest = parts
        elif host in ("github.com", "www.github.com") and len(parts) >= 5 and parts[2] in ("raw", "blob"):
            owner, repo, _, *rest = parts
        elif host.endswith(".jsdelivr.net") and len(parts) >= 4 and parts[0] == "gh":
            owner = parts[1]
            repo_ref = parts[2]
            repo, has_ref, ref = repo_ref.partition("@")
            rest = [ref if has_ref else "HEAD", *parts[3:]]
        else:
            return None
        # Newer raw links may explicitly carry refs/heads/ or refs/tags/.
        if len(rest) >= 4 and rest[:2] in (["refs", "heads"], ["refs", "tags"]):
            rest = rest[2:]
        if len(rest) < 2:
            return None
        owner, repo, ref = (urllib.parse.unquote(value) for value in (owner, repo, rest[0]))
        path = urllib.parse.unquote("/".join(rest[1:]))
        if (not re.fullmatch(r"[A-Za-z0-9_.-]+", owner) or owner in (".", "..") or
                not re.fullmatch(r"[A-Za-z0-9_.-]+", repo) or repo in (".", "..") or
                not ref or not path or any(ord(char) < 32 for char in ref + path)):
            return None
        return {"owner": owner, "repo": repo, "ref": ref, "path": path}
    except (TypeError, ValueError):
        return None


def clear_cache():
    """Start a new collection run with no cached metadata or rate-limit state."""
    global _API_RATE_LIMITED
    with _LOCK:
        _COMMIT_CACHE.clear()
        _HTTP_CACHE.clear()
        _API_RATE_LIMITED = False


def _header(headers, name):
    if headers is None:
        return None
    for key, value in headers.items():
        if str(key).casefold() == name.casefold():
            return str(value).strip()
    return None


def _failure(reason, evidence):
    return {"updated": None, "reason": reason, "evidence": evidence}


def _cached(cache, key, load):
    with _LOCK:
        future = cache.get(key)
        owner = future is None
        if owner:
            future = cf.Future()
            cache[key] = future
    if owner:
        try:
            result = load()
        except Exception:
            result = _failure("verification-failed", "none")
        future.set_result(result)
    return future.result()


class _GitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or target.hostname != "api.github.com":
            # urllib normally forwards Authorization during redirects. Prevent
            # the token from leaving the official API, including HTTP downgrades.
            raise urllib.error.HTTPError(req.full_url, code, "API redirect rejected", headers, None)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_API_OPENER = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=SSL_CTX), _GitHubRedirectHandler())


def _mark_rate_limited():
    global _API_RATE_LIMITED
    with _LOCK:
        _API_RATE_LIMITED = True


def _fetch_github(identity, timeout):
    with _LOCK:
        limited = _API_RATE_LIMITED
    evidence = "github-file-commit"
    if limited:
        return _failure("github-rate-limited", evidence)
    owner = urllib.parse.quote(identity["owner"], safe="")
    repo = urllib.parse.quote(identity["repo"], safe="")
    query = urllib.parse.urlencode({"path": identity["path"], "sha": identity["ref"], "per_page": 1})
    url = f"https://api.github.com/repos/{owner}/{repo}/commits?{query}"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, headers=headers)
    try:
        with _API_OPENER.open(request, timeout=timeout) as response:
            status = response.status
            if status == 429 or (status == 403 and (
                    _header(response.headers, "X-RateLimit-Remaining") == "0" or
                    _header(response.headers, "Retry-After") is not None)):
                _mark_rate_limited()
                return _failure("github-rate-limited", evidence)
            if status != 200:
                return _failure("github-api-failed", evidence)
            raw = response.read(MAX_READ)
            if _header(response.headers, "X-RateLimit-Remaining") == "0":
                _mark_rate_limited()
    except urllib.error.HTTPError as error:
        raw = error.read(MAX_READ) if error.code == 403 else b""
        message = raw.decode("utf-8", "ignore").lower()
        if error.code == 429 or (error.code == 403 and (
                _header(error.headers, "X-RateLimit-Remaining") == "0" or
                _header(error.headers, "Retry-After") is not None or
                "rate limit" in message)):
            _mark_rate_limited()
            return _failure("github-rate-limited", evidence)
        return _failure("github-api-failed", evidence)
    except Exception:
        return _failure("github-api-failed", evidence)
    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            return _failure("github-invalid-response", evidence)
        if not data:
            return _failure("github-no-file-commits", evidence)
        stamp = data[0]["commit"]["committer"]["date"]
        if not isinstance(stamp, str):
            raise ValueError("missing file committer timestamp")
        updated = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if updated.tzinfo is None:
            raise ValueError("missing timezone")
        return {"updated": updated.astimezone(UTC), "reason": "", "evidence": evidence}
    except (ValueError, TypeError, KeyError, IndexError):
        return _failure("github-invalid-response", evidence)


def _github_metadata(identity, timeout):
    key = (identity["owner"].casefold(), identity["repo"].casefold(), identity["ref"], identity["path"])
    return _cached(_COMMIT_CACHE, key, lambda: _fetch_github(identity, timeout))


def _fetch_http_metadata(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=SSL_CTX) as response:
            if response.status != 200:
                return {"error": "http-metadata-failed"}
            return {"final_url": response.geturl(), "headers": dict(response.headers.items())}
    except Exception:
        return {"error": "http-metadata-failed"}


def _last_modified_metadata(headers):
    evidence = "http-last-modified"
    stamp = _header(headers, "Last-Modified")
    if not stamp:
        return _failure("unknown-update-time", evidence)
    try:
        updated = parsedate_to_datetime(stamp)
        if updated.tzinfo is None:
            raise ValueError("missing timezone")
        return {"updated": updated.astimezone(UTC), "reason": "", "evidence": evidence}
    except (TypeError, ValueError, OverflowError):
        return _failure("invalid-update-time", evidence)


def _decision(metadata, now):
    updated = metadata.get("updated")
    reason = metadata.get("reason") or "unknown-update-time"
    ok = False
    if updated is not None:
        if updated > now + CLOCK_SKEW:
            reason = "future-update-time"
        elif updated < month_cutoff(now):
            reason = "stale"
        else:
            ok, reason = True, "fresh"
    return {"ok": ok, "reason": reason,
            "updated_at": updated.isoformat().replace("+00:00", "Z") if updated is not None else None,
            "evidence": metadata.get("evidence", "none")}


def assess_source_freshness(url, final_url=None, headers=None, now=None, timeout=8):
    """Reject stale, future, unknown or unverifiable playlist update timestamps.

    Supplied headers describe the final playlist response. With headers=None,
    perform at most one cached HEAD request for an ordinary HTTP source. GitHub
    files always use file commits; CDN headers never substitute for API failure.
    """
    current = _now_utc(now)
    original, target = str(url or "").strip(), str(final_url or url or "").strip()
    identity = github_file_identity(target) or github_file_identity(original)
    if identity:
        return _decision(_github_metadata(identity, timeout), current)
    if _github_host(target) or _github_host(original):
        return _decision(_failure("github-identity-unknown", "github-file-commit"), current)
    try:
        parsed = urllib.parse.urlsplit(target)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError("not HTTP")
        target = urllib.parse.urldefrag(target)[0]
    except ValueError:
        return _decision(_failure("unsupported-source-url", "none"), current)
    if headers is None:
        response = _cached(_HTTP_CACHE, target, lambda: _fetch_http_metadata(target, timeout))
        if response.get("error") or "headers" not in response:
            return _decision(_failure(response.get("error", "verification-failed"), "http-last-modified"), current)
        redirected = response.get("final_url") or target
        identity = github_file_identity(redirected)
        if identity:
            return _decision(_github_metadata(identity, timeout), current)
        if _github_host(redirected):
            return _decision(_failure("github-identity-unknown", "github-file-commit"), current)
        headers = response["headers"]
    return _decision(_last_modified_metadata(headers), current)
