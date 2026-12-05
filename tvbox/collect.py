"""
Standalone TVBox collector for this repository.
Expands public multi-repository sources, verifies video sites and live
playlists, and emits category catalogs plus a combined fallback configuration.
Adult and cloud-drive resources are rejected during collection and before publication.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import unicodedata
from collections import Counter, OrderedDict
from datetime import datetime, timezone

import live_freshness
from live_channels import (decode_playlist, is_chinese_channel, merge_channels, parse_playlist,
                           render_demo_txt, render_m3u)

LIVE_M3U_FILENAME = "iptv-cn.m3u"
LIVE_TXT_FILENAME = "iptv-cn.txt"
LIVE_JSON_FILENAME = "iptv-cn.json"
LIVE_M3U_URL = "https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/" + LIVE_M3U_FILENAME
LIVE_TXT_URL = "https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/" + LIVE_TXT_FILENAME
LIVE_GENERATOR = "moontv-aggregate-actions/chinese-iptv"

UA = ("Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/120.0.0.0 Mobile Safari/537.36")
# Keep normal certificate-chain and hostname verification enabled.
SSL_CTX = ssl.create_default_context()

ADULT_TOKENS = [
    "🔞", "18禁", "十八禁", "十八岁", "十八歲", "成人", "色情",
    "黄网", "黃網", "黄仓", "黃倉", "黄色", "黃色", "黄播", "黃播", "情色",
    "福利视频", "福利姬", "福利", "午夜福利", "伦理片", "倫理片", "糖心", "麻豆",
    "AV女优", "AV女優", "AV资源", "AV資源", "番号", "番號", "里番", "三级", "三級",
    "操逼", "黄片", "无码", "無碼", "裸聊", "萝莉", "蘿莉", "MissAV", "成人影视", "成人影視",
    "Pornhub", "Xvideos", "XNXX", "JavBus", "JAVLibrary", "ThisAV",
    "91porn", "pornpinoy", "18jav", "ggjav", "JAVDAY", "JAVFFM", "Jable", "AirAV",
    "AvTime", "CableAV", "Netflav", "XOJav", "JavDb", "123av", "SupJav", "RedTube", "KISSAV", "NOWAV",
    "国产AV", "國產AV", "探花AV", "AV解说", "AV解說", "女优", "女優", "乱伦", "亂倫",
    "七色谷", "淫妻录", "色岛", "色島", "好色™Tv", "涩涩", "澀澀", "18AV", "csp_Eighteen", "大炮色",
]
# Explicit age/NSFW labels can touch Chinese text or CSP key separators.
# Preserve Unicode word boundaries for ambiguous words such as xxx: normal
# upstream keys frequently use a Chinese name followed by xxx as a suffix.
ADULT_WORD_RE = re.compile(
    r"(?<![a-z0-9])(?:adult|porn|porno|sex|hentai|jav|nsfw|r18|18\+)(?![a-z0-9])|\bxxx\b",
    re.IGNORECASE,
)
# Previously inspected adult/mixed APIs remain excluded even under neutral labels.
ADULT_HOSTS = (
    "ckzy.me", "naixxzy.com", "aosikazy.com", "madouse.la", "hhzyapi.com", "155api.com",
    "souavzy.vip", "jkunzyapi.com", "lbapi9.com", "fhapi9.com", "slapibf.com", "ddapi.cc",
    "apidanaizi.com", "apilsbzy1.com", "vnzyz.com", "apilj.com", "jingpinx.com", "huosuapi.cc",
)
ADULT_HOST_RE = re.compile(
    r"(?<![a-z0-9-])(?:" + "|".join(re.escape(host) for host in ADULT_HOSTS) + r")(?![a-z0-9.-])",
    re.IGNORECASE,
)
# Exact, previously inspected rules; do not block ambiguous brand words globally.
ADULT_RULE_PATHS = ("/lib/apiv1743黑料.py", "/lib/apiv1795香蕉.py",
                    "/piaoyoulangzi/wuliao/main/nvyou.json")
DENYLIST_FILENAME = "excluded-adult-fingerprints.json"

CLOUD_TOKENS = ["网盘", "云盘", "盘搜", "盘搜索", "盤搜", "盤搜索", "百度盘", "百度网盘", "阿里云盘", "夸克网盘",
                "天翼云盘", "115网盘", "迅雷云盘", "123云盘", "蓝奏云", "pikpak", "网盘搜索", "云盘搜索",
                "云搜", "雲搜", "网盘链接", "云盘链接", "提取码", "转存", "Google Drive", "OneDrive",
                "Dropbox", "MediaFire", "Mega.nz", "AList", "WebDAV"]
CLOUD_HOSTS = ("pan.baidu.com", "yun.baidu.com", "pan.quark.cn", "drive.uc.cn",
               "cloud.189.cn", "alipan.com", "aliyundrive.com", "123pan.com",
               "115.com", "lanzou.com", "lanzoui.com", "pikpak.com",
               "pan.xunlei.com", "cloud.xunlei.com", "drive.google.com", "onedrive.live.com",
               "1drv.ms", "dropbox.com", "mega.nz", "mediafire.com")
CLOUD_WORD_RE = re.compile(
    r"\b(?:baidu\s?pan|aliyun\s?drive|quark\s?drive|pansearch|panshare|panwebshare|"
    r"xunlei\s?drive|pikpak|google\s?drive|one\s?drive|dropbox|mediafire|mega\.nz|"
    r"cloud\s?drive|cloudpan)\b|"
    r"\bcsp_(?:UuSs|XiongdiPan|MiSou|GuiGui|JuheSo|TianYiSo|PanShare|PanWebSharePT|PanSou|PanSearch|"
    r"Panta91|BixBiy|Wofox|Xxzn|Quark|Ali|UpYun|AList|WebDav)\b",
    re.IGNORECASE,
)
LIVE_TOKENS = ["直播", "频道", "电视台", "电视", "iptv", "IPTV", "Live台", "直播源", "电台",
               "卫星", "海外电视", "央卫", "卫视", "凤凰", "央视", "地方台"]
AUDIO_TOKENS = ["听书", "听小说", "小说", "音频", "音乐", "radio", "Radio", "播客",
                "相声", "评书", "有声", "畅听", "歌词", "mv", "歌曲", "歌单",
                "喜马拉雅", "蜻蜓", "追书", "阅读", "漫听", " audiobook", "Audiobook"]
GENERIC = {"自用", "直播", "电视", "影视", "接口", "线路", "综合", "影院", "采集", "源", "影视仓"}


# ---------- 基础 ----------
def normalize_url(u):
    u = (u or "").strip()
    if not u:
        return ""
    u = re.sub(r"^https?://(?:ghfast\.top|gh-proxy\.com|ghproxy\.net|ghproxy\.homeboyxu\.com"
               r"|gh\.api\.99988866\.xyz|hub\.gitmirror\.com)/", "", u)
    u = re.sub(r"^https://raw\.gitmirror\.com/", "https://raw.githubusercontent.com/", u)
    if u.startswith("http://"):
        u = "https://" + u[7:]
    m = re.match(r"^https://([^/]+)/([^/]+)/([^/]+)/([^/]+)$", u)
    if m and m.group(3) in ("master", "gh-pages"):
        u = f"https://{m.group(1)}/{m.group(3)}/main/{m.group(4)}"
    return enc_url(u).rstrip("/")


def canonical_resource_url(url):
    """Identify the HTTP resource without its client-only fragment; keep queries."""
    return normalize_url(urllib.parse.urldefrag(str(url or "").strip())[0])


def resolve_url_reference(value, base_url):
    """Resolve an HTTP URL reference against the URL that provided its config."""
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return raw
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme:
        return normalize_url(raw) if parsed.scheme in ("http", "https") else raw
    if base_url.startswith(("http://", "https://")):
        return normalize_url(urllib.parse.urljoin(base_url, raw))
    return normalize_url(raw)


def resolve_source_reference(value, base_url):
    """Resolve relative jar/ext asset paths against the source config URL."""
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return raw
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme:
        return normalize_url(raw) if parsed.scheme in ("http", "https") else raw
    is_path = (raw.startswith(("/", "./", "../", "//")) or
               bool(re.search(r"\.(?:jar|zip|json|js|py|txt|m3u8)(?:[?#;]|$)", raw, re.IGNORECASE)))
    if not is_path:
        return raw
    return resolve_url_reference(raw, base_url)


def resolve_source_references(value, base_url):
    if isinstance(value, dict):
        return {key: resolve_source_references(item, base_url) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_source_references(item, base_url) for item in value]
    return resolve_source_reference(value, base_url)


def resolve_api_reference(value, base_url):
    if not isinstance(value, str):
        return value
    raw = value.strip()
    if not raw:
        return raw
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme:
        return normalize_url(raw) if parsed.scheme in ("http", "https") else raw
    if raw.casefold().startswith("csp_"):
        return raw
    is_path = (raw.startswith(("/", "./", "../", "//")) or "/" in raw or
               bool(re.search(r"\.(?:php|json|js|xml|txt)(?:[?#]|$)", raw, re.IGNORECASE)))
    return resolve_url_reference(raw, base_url) if is_path else raw


def fetch_with_mirrors(url, timeout=15, retries=1):
    """Fetch the configured URL directly; never forward it to third-party proxies."""
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(enc_url(url), headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                final_url = r.geturl() if hasattr(r, "geturl") else url
                return r.read(), final_url
        except Exception as e:
            last = e
            if isinstance(e, (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError)):
                break
            time.sleep(0.2)
    raise last if last else RuntimeError("fetch failed: " + url)


def strip_jsonc(txt):
    out, i, n = [], 0, len(txt)
    while i < n:
        c = txt[i]
        if c in "\"'":
            q = c
            out.append(c)
            i += 1
            while i < n:
                if txt[i] == "\\" and i + 1 < n:
                    out.append(txt[i:i + 2]); i += 2; continue
                out.append(txt[i])
                if txt[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if c == "/" and i + 1 < n and txt[i + 1] == "/":
            while i < n and txt[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and txt[i + 1] == "*":
            i += 2
            while i + 1 < n and not (txt[i] == "*" and txt[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def parse_json(raw):
    txt = raw.decode("utf-8-sig", "ignore")
    try:
        return json.loads(txt)
    except Exception:
        return json.loads(strip_jsonc(txt))


def enc_url(url):
    """对 URL 的 path/query 做 UTF-8 percent-encoding，修中文路径请求报错"""
    try:
        sp = urllib.parse.urlsplit(url)
        host = sp.hostname or ""
        if ":" in host:
            host = "[" + host.strip("[]") + "]"
        else:
            try:
                host = host.encode("idna").decode()
            except Exception:
                pass
        userinfo = ""
        if sp.username is not None:
            userinfo = urllib.parse.quote(sp.username, safe="%:!$&'()*+,;=-._~")
            if sp.password is not None:
                userinfo += ":" + urllib.parse.quote(sp.password, safe="%:!$&'()*+,;=-._~")
            userinfo += "@"
        netloc = userinfo + host + (":" + str(sp.port) if sp.port else "")
        path = urllib.parse.quote(sp.path, safe="/%:@!$&'()*+,;=~-._")
        query = urllib.parse.quote(sp.query, safe="/%:@!$&'()*+,;=~-._?")
        return urllib.parse.urlunsplit((sp.scheme, netloc, path, query, sp.fragment))
    except Exception:
        return url


def site_api_url(api):
    api = (api or "").strip()
    if not api.startswith(("http://", "https://")):
        return ""
    sep = "&" if "?" in api else "?"
    if "ac=list" in api:
        return api
    return api + sep + "ac=list"


def check_jar(jar, timeout=10):
    """jar 引擎可达性（csp_ 站点靠它解析）"""
    if not jar or not jar.startswith(("http://", "https://")):
        return False
    # TVBox accepts an optional integrity annotation after the jar URL.
    jar_url = jar.split(";md5;", 1)[0]
    try:
        req = urllib.request.Request(enc_url(jar_url), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            if r.status != 200 or is_adult_text(r.geturl()):
                return False
            head = r.read(2048)
            return b"PK" in head[:4] or len(head) > 100
    except Exception:
        return False


def check_resource(url, timeout=8):
    """Check a script or other type-3 resource without parsing it as video JSON."""
    if not url or not url.startswith(("http://", "https://")):
        return False, "not-http"
    try:
        req = urllib.request.Request(enc_url(url), headers={"User-Agent": UA, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as response:
            if response.status != 200:
                return False, "http%d" % response.status
            if is_adult_text(response.geturl()):
                return False, "adult-content"
            head = response.read(8192).lstrip().lower()
            if not head:
                return False, "empty-resource"
            if head.startswith((b"<!doctype html", b"<html")):
                return False, "html-resource"
            return True, "ok-resource"
    except urllib.error.HTTPError as error:
        return False, "http%d" % error.code
    except Exception as error:
        return False, type(error).__name__


def probe_http_site(site, timeout=8):
    api = str(site.get("api") or "")
    try:
        site_type = int(site.get("type") or 0)
    except (TypeError, ValueError):
        site_type = 0
    if site_type == 3:
        result = check_resource(api, timeout)
        if result[1] == "adult-content":
            site["__content_adult"] = True
            site["__adult_rule_urls"] = [canonical_resource_url(api)]
        return result
    ok, reason, _titles = check_site(api, timeout)
    if api in SITE_ADULT:
        site["__content_adult"] = True
    return ok, reason


def check_site(api, timeout=8):
    """站点级探测：尝试多个 query 变体，任一返回真实列表即存活。
    返回 (ok, why, titles)。"""
    global SITE_INFO
    base = (api or "").strip()
    if not base.startswith(("http://", "https://")):
        return False, "not-http", []
    variants = []
    sep = "&" if "?" in base else "?"
    if "ac=" not in base:
        variants += [base + sep + "ac=list", base + sep + "ac=videolist", base + sep + "ac=detail&pg=1"]
    else:
        variants.append(base)
    for url in variants:
        try:
            req = urllib.request.Request(enc_url(url), headers={
                "User-Agent": UA, "Accept": "application/json,text/plain,*/*",
                "Referer": "https://www.google.com/"})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                if r.status != 200:
                    continue
                if is_adult_text(r.geturl()):
                    SITE_ADULT.add(api)
                    return False, "adult-content", []
                raw = r.read(120000)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            return False, "http%d" % e.code, []
        except Exception as e:
            return False, type(e).__name__, []
        try:
            txt = raw.decode("utf-8", "ignore")
            try:
                obj = json.loads(txt)
            except Exception:
                obj = json.loads(strip_jsonc(txt))
            rows = obj.get("list") if isinstance(obj, dict) else obj
            if isinstance(rows, dict):
                rows = rows.get("list") or rows.get("data")
            if response_is_adult(obj, rows if isinstance(rows, list) else []):
                SITE_ADULT.add(api)
                return False, "adult-content", []
            if isinstance(rows, list) and rows:
                titles = [str(x.get("name") or x.get("title") or x.get("vod_name") or "")
                          for x in rows[:60] if isinstance(x, dict)]
                titles = [t for t in titles if t]
                SITE_INFO[api] = titles
                return True, "ok", titles
        except Exception:
            continue
    return False, "bad-json", []


def is_generated_live_source(url):
    """Never refresh our own old channels by reimporting a generated artifact."""
    if canonical_resource_url(url) in (LIVE_M3U_URL, LIVE_TXT_URL):
        return True
    location = live_freshness.github_file_identity(url)
    return bool(location and location["owner"].casefold() == "fokeyou" and
                location["repo"].casefold() == "moontv-aggregate-actions" and
                location["path"].rsplit("/", 1)[-1] in
                (LIVE_M3U_FILENAME, LIVE_TXT_FILENAME, LIVE_JSON_FILENAME))


def live_playlist_urls(site, base_url=""):
    """Extract readable list requests, preserving their actual protocol and query."""
    def request_url(value):
        raw = value.strip()
        # The TVBox asset checksum suffix is not part of a path. A matching
        # string inside a query value, however, remains ordinary URL data.
        before_checksum, marker, _ = raw.partition(";md5;")
        if marker and "?" not in before_checksum:
            raw = before_checksum
        try:
            normalized = resolve_url_reference(raw, base_url)
            if urllib.parse.urlsplit(normalized).scheme not in ("http", "https"):
                return None
            actual = urllib.parse.urljoin(base_url, raw)
            parsed = urllib.parse.urlsplit(actual)
            if (parsed.scheme not in ("http", "https") or
                    parsed.netloc.casefold() != urllib.parse.urlsplit(normalized).netloc.casefold()):
                # Preserve the existing unwrapping of recognized GitHub mirrors.
                actual = normalized
            suffix = urllib.parse.urlsplit(actual).path.casefold()
            if re.search(r"\.(?:jar|js|py|png|jpe?g|gif|webp|ico)$", suffix):
                return None
            return enc_url(urllib.parse.urldefrag(actual)[0])
        except (TypeError, ValueError):
            return None

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from walk(item)
        elif isinstance(value, list):
            for item in value:
                yield from walk(item)
        elif isinstance(value, str):
            found = re.findall(r'https?://[^\s<>"\'|]+', value, re.IGNORECASE)
            if not found and (value.strip().startswith(("/", "./", "../")) or
                              re.search(r"\.(?:m3u8?|txt|json)(?:[?#;]|$)", value, re.IGNORECASE)):
                found = [value]
            for reference in found:
                url = request_url(reference)
                if url:
                    yield url
    values = list(walk(site.get("ext")))
    api = str(site.get("api") or "")
    if resolve_api_reference(api, base_url).startswith(("http://", "https://")):
        url = request_url(api)
        if url:
            values.append(url)
    return list(dict.fromkeys(values))


def check_live(url, timeout=8):
    """Verify update evidence before reading, then keep Chinese television channels."""
    LIVE_DIAGNOSTICS[url] = "unsupported-source-url"
    if not url.startswith(("http://", "https://")):
        return False, []
    if is_adult_text(url):
        LIVE_ADULT.add(url)
        LIVE_DIAGNOSTICS[url] = "adult-content"
        return False, []
    if is_generated_live_source(url):
        LIVE_DIAGNOSTICS[url] = "self-generated-playlist"
        return False, []
    final_url = url
    try:
        req = urllib.request.Request(enc_url(url), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as response:
            if response.status != 200:
                LIVE_DIAGNOSTICS[url] = "http-status"
                return False, []
            # Preserve the actual scheme/path for relative stream references.
            # Canonicalization is only for identity and rejection fingerprints.
            final_url = response.geturl()
            if is_adult_text(response.geturl()):
                LIVE_ADULT.update((url, final_url))
                LIVE_DIAGNOSTICS[url] = "adult-content"
                return False, []
            if is_generated_live_source(final_url):
                LIVE_DIAGNOSTICS[url] = "self-generated-playlist"
                return False, []
            # Collection can take longer than the future-clock tolerance.
            # Judge a response against the actual probe time, not scan start.
            probed_at = datetime.now(timezone.utc)
            freshness = live_freshness.assess_source_freshness(
                url, final_url=final_url, headers=response.headers,
                now=probed_at, timeout=timeout)
            LIVE_DIAGNOSTICS[url] = freshness["reason"]
            if not freshness["ok"]:
                return False, []
            raw = response.read(2_000_000)
    except Exception:
        LIVE_DIAGNOSTICS[url] = "fetch-error"
        return False, []
    try:
        body = decode_playlist(raw)
    except (UnicodeError, TypeError, ValueError):
        LIVE_DIAGNOSTICS[url] = "invalid-playlist-encoding"
        return False, []
    obj = None
    try:
        obj = json.loads(strip_jsonc(body))
    except (TypeError, ValueError):
        pass
    if is_adult_text(body) or is_adult_text(obj):
        LIVE_ADULT.update((url, final_url))
        LIVE_DIAGNOSTICS[url] = "adult-content"
        return False, []
    if len(raw) >= 2_000_000:
        LIVE_DIAGNOSTICS[url] = "playlist-too-large"
        return False, []
    if LIVE_GENERATOR in body:
        LIVE_DIAGNOSTICS[url] = "self-generated-playlist"
        return False, []
    entries = parse_playlist(json.dumps(obj, ensure_ascii=False) if obj is not None else body, final_url)
    if is_adult_text(entries):
        LIVE_ADULT.update((url, final_url))
        LIVE_DIAGNOSTICS[url] = "adult-content"
        return False, []
    chinese = [entry for entry in entries if is_chinese_channel(entry)]
    if not chinese:
        LIVE_DIAGNOSTICS[url] = "no-chinese-channels"
        return False, []
    LIVE_PLAYLISTS[url] = {"channels": chinese, "freshness": freshness,
                           "final_url": final_url, "parsed_addresses": len(entries),
                           "checked_at": probed_at.isoformat()}
    LIVE_DIAGNOSTICS[url] = "accepted"
    return True, [entry["name"] for entry in chinese]


def clean_live_fields(e):
    """清洗直播源字段：只留 App 能识别的，去掉本地代理/无效项。"""
    url = str(e.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return None
    nm = clean_name(str(e.get("name") or ""))
    out = {"name": nm or "直播源", "url": url, "type": 0}
    for k in ("epg", "logo", "pic", "ua", "timeout", "playerType"):
        v = str(e.get(k) or "")
        if not v:
            continue
        if k in ("epg", "logo", "pic") and ("127.0.0.1" in v or "localhost" in v):
            continue
        out[k] = e[k]
    for k in list(out):
        if k in ("epg", "logo", "pic") and not str(out[k]).startswith("http"):
            out.pop(k)
    return out


SITE_INFO = {}
SITE_ADULT = set()
LIVE_ADULT = set()
LIVE_PLAYLISTS = {}
LIVE_DIAGNOSTICS = {}
LIVE_SCAN_NOW = None
RULE_ADULT = {}
RULE_LOCK = threading.Lock()


def jaccard(a, b):
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))

def normalize_text(value):
    return unicodedata.normalize("NFKC", urllib.parse.unquote(str(value or ""))).casefold()


def text_blob(item, fields):
    return " ".join(normalize_text(item.get(k)) for k in fields if item.get(k) is not None)


def is_adult_text(value):
    if isinstance(value, dict):
        return any(is_adult_text(k) or is_adult_text(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(is_adult_text(item) for item in value)
    raw = str(value or "")
    # Long opaque keys/ciphertexts are not human-readable classification labels.
    if len(raw) >= 80 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", raw):
        return False
    text = normalize_text(raw)
    # Decode nested percent-encoded URLs without interpreting arbitrary payloads.
    for _ in range(4):
        decoded = normalize_text(text)
        if decoded == text:
            break
        text = decoded
    return (any(normalize_text(token) in text for token in ADULT_TOKENS) or
            bool(ADULT_WORD_RE.search(text)) or bool(ADULT_HOST_RE.search(text)) or
            any(normalize_text(path) in text for path in ADULT_RULE_PATHS))


def source_exclusion_reason(name, url=""):
    if is_adult_text(name) or is_adult_text(clean_name(str(name))) or is_adult_text(url):
        return "adult"
    if is_cloud_text(name) or is_cloud_text(url) or is_cloud_url(url):
        return "cloud"
    return ""


def fingerprint_value(value):
    if isinstance(value, dict):
        return {k: fingerprint_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [fingerprint_value(v) for v in value]
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        return canonical_resource_url(value.split(";md5;", 1)[0])
    return value


def fingerprint(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def site_fingerprint(site):
    api = str(site.get("api") or "").strip()
    if api.startswith(("http://", "https://")):
        api = canonical_resource_url(api)
    try:
        site_type = int(site.get("type") or 0)
    except (TypeError, ValueError):
        site_type = 0
    if api.startswith(("http://", "https://")) and site_type != 3:
        return fingerprint(["api", api])
    if api and not api.startswith(("http://", "https://")):
        site_type = 3   # Match the CSP type normalization used in exported JSON.
    # A renamed source or a different JAR wrapper must not reintroduce the same
    # engine/rule resource. Deliberately exclude labels, keys, and JAR wrappers.
    return fingerprint(["rule", api, site_type, fingerprint_value(site.get("ext"))])


def site_has_blocked_fingerprint(site, fingerprints):
    if not fingerprints:
        return False
    if site_fingerprint(site) in fingerprints:
        return True
    api = str(site.get("api") or "").strip()
    # A known adult HTTP API stays rejected if relabeled as a type-3 resource.
    # Only non-type-3 evidence creates this broad API hash; separate rules on
    # an otherwise shared type-3 engine retain their own resource identities.
    if (api.startswith(("http://", "https://")) and
            fingerprint(["api", canonical_resource_url(api)]) in fingerprints):
        return True
    # Only independently confirmed rule URLs receive this hash. An adult site
    # label alone must not blacklist other rules using the same shared engine.
    return any(url_fingerprint(url, "rule") in fingerprints for url in site_rule_urls(site))


def url_fingerprint(url, kind="config"):
    return fingerprint([kind, canonical_resource_url(url)])


def load_adult_denylist(outdir):
    blocked = {kind: set() for kind in ("sites", "lives", "configs")}
    path = os.path.join(outdir, DENYLIST_FILENAME)
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or data.get("version") != 1:
                raise ValueError("unsupported fingerprint format")
            for kind in blocked:
                values = data[kind]
                if (not isinstance(values, list) or
                        any(not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for v in values)):
                    raise ValueError(f"invalid {kind} fingerprints")
                blocked[kind].update(values)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise SystemExit(f"Refusing to replace TVBox outputs: invalid adult denylist: {exc}") from exc
    # One-time migration keeps positive evidence when obsolete catalogs vanish.
    # Persist only irreversible identifiers, never a replacement adult catalog.
    legacy = os.path.join(outdir, "tvbox-adult.json")
    if os.path.exists(legacy):
        try:
            with open(legacy, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("legacy catalog is not an object")
            for site in data.get("sites", []):
                if isinstance(site, dict) and site.get("api"):
                    blocked["sites"].add(site_fingerprint(site))
            for live in data.get("lives", []):
                if isinstance(live, dict) and live.get("url"):
                    blocked["lives"].add(url_fingerprint(live["url"], "live"))
        except (OSError, ValueError, TypeError) as exc:
            raise SystemExit(f"Refusing to replace TVBox outputs: invalid legacy adult catalog: {exc}") from exc
    return blocked


def is_adult_category(value):
    if isinstance(value, dict):
        return any(is_adult_category(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(is_adult_category(v) for v in value)
    return is_adult_text(value) or any(token in normalize_text(value) for token in ("伦理", "倫理"))


def response_is_adult(obj, rows):
    # A mixed API with an adult category must be isolated as a whole: merely
    # hiding a TVBox category does not restrict what the remote API can return.
    if isinstance(obj, dict) and any(is_adult_category(obj.get(k)) for k in ("class", "categories")):
        return True
    for row in rows[:60]:
        if not isinstance(row, dict):
            continue
        if any(is_adult_category(row.get(k)) for k in ("type_name", "vod_class", "category_name")):
            return True
        if any(is_adult_text(row.get(k)) for k in ("name", "title", "vod_name")):
            return True
    return False


def rule_content_is_adult(raw):
    text = raw.decode("utf-8-sig", "ignore")
    try:
        obj = parse_json(raw)
    except (ValueError, TypeError):
        return is_adult_text(text) or bool(re.search(
            r"(?:分类|class_name|type_name|category_name|categories)\s*[\"']?\s*[:=]\s*[\"'][^\"'\r\n]{0,2000}(?:伦理|倫理)",
            text, flags=re.IGNORECASE))
    return is_adult_text(obj) or has_adult_categories(obj)


def has_adult_categories(value):
    if isinstance(value, dict):
        return any((k in ("class", "categories", "分类", "分类名称", "class_name", "type_name", "category_name") and
                    is_adult_category(v)) or has_adult_categories(v) for k, v in value.items())
    if isinstance(value, list):
        return any(has_adult_categories(v) for v in value)
    return False


def rule_is_adult(url, timeout=8):
    # Share one bounded, read-only request across CSP variants using the same
    # rule. A failed request is not evidence of either safe or adult content.
    with RULE_LOCK:
        future = RULE_ADULT.get(url)
        owner = future is None
        if owner:
            future = cf.Future()
            RULE_ADULT[url] = future
    if owner:
        result = False
        try:
            req = urllib.request.Request(enc_url(url), headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as response:
                if response.status == 200:
                    result = (is_adult_text(response.geturl()) or
                              rule_content_is_adult(response.read(400_000)))
        except Exception:
            pass
        future.set_result(result)
    return future.result()


def ext_rule_urls(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from ext_rule_urls(item)
    elif isinstance(value, list):
        for item in value:
            yield from ext_rule_urls(item)
    elif isinstance(value, str):
        # Read referenced JSON/JS/Python rules as text, never execute them.
        for match in re.finditer(r"https?://[^\s\"'<>]+", value):
            url = match.group(0)
            if re.search(r"\.(?:json|js|py|txt)(?:[?#;]|$)", url, re.IGNORECASE):
                yield url.split(";md5;", 1)[0]


def site_rule_urls(site):
    urls = list(ext_rule_urls(site.get("ext")))
    api = str(site.get("api") or "")
    try:
        site_type = int(site.get("type") or 0)
    except (TypeError, ValueError):
        site_type = 0
    if site_type == 3 and api.startswith(("http://", "https://")):
        urls.append(api)
    return list(dict.fromkeys(canonical_resource_url(url) for url in urls))


def inspect_site_rules(site, timeout=8):
    if classify(site) == "adult":
        return
    for url in site_rule_urls(site):
        if rule_is_adult(url, timeout):
            site["__content_adult"] = True
            site["__adult_rule_urls"] = [url]
            return


def is_cloud_text(value):
    text = normalize_text(value)
    return any(normalize_text(token) in text for token in CLOUD_TOKENS) or bool(CLOUD_WORD_RE.search(text))


def is_adult_site(site):
    return classify(site) == "adult"


def is_adult_live(live):
    return classify(live, live=True) == "adult"


def is_cloud_url(value):
    try:
        host = (urllib.parse.urlsplit(normalize_url(str(value or ""))).hostname or "").casefold().rstrip(".")
    except ValueError:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in CLOUD_HOSTS)


def contains_cloud_url(value):
    if isinstance(value, dict):
        return any(contains_cloud_url(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(contains_cloud_url(item) for item in value)
    text = str(value or "")
    decoded = text
    for _ in range(5):
        next_decoded = urllib.parse.unquote(decoded)
        if next_decoded == decoded:
            break
        decoded = next_decoded
    if is_cloud_url(text) or is_cloud_url(decoded):
        return True
    for source_text in (text, decoded):
        starts = [match.start() for match in re.finditer(r"https?://", source_text, flags=re.IGNORECASE)]
        starts.extend(match.start() for match in re.finditer(r"(?<!:)//", source_text))
        for start in starts:
            candidate = re.split(r"[\s\"'<>]", source_text[start:], maxsplit=1)[0]
            if is_cloud_url(candidate.rstrip(".,;:)]}")):
                return True
    return False


def is_cloud_site(site):
    fields = ("key", "name", "title", "api", "ext", "jar", "playUrl", "playerUrl",
              "header", "headers", "__source", "__raw_name")
    return is_cloud_text(text_blob(site, fields)) or contains_cloud_url(site)


def is_cloud_live(live):
    fields = ("name", "url", "epg", "logo", "pic", "__source")
    return is_cloud_text(text_blob(live, fields)) or contains_cloud_url(live)


def category_rank(category):
    return {"video": 0, "live": 1, "audio": 2}.get(category, -1)


def site_identity(api, site):
    try:
        site_type = int(site.get("type") or 0)
    except (TypeError, ValueError):
        site_type = 0
    is_http = api.startswith(("http://", "https://"))
    if is_http:
        api = canonical_resource_url(api)
    if is_http and site_type != 3:
        return api
    payload = json.dumps([site_type, fingerprint_value(site.get("ext")),
                          fingerprint_value(site.get("__jar") or site.get("jar"))],
                         ensure_ascii=False, sort_keys=True, default=str)
    return f"{api}@@{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


def add_site_record(sites, blocked_apis, site, jar="", source_context="", source_url="",
                    adult_fingerprints=None, adult_blocked=None):
    api = resolve_api_reference(str(site.get("api") or ""), source_url)
    if not api:
        return
    item = dict(site)
    item["api"] = api
    item["__raw_name"] = str(site.get("name") or "")
    item["__source"] = source_context
    if isinstance(item.get("ext"), (str, dict, list)):
        item["ext"] = resolve_source_references(item["ext"], source_url)
    explicit_jar = bool(item.get("jar"))
    effective_jar = resolve_source_reference(str(item.get("jar") or jar or ""), source_url)
    try:
        site_type = int(item.get("type") or 0)
    except (TypeError, ValueError):
        site_type = 0
    is_http = api.startswith(("http://", "https://"))
    if effective_jar and (explicit_jar or not is_http):
        item["jar"] = effective_jar
    if effective_jar and (explicit_jar or not is_http or site_type == 3):
        item["__jar"] = effective_jar
    identity = site_identity(api, item)
    digest = site_fingerprint(item)
    adult = is_adult_site(item) or site_has_blocked_fingerprint(item, adult_fingerprints)
    if adult or is_cloud_site(item):
        blocked_apis.add(identity)
        sites.pop(identity, None)
        if adult:
            if adult_fingerprints is not None:
                adult_fingerprints.add(digest)
            if adult_blocked is not None:
                adult_blocked.add(identity)
        return
    if identity in blocked_apis:
        return
    # Capture literal live requests before generic asset identity normalization
    # changes HTTP to HTTPS. Private metadata is never serialized to catalogs.
    item["__live_urls"] = live_playlist_urls(site, source_url)
    # Classify the original URL first: #adult is evidence even though fragments
    # never change the resource requested by the client.
    if is_http:
        item["api"] = canonical_resource_url(api)
    if not item.get("key"):
        item["key"] = hashlib.md5(identity.encode()).hexdigest()[:8]
    old = sites.get(identity)
    if old is None or category_rank(classify(item)) > category_rank(classify(old)):
        sites[identity] = item


def add_live_record(lives, blocked_urls, live, source_context="", source_url="",
                    adult_fingerprints=None, adult_blocked=None):
    if not isinstance(live, dict) or not live.get("url"):
        return
    original_url = resolve_url_reference(str(live["url"]), source_url)
    if not original_url:
        return
    url = canonical_resource_url(original_url)
    item = dict(live)
    item["url"] = original_url
    for field in ("epg", "logo", "pic"):
        if isinstance(item.get(field), str):
            item[field] = resolve_url_reference(item[field], source_url)
    item["__source"] = source_context
    # Keep a real request URL separate from the canonical rejection identity.
    raw_request = urllib.parse.urljoin(source_url, str(live["url"]).strip())
    normalized_host = urllib.parse.urlsplit(original_url).netloc.casefold()
    if urllib.parse.urlsplit(raw_request).netloc.casefold() == normalized_host:
        request_url = raw_request
    else:
        # Retain existing known GitHub proxy unwrapping and mirror handling.
        request_url = original_url
    item["__request_url"] = enc_url(urllib.parse.urldefrag(request_url)[0])
    digest = url_fingerprint(url, "live")
    adult = is_adult_live(item) or (adult_fingerprints is not None and digest in adult_fingerprints)
    if adult or is_cloud_live(item):
        blocked_urls.add(url)
        lives.pop(url, None)
        if adult:
            if adult_fingerprints is not None:
                adult_fingerprints.add(digest)
            if adult_blocked is not None:
                adult_blocked.add(url)
        return
    if url in blocked_urls:
        return
    item["url"] = url
    old = lives.get(url)
    if old is None or category_rank(classify(item, live=True)) > category_rank(classify(old, live=True)):
        lives[url] = item


def classify(site, live=False):
    local_fields = ("name", "url", "epg", "logo") if live else ("key", "name", "title", "api")
    category_fields = local_fields + ("ext", "jar", "__jar", "playUrl", "playerUrl", "pic",
                                      "header", "headers", "categories", "__source", "__raw_name")
    local_blob = text_blob(site, local_fields)
    # Display-name cleanup must not reveal a marker only after bucketing.
    label_adult = any(is_adult_text(clean_name(str(site.get(k) or ""))) for k in ("name", "__raw_name"))
    if (site.get("__content_adult") or label_adult or is_adult_category(site.get("categories")) or
            has_adult_categories(site.get("ext")) or any(is_adult_text(site.get(k)) for k in category_fields)):
        return "adult"
    # Parent repository labels carry sensitive categories, while live/audio
    # types come from each child site's own metadata.
    if live or any(x.casefold() in local_blob for x in LIVE_TOKENS):
        return "live"
    if any(x.casefold() in local_blob for x in AUDIO_TOKENS):
        return "audio"
    return "video"


def classify_live_channels(live, channel_names):
    channel_text = " ".join(str(name or "") for name in channel_names)
    source_category = classify(live, live=True)
    if source_category == "adult" or is_adult_text(channel_text):
        return "adult"
    return source_category


def deduplicate_live_candidates(candidates, threshold=0.8):
    candidates = [item for item in candidates
                  if item.get("__category") != "adult" and not is_adult_live(item)]
    kept, seen_by_category = [], {}
    for candidate in candidates:
        category = candidate.get("__category") or "live"
        seen = seen_by_category.setdefault(category, [])
        signature = candidate.get("_n") or []
        if any(jaccard(signature, previous) >= threshold for previous in seen):
            continue
        seen.append(signature)
        kept.append(candidate)
    return kept, len(candidates) - len(kept)


def deduplicate_site_candidates(alive, site_info):
    dup_name, dup_content = 0, 0
    seen_name, seen_sig = {}, {}
    dedup = OrderedDict()
    order = sorted(alive.keys(), key=lambda api: -len(site_info.get(api, [])))
    for api in order:
        site = alive[api]
        if is_adult_site(site):
            continue
        category = classify(site)
        name = clean_name(str(site.get("name") or site.get("key") or ""))
        keyname = (category, (name or "").casefold())
        if keyname[1] and keyname in seen_name:
            other = seen_name[keyname]
            if site_info.get(api) and site_info.get(other):
                if jaccard(site_info[api], site_info[other]) >= 0.6:
                    dup_name += 1
                    continue
            name = (name if len(name) > 2 else "站点") + hashlib.md5(api.encode()).hexdigest()[:4]
            seen_name[(category, name.casefold())] = api
            alive[api] = dict(site)
            alive[api]["name"] = name
        elif keyname[1]:
            seen_name[keyname] = api
        signature = site_info.get(api)
        seen_in_category = seen_sig.setdefault(category, [])
        if signature:
            if any(jaccard(signature, old) >= 0.85 for old in seen_in_category):
                dup_content += 1
                continue
            seen_in_category.append(signature)
        dedup[api] = alive[api]
    return dedup, dup_name, dup_content


def clean_name(name):
    n = (name or "").strip()
    n = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+", "", n)
    n = re.sub(r"^\d+[\.\-_、\s]*", "", n)
    n = re.sub(r"\s*(接口|线路|仓库|多仓|多线路|采集|接口源)\s*$", "", n)
    n = re.sub(r"\.(json|js|txt)$", "", n, flags=re.I)
    n = re.sub(r"\s+", "", n)
    return n.strip(" -_·|")


def extract_sites(cfg):
    if not isinstance(cfg, dict):
        return []
    sites = cfg.get("sites")
    return [s for s in sites if isinstance(s, dict)] if isinstance(sites, list) else []


def extract_multi(raw, base_url="", excluded=None, blocked_urls=None, reject_all=False):
    """urls / storeHouse → ordinary child links; reject adult/cloud links before fetching."""
    try:
        cfg = parse_json(raw)
    except Exception:
        return None
    if isinstance(cfg, dict):
        if isinstance(cfg.get("urls"), list) and cfg["urls"]:
            items = [(str(i.get("name") or "源"), str(i["url"])) for i in cfg["urls"]
                     if isinstance(i, dict) and i.get("url")]
        elif isinstance(cfg.get("storeHouse"), list) and cfg["storeHouse"]:
            items = [(str(i.get("sourceName") or "源"), str(i["sourceUrl"])) for i in cfg["storeHouse"]
                     if isinstance(i, dict) and i.get("sourceUrl")]
        else:
            return None
        if not items:
            return None
        resolved = [(str(name).strip(), resolve_url_reference(url, base_url))
                    for name, url in items]
        blocked_urls = blocked_urls if blocked_urls is not None else set()
        children = []
        for name, original_url in resolved:
            url = canonical_resource_url(original_url)
            reason = "adult" if reject_all or url in blocked_urls else source_exclusion_reason(name, original_url)
            if reason:
                if reason == "adult":
                    blocked_urls.add(url)
                if excluded is not None:
                    excluded[reason] += 1
            else:
                children.append((name, url))
        # A sensitive label overrides an earlier ordinary label for the same URL.
        if excluded is not None:
            excluded["adult"] += sum(url in blocked_urls for _, url in children)
        return [(name, url) for name, url in children if url not in blocked_urls]
    return None


BK = ("key", "name", "type", "api", "searchable", "quickSearch", "filterable",
      "ext", "jar", "playUrl", "playerUrl", "header", "headers", "categories", "timeout", "ua")


def tvbox_flag(value, default=1):
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return 0 if value == 0 else 1
    if isinstance(value, str):
        return 0 if value.strip().casefold() in ("", "0", "false", "no", "off") else 1
    return default


def validate_adult_isolation(bucket, sites, lives, data, denylist=None):
    # No catalog, including the combined fallback, has an adult exemption.
    # Check original evidence before private metadata is stripped, then check
    # what the application will read after names and keys have been rewritten.
    exported_sites, exported_lives = data.get("sites", []), data.get("lives", [])
    if (any(s.get("__content_adult") or is_adult_site(s) for s in sites) or
            any(l.get("__category") == "adult" or is_adult_live(l) for l in lives) or
            any(is_adult_site(s) for s in exported_sites) or
            any(is_adult_live(l) for l in exported_lives) or
            is_adult_text(data.get("spider"))):
        raise SystemExit(f"Refusing to write adult entries to tvbox-{bucket}.json")
    if denylist and (any(site_has_blocked_fingerprint(s, denylist["sites"]) for s in list(sites) + exported_sites) or
                     any(url_fingerprint(l.get("url", ""), "live") in denylist["lives"]
                         for l in list(lives) + exported_lives)):
        raise SystemExit(f"Refusing to write adult entries to tvbox-{bucket}.json (blocked fingerprint)")


def write_json_atomic(path, data):
    temp_path = path + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(temp_path, path)


def main():
    ap = argparse.ArgumentParser()
    root = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--config", default=os.path.join(root, "upstreams.json"))
    ap.add_argument("--out", default=root)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--timeout", type=float, default=8)
    ap.add_argument("--fetch-timeout", type=float, default=8, help="单个源配置的请求超时秒数")
    ap.add_argument("--max-configs", type=int, default=1500,
                    help="递归最多抓取的唯一普通配置数；0 表示不限，排除成人/色情和网盘入口")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个站点（小样本）")
    ap.add_argument("--entries-limit", type=int, default=0, help="只处理前 N 个入口")
    ap.add_argument("--min-sites", type=int, default=10, help="防止异常抓取覆盖现有产物")
    args = ap.parse_args()
    global LIVE_SCAN_NOW
    LIVE_SCAN_NOW = datetime.now(timezone.utc)
    LIVE_PLAYLISTS.clear()
    LIVE_DIAGNOSTICS.clear()
    live_freshness.clear_cache()
    SITE_INFO.clear()
    SITE_ADULT.clear()
    LIVE_ADULT.clear()
    RULE_ADULT.clear()
    denylist = load_adult_denylist(args.out)

    with open(args.config, encoding="utf-8") as f:
        cfg_all = json.load(f)
    entries = []
    source_exclusions = Counter()
    blocked_config_urls = set()
    for it in cfg_all.get("upstreams", []) + cfg_all.get("directs", []):
        if not isinstance(it, dict) or not it.get("url"):
            continue
        name = str(it.get("name") or "源").strip()
        original_url = normalize_url(it["url"])
        url = canonical_resource_url(original_url)
        reason = source_exclusion_reason(name, original_url)
        if url_fingerprint(url) in denylist["configs"]:
            reason = "adult"
        if reason:
            source_exclusions[reason] += 1
            if reason == "adult":
                blocked_config_urls.add(url)
            continue
        entries.append((name, url))
    # Evaluate every root label before fetching a URL shared by multiple labels.
    source_exclusions["adult"] += sum(url in blocked_config_urls for _, url in entries)
    entries = [(name, url) for name, url in entries if url not in blocked_config_urls]
    if args.entries_limit:
        entries = entries[:args.entries_limit]
    print(f"[collect] entries={len(entries)}; adult sources excluded={source_exclusions['adult']}; "
          f"cloud sources excluded={source_exclusions['cloud']}", flush=True)

    # ---- 1) Expand ordinary configs, then ingest after all exclusion evidence ----
    sites = {}       # resource identity -> site
    lives = {}       # normalized playlist URL -> live dict
    blocked_apis, blocked_live_urls = set(), set()
    blocked_adult_apis, blocked_adult_live_urls = set(), set()
    config_edges, config_records = {}, []

    def propagate_config_blocks():
        queue = list(blocked_config_urls)
        seen = set()
        while queue:
            url = queue.pop()
            if url in seen:
                continue
            seen.add(url)
            for child in config_edges.get(url, ()):
                if child not in blocked_config_urls:
                    blocked_config_urls.add(child)
                if child not in seen:
                    queue.append(child)

    def pull_entry(url):
        try:
            return fetch_with_mirrors(url, timeout=args.fetch_timeout)
        except Exception:
            return None

    def fetch_many(urls):
        urls = [url for url in dict.fromkeys(urls) if url not in blocked_config_urls]
        with cf.ThreadPoolExecutor(max_workers=max(1, args.workers * 2)) as ex:
            return dict(zip(urls, ex.map(pull_entry, urls)))

    # Breadth-first expansion supports multi-repository links nested at any level.
    pending, visited_configs = {}, set()
    expansion_round = 0
    truncated_configs = 0
    root_urls = [url for _, url in entries]
    root_raws = fetch_many(root_urls)
    for entry_name, url in entries:
        if url in visited_configs:
            continue
        visited_configs.add(url)
        pending.setdefault(url, []).append(entry_name)
    while pending:
        propagate_config_blocks()
        expansion_round += 1
        current = {url: contexts for url, contexts in pending.items() if url not in blocked_config_urls}
        pending = {}
        new_urls = [url for url in current if url not in root_raws]
        if args.max_configs and len(new_urls) > max(0, args.max_configs - len(root_raws)):
            remaining = max(0, args.max_configs - len(root_raws))
            selected_urls = set(new_urls[:remaining])
            truncated_configs += len(new_urls) - len(selected_urls)
            current = {url: contexts for url, contexts in current.items()
                       if url in root_raws or url in selected_urls}
            new_urls = [url for url in new_urls if url in selected_urls]
            print(f"[collect] config cap={args.max_configs}: ordinary configs only; "
                  f"kept={len(new_urls)} skipped={truncated_configs}", flush=True)
        print(f"[collect] expansion round {expansion_round}: configs={len(current)} fetch={len(new_urls)}", flush=True)
        root_raws.update(fetch_many(new_urls))
        for config_url, parent_contexts in current.items():
            if config_url in blocked_config_urls:
                continue
            fetched = root_raws.get(config_url)
            if not fetched:
                continue
            raw, redirected_url = fetched
            original_final_url = normalize_url(str(redirected_url or config_url))
            final_url = canonical_resource_url(original_final_url)
            # Redirect aliases share exclusion evidence in both directions.
            config_edges.setdefault(config_url, set()).add(final_url)
            config_edges.setdefault(final_url, set()).add(config_url)
            reason = source_exclusion_reason("", original_final_url)
            if final_url in blocked_config_urls or url_fingerprint(final_url) in denylist["configs"]:
                reason = "adult"
            if reason:
                source_exclusions[reason] += 1
                if reason == "adult":
                    blocked_config_urls.update((config_url, final_url))
                continue
            if not raw:
                continue
            try:
                cfg = parse_json(raw)
            except Exception:
                continue
            cfg_name = str(cfg.get("name") or "") if isinstance(cfg, dict) else ""
            reason = source_exclusion_reason(cfg_name, final_url)
            if reason:
                source_exclusions[reason] += 1
                if reason == "adult":
                    blocked_config_urls.update((config_url, final_url))
                continue
            try:
                children = extract_multi(raw, final_url, excluded=source_exclusions,
                                         blocked_urls=blocked_config_urls)
            except Exception:
                continue
            if children is not None:
                for parent_context in parent_contexts:
                    base_context = " ".join(x for x in (parent_context, cfg_name, config_url, final_url) if x)
                    for child_name, child_url in children:
                        config_edges.setdefault(config_url, set()).add(child_url)
                        child_context = " ".join(x for x in (base_context, child_name, child_url) if x)
                        reason = source_exclusion_reason(child_context, child_url)
                        if child_url in blocked_config_urls or url_fingerprint(child_url) in denylist["configs"]:
                            reason = "adult"
                        if reason:
                            source_exclusions[reason] += 1
                            if reason == "adult":
                                blocked_config_urls.add(child_url)
                            continue
                        if child_url in visited_configs:
                            continue
                        visited_configs.add(child_url)
                        pending.setdefault(child_url, []).append(child_context)
                continue
            for parent_context in parent_contexts:
                context = " ".join(x for x in (parent_context, cfg_name, config_url, final_url) if x)
                reason = source_exclusion_reason(context, final_url)
                if reason:
                    source_exclusions[reason] += 1
                    if reason == "adult":
                        blocked_config_urls.update((config_url, final_url))
                    continue
                config_records.append((cfg, context, final_url, config_url))
        print(f"[collect] expansion round {expansion_round} complete: fetched={len(root_raws)} next={len(pending)}", flush=True)
        if args.max_configs and len(root_raws) >= args.max_configs and pending:
            skipped_urls = [url for url in pending if url not in root_raws and url not in blocked_config_urls]
            truncated_configs += len(skipped_urls)
            pending = {url: contexts for url, contexts in pending.items() if url in root_raws}
            if skipped_urls:
                print(f"[collect] max-configs reached; deferred={len(skipped_urls)} nested configs", flush=True)
    # Late adult labels taint already expanded aliases and their descendants.
    # Inspect only bodies already fetched: an adult self-name or a conflicting
    # late alias must not hide visible child links behind an early continue.
    inspected_blocked_configs = set()
    while True:
        propagate_config_blocks()
        rejected = [(url, fetched) for url, fetched in root_raws.items()
                    if url not in inspected_blocked_configs and fetched and
                    (url in blocked_config_urls or
                     canonical_resource_url(fetched[1] or url) in blocked_config_urls)]
        if not rejected:
            break
        for config_url, (raw, redirected_url) in rejected:
            inspected_blocked_configs.add(config_url)
            final_url = canonical_resource_url(redirected_url or config_url)
            # This URL may have been skipped before the main loop recorded its
            # redirect. Keep both alias directions so later rejection propagates
            # through the real target and every already visible descendant.
            config_edges.setdefault(config_url, set()).add(final_url)
            config_edges.setdefault(final_url, set()).add(config_url)
            blocked_config_urls.update((config_url, final_url))
            if not raw:
                continue
            try:
                cfg = parse_json(raw)
            except Exception:
                continue
            if not isinstance(cfg, dict):
                continue
            config_records.append((cfg, "成人", final_url, config_url))
            extract_multi(raw, final_url, excluded=source_exclusions,
                          blocked_urls=blocked_config_urls, reject_all=True)
    denylist["configs"].update(url_fingerprint(url) for url in blocked_config_urls)
    for cfg, context, final_url, config_url in config_records:
        if config_url in blocked_config_urls or final_url in blocked_config_urls:
            # Already fetched records can teach rejection fingerprints without
            # probing or publishing any resource from the disabled config.
            context = "成人 " + context
        if isinstance(cfg, dict) and isinstance(cfg.get("lives"), list):
            for live in cfg["lives"]:
                add_live_record(lives, blocked_live_urls, live, context, final_url,
                                adult_fingerprints=denylist["lives"], adult_blocked=blocked_adult_live_urls)
        jar = str(cfg.get("spider") or "") if isinstance(cfg, dict) else ""
        for site in extract_sites(cfg):
            add_site_record(sites, blocked_apis, site, jar, context, final_url,
                            adult_fingerprints=denylist["sites"], adult_blocked=blocked_adult_apis)
    # Fingerprints also invalidate earlier copies with a different JAR wrapper.
    for identity, site in list(sites.items()):
        if site_has_blocked_fingerprint(site, denylist["sites"]):
            blocked_apis.add(identity)
            blocked_adult_apis.add(identity)
            sites.pop(identity)
    # Opaque live engines cannot enforce channel language or file freshness.
    # Recover readable playlist links, then publish only the merged channel list.
    live_provider_count = 0
    for identity, site in list(sites.items()):
        if classify(site) != "live":
            continue
        live_provider_count += 1
        playlist_urls = site["__live_urls"] if "__live_urls" in site else live_playlist_urls(site)
        for playlist_url in playlist_urls:
            descriptor = {"name": site.get("name") or "中国直播候选", "url": playlist_url}
            for field in ("ua", "header", "headers"):
                if field in site:
                    descriptor[field] = site[field]
            add_live_record(lives, blocked_live_urls, descriptor,
                            adult_fingerprints=denylist["lives"], adult_blocked=blocked_adult_live_urls)
        sites.pop(identity)
    if args.limit:
        sites = dict(list(sites.items())[:args.limit])
    print(f"[collect] unique sites={len(sites)} lives={len(lives)}; "
          f"adult metadata/fingerprint rejects={len(blocked_adult_apis)}", flush=True)

    # ---- 2) 站点级探测 ----
    api_list = list(sites.keys())
    alive, dead_reason = {}, Counter()
    jar_cache = {}

    def probe_one(a):
        st = sites[a]
        if is_adult_site(st) or site_has_blocked_fingerprint(st, denylist["sites"]):
            return False, "adult-content"
        # Inspect readable rules before probing their engines or APIs.
        inspect_site_rules(st, args.timeout)
        if is_adult_site(st):
            return False, "adult-content"
        api = str(st.get("api") or a)
        if api.startswith(("http://", "https://")):
            result = probe_http_site(st, args.timeout)
        else:
            jar = str(st.get("__jar") or st.get("jar") or "")
            if jar.startswith(("http://", "https://")):
                if jar not in jar_cache:
                    jar_cache[jar] = check_jar(jar, max(10, args.timeout))
                result = (True, "ok-jar") if jar_cache[jar] else (False, "jar-dead")
            elif jar:
                result = False, "jar-local"     # 相对路径 jar，无法独立验证
            else:
                result = False, "not-http"
        if is_adult_site(st):
            return False, "adult-content"
        return result

    done = 0
    BATCH = 300
    for i in range(0, len(api_list), BATCH):
        batch = api_list[i:i + BATCH]
        with cf.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = {ex.submit(probe_one, a): a for a in batch}
            for fut in cf.as_completed(futs):
                a = futs[fut]
                try:
                    ok, why = fut.result()
                except Exception as e:
                    ok, why = False, type(e).__name__
                if why == "adult-content" or is_adult_site(sites[a]):
                    ok, why = False, "adult-content"
                    denylist["sites"].add(site_fingerprint(sites[a]))
                    denylist["sites"].update(url_fingerprint(url, "rule")
                                             for url in sites[a].get("__adult_rule_urls", []))
                    blocked_apis.add(a)
                    blocked_adult_apis.add(a)
                if ok:
                    alive[a] = sites[a]
                else:
                    dead_reason[why] += 1
                done += 1
        print(f"  probed {done}/{len(api_list)} alive={len(alive)}", flush=True)
    # Concurrent probes can reveal a positive match after an ordinary variant
    # has finished. Reject every variant before any deduplication or publication.
    for identity, site in list(alive.items()):
        if site_has_blocked_fingerprint(site, denylist["sites"]):
            alive.pop(identity)
            blocked_apis.add(identity)
            blocked_adult_apis.add(identity)
            dead_reason["adult-fingerprint"] += 1
    print(f"[collect] alive={len(alive)} dead={len(api_list)-len(alive)} {dict(dead_reason)}", flush=True)

    # ---- 2b) 站点级去重：名称重复 + 内容重复 ----
    alive, dup_name, dup_content = deduplicate_site_candidates(alive, SITE_INFO)
    print(f"[collect] 去重后 alive={len(alive)} (名称重复 {dup_name} / 内容重复 {dup_content})", flush=True)

    # ---- 3) Fresh Chinese IPTV channels, merged across every accepted playlist ----
    def live_priority(url):
        chinese_path = re.search(r"(?:^|[/_.-])(?:cn|china|chinese|cctv)(?:[/_.-]|$)",
                                 urllib.parse.unquote(url), re.I)
        return (not bool(chinese_path), url)

    llist = sorted(lives, key=live_priority)
    accepted_live_urls = {}
    with cf.ThreadPoolExecutor(max_workers=max(1, min(args.workers, 8))) as ex:
        futs = {ex.submit(check_live, lives[url].get("__request_url") or url, args.timeout): url
                for url in llist}
        for future in cf.as_completed(futs):
            url = futs[future]
            request_url = lives[url].get("__request_url") or url
            try:
                ok, names = future.result()
            except Exception:
                ok, names = False, []
                LIVE_DIAGNOSTICS[request_url] = "probe-error"
            if (url in LIVE_ADULT or request_url in LIVE_ADULT or
                    classify_live_channels(lives[url], names) == "adult"):
                LIVE_ADULT.add(url)
                LIVE_DIAGNOSTICS[request_url] = "adult-content"
            elif ok and request_url in LIVE_PLAYLISTS:
                accepted_live_urls[url] = LIVE_PLAYLISTS[request_url]
    denylist["lives"].update(url_fingerprint(url, "live") for url in LIVE_ADULT)
    blocked_live_urls.update(LIVE_ADULT)
    blocked_adult_live_urls.update(LIVE_ADULT)
    live_checked_at = datetime.now(timezone.utc)
    live_cutoff = live_freshness.month_cutoff(live_checked_at)
    live_entries, live_source_records = [], []
    entries_by_source = {}
    for url in sorted(accepted_live_urls):
        result = accepted_live_urls[url]
        final_url = result["final_url"]
        request_url = lives[url].get("__request_url") or url
        if (url_fingerprint(url, "live") in denylist["lives"] or
                url_fingerprint(final_url, "live") in denylist["lives"]):
            LIVE_DIAGNOSTICS[request_url] = "adult-fingerprint"
            continue
        freshness = result["freshness"]
        try:
            updated_at = datetime.fromisoformat(str(freshness["updated_at"]).replace("Z", "+00:00"))
            if updated_at.tzinfo is None:
                raise ValueError("naive update time")
        except (KeyError, TypeError, ValueError):
            LIVE_DIAGNOSTICS[request_url] = "invalid-update-time"
            continue
        if updated_at < live_cutoff:
            LIVE_DIAGNOSTICS[request_url] = "stale-at-publication"
            continue
        if updated_at > live_checked_at + live_freshness.CLOCK_SKEW:
            LIVE_DIAGNOSTICS[request_url] = "future-update-time"
            continue
        inherited_headers = {}
        for field in ("header", "headers"):
            values = lives[url].get(field)
            if isinstance(values, dict):
                inherited_headers.update(values)
        ua = lives[url].get("ua")
        if isinstance(ua, str) and ua.strip():
            inherited_headers.setdefault("User-Agent", ua.strip())
        entries_for_source = []
        for original_entry in result["channels"]:
            entry = dict(original_entry)
            headers = dict(entry.get("headers") or {})
            existing_names = {str(key).casefold() for key in headers}
            for key, value in inherited_headers.items():
                if str(key).casefold() not in existing_names:
                    headers[str(key)] = value
                    existing_names.add(str(key).casefold())
            if headers:
                entry["headers"] = headers
            entries_for_source.append(entry)
        live_entries.extend(entries_for_source)
        entries_by_source[request_url] = entries_for_source
        live_source_records.append({"url": request_url, "final_url": final_url,
                                    "checked_at": result.get("checked_at", live_checked_at.isoformat()),
                                    "updated_at": freshness["updated_at"],
                                    "evidence": freshness["evidence"],
                                    "addresses": len(entries_for_source),
                                    "parsed_addresses": result["parsed_addresses"]})
    live_merge_diagnostics = {}
    merged_channels = merge_channels(live_entries, diagnostics=live_merge_diagnostics)
    output_urls = {url for channel in merged_channels for url in channel["urls"]}
    contributing_sources = []
    for record in live_source_records:
        eligible_urls = {entry["url"] for entry in entries_by_source[record["url"]]}
        used_urls = eligible_urls & output_urls
        if not used_urls:
            LIVE_DIAGNOSTICS[record["url"]] = "no-unambiguous-chinese-tv-routes"
            continue
        record["eligible_addresses"] = len(eligible_urls)
        record["addresses"] = len(used_urls)
        contributing_sources.append(record)
    live_source_records = contributing_sources
    for channel in merged_channels:
        channel["country"] = channel.get("country") or "CN"
        channel["language"] = channel.get("language") or "zh"
    live_address_count = sum(len(channel["urls"]) for channel in merged_channels)
    live_dup = len(live_entries) - live_address_count
    contributing_urls = {record["url"] for record in live_source_records}
    live_rejections = Counter()
    for candidate in llist:
        request_url = lives[candidate].get("__request_url") or candidate
        if request_url not in contributing_urls:
            reason = LIVE_DIAGNOSTICS.get(request_url, "probe-error")
            live_rejections[reason if reason != "accepted" else "no-unambiguous-chinese-tv-routes"] += 1
    live_manifest = {"generator": LIVE_GENERATOR,
                     "started_at": LIVE_SCAN_NOW.isoformat(),
                     "checked_at": live_checked_at.isoformat(),
                     "cutoff": live_cutoff.isoformat(),
                     "max_age": "one-calendar-month", "unknown_update_policy": "exclude",
                     "channel_count": len(merged_channels), "address_count": live_address_count,
                     "unique_address_count": len(output_urls),
                     "merge_diagnostics": live_merge_diagnostics,
                     "source_count": len(live_source_records), "sources": live_source_records,
                     "rejections": dict(sorted(live_rejections.items())), "channels": merged_channels}
    live_m3u = render_m3u(merged_channels)
    assert live_m3u.startswith("#EXTM3U"), "invalid merged playlist header"
    first_line, _, remainder = live_m3u.partition("\n")
    live_m3u = first_line + "\n# Generated-By: " + LIVE_GENERATOR + "\n" + remainder
    live_txt = render_demo_txt(merged_channels)
    if (any(not is_chinese_channel(entry) for entry in live_entries) or
            is_adult_text(merged_channels) or is_adult_text(live_source_records) or
            is_adult_text(live_m3u) or is_adult_text(live_txt) or
            contains_cloud_url(merged_channels)):
        raise SystemExit("Refusing to publish unfiltered or adult IPTV channels")
    expected_streams = {(channel["id"], url) for channel in merged_channels for url in channel["urls"]}
    m3u_roundtrip = merge_channels(parse_playlist(live_m3u, LIVE_M3U_URL))
    actual_streams = {(channel["id"], url) for channel in m3u_roundtrip for url in channel["urls"]}
    if actual_streams != expected_streams:
        raise SystemExit("Refusing to publish IPTV channels that do not round-trip")
    txt_roundtrip = merge_channels(parse_playlist(live_txt, LIVE_TXT_URL))
    expected_rows = Counter((channel["name"], url)
                            for channel in merged_channels for url in channel["urls"])
    actual_rows = Counter((channel["name"], url)
                          for channel in txt_roundtrip for url in channel["urls"])
    if actual_rows != expected_rows:
        raise SystemExit("Refusing to publish grouped IPTV rows that do not round-trip")
    live_alive = ([{"name": "中国中文电视台·分组多线路", "type": 0, "url": LIVE_TXT_URL,
                    "__category": "live"}] if merged_channels else [])
    print(f"[collect] fresh Chinese playlists={len(live_source_records)}/{len(llist)}; "
          f"channels={len(merged_channels)} addresses={live_address_count}; "
          f"rejected={dict(live_rejections)}", flush=True)

    # ---- 4) Emit only ordinary catalogs and validate the combined fallback too ----
    category_names = {"video": "影视仓", "live": "直播仓", "audio": "听书音频仓"}
    validate_adult_isolation("all", list(alive.values()), live_alive, {}, denylist)
    buckets = {name: [] for name in category_names}
    for identity, source_site in alive.items():
        st = dict(source_site)
        api = str(st.get("api") or identity)
        st["api"] = api
        nm = clean_name(str(st.get("name") or st.get("key") or "站"))
        if len(nm) <= 3 or nm in GENERIC:
            nm = "站点" + hashlib.md5(identity.encode()).hexdigest()[:4]
        category = classify(st)
        if category in buckets:
            st["name"] = nm
            buckets[category].append(st)

    live_buckets = {name: [] for name in category_names}
    for live in live_alive:
        category = live.get("__category") or classify(live, live=True)
        if category in live_buckets:
            exported = {k: v for k, v in live.items() if not k.startswith("__") and not k.startswith("_")}
            live_buckets[category].append(exported)
    total_output_sites = sum(len(items) for items in buckets.values())
    if total_output_sites < args.min_sites:
        raise SystemExit(f"Refusing to replace TVBox outputs: only {total_output_sites} verified sites (minimum {args.min_sites})")

    outdir = args.out
    counts = {}
    used_keys = set()
    bucket_data = {}
    pending_outputs = {}
    non_http_dropped = []
    for bucket, title in category_names.items():
        bucket_list = sorted(buckets[bucket], key=lambda x: str(x.get("name") or ""))
        site_out, jars = [], Counter()
        for st in bucket_list:
            api = str(st.get("api") or "")
            jar = str(st.get("__jar") or st.get("jar") or "")
            if not api.startswith(("http://", "https://")) and not jar.startswith(("http://", "https://")):
                non_http_dropped.append(api[:80])
                continue
            item = {k: st[k] for k in BK if k in st}
            item["api"] = api
            for flag in ("searchable", "quickSearch", "filterable"):
                item[flag] = tvbox_flag(item.get(flag), 1)
            if isinstance(item.get("type"), str):
                try:
                    item["type"] = int(item["type"])
                except ValueError:
                    item.pop("type", None)
            item["name"] = clean_name(str(item.get("name") or "")) or "站点"
            key = str(item.get("key") or "") or hashlib.md5(api.encode("utf-8")).hexdigest()[:10]
            while key in used_keys:
                key += "x"
            used_keys.add(key)
            item["key"] = key
            if jar and not api.startswith(("http://", "https://")):
                item["jar"] = jar
            if jar:
                jars[jar] += 1
            site_out.append(item)
        data = {"name": (f"{title}·{len(merged_channels)}台/{live_address_count}线路" if bucket == "live"
                         else f"{title}·{len(site_out)}站"), "sites": site_out}
        if jars:
            data["spider"] = jars.most_common(1)[0][0]
        if live_buckets[bucket]:
            data["lives"] = sorted(live_buckets[bucket], key=lambda x: str(x.get("name") or ""))
        if (any(is_cloud_site(item) for item in bucket_list) or
                any(is_cloud_live(item) for item in live_buckets[bucket]) or
                contains_cloud_url(data.get("spider", "")) or is_cloud_text(data.get("spider", ""))):
            raise SystemExit(f"Refusing to write cloud-drive entries to tvbox-{bucket}.json")
        source_lives = [live for live in live_alive
                        if (live.get("__category") or classify(live, live=True)) == bucket]
        validate_adult_isolation(bucket, bucket_list, source_lives, data, denylist)
        counts[bucket] = (len(site_out), len(live_buckets[bucket]))
        bucket_data[bucket] = data
        pending_outputs[f"tvbox-{bucket}.json"] = data

    # Keep each CSP site's own jar; the global spider remains the default.
    all_sites = [site for data in bucket_data.values() for site in data["sites"]]
    all_jars = Counter(str(site.get("jar") or "") for site in all_sites if site.get("jar"))
    preferred_jar = all_jars.most_common(1)[0][0] if all_jars else ""
    fallback_lives = [live for items in live_buckets.values() for live in items]
    fallback = {"name": f"全量备选仓·{len(all_sites)}站/{len(fallback_lives)}直播源",
                "sites": all_sites}
    if preferred_jar:
        fallback["spider"] = preferred_jar
    if fallback_lives:
        fallback["lives"] = fallback_lives
    if (any(is_cloud_site(item) for item in all_sites) or
            any(is_cloud_live(item) for item in fallback_lives) or
            contains_cloud_url(fallback.get("spider", "")) or is_cloud_text(fallback.get("spider", ""))):
        raise SystemExit("Refusing to write cloud-drive entries to tvbox-all.json")

    validate_adult_isolation("all", list(alive.values()), live_alive, fallback, denylist)
    serialized_total_sites = len(all_sites)
    if serialized_total_sites < args.min_sites:
        raise SystemExit(f"Refusing to replace TVBox outputs: only {serialized_total_sites} serializable sites (minimum {args.min_sites})")

    repo = {"urls": [{"name": f"{category_names[bucket]}·{counts[bucket][0]}站"
                       + (f"/{counts[bucket][1]}直播源" if counts[bucket][1] else ""),
                       "url": f"https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-{bucket}.json"}
                      for bucket in category_names]}
    repo["urls"][list(category_names).index("live")]["name"] = (
        f"直播仓·{len(merged_channels)}台/{live_address_count}线路")
    pending_outputs[LIVE_JSON_FILENAME] = live_manifest
    pending_outputs["tvbox-all.json"] = fallback
    pending_outputs["tvbox-multi-repo.json"] = repo
    pending_outputs[DENYLIST_FILENAME] = {"version": 1, **{kind: sorted(values) for kind, values in denylist.items()}}
    # All categories, the fallback, and minimum counts passed before any write
    # or deletion, including removal of the obsolete adult/yellow catalogs.
    for filename, data in pending_outputs.items():
        write_json_atomic(os.path.join(outdir, filename), data)
    for filename, content in ((LIVE_M3U_FILENAME, live_m3u), (LIVE_TXT_FILENAME, live_txt)):
        live_temp_path = os.path.join(outdir, filename + ".tmp")
        with open(live_temp_path, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        os.replace(live_temp_path, os.path.join(outdir, filename))
    for obsolete_name in ("tvbox-adult.json", "tvbox-yellow.json"):
        obsolete_path = os.path.join(outdir, obsolete_name)
        if os.path.isfile(obsolete_path):
            os.remove(obsolete_path)
    print("[collect] wrote categories=" + ", ".join(f"{k}:{v[0]}" for k, v in counts.items()), flush=True)

    # ---- 5) Report and state snapshot ----
    cloud_sites = len(blocked_apis - blocked_adult_apis)
    cloud_lives = len(blocked_live_urls - blocked_adult_live_urls)
    with open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write("# TVBox 配置更新报告\n\n")
        f.write(f"- 普通入口：{len(entries)} 个；成人/色情入口及子仓排除命中 {source_exclusions['adult']} 次；网盘命中 {source_exclusions['cloud']} 次\n")
        f.write(f"- 递归配置上限：{args.max_configs or '不限'}；因上限跳过 {truncated_configs} 个候选\n")
        f.write(f"- 成人证据或拒绝指纹排除：站点 {len(blocked_adult_apis)} 个、直播源 {len(blocked_adult_live_urls)} 个；禁用配置地址 {len(blocked_config_urls)} 个\n")
        f.write(f"- 网盘候选排除：站点 {cloud_sites} 个、直播源 {cloud_lives} 个\n")
        f.write(f"- 拒绝指纹累计：站点 {len(denylist['sites'])}、直播源 {len(denylist['lives'])}、配置 {len(denylist['configs'])}；仅保存 SHA-256，不保存资源地址\n")
        f.write(f"- 展开去重后站点：{len(sites)}；直播源：{len(lives)}\n")
        f.write(f"- 站点探测及去重后保留：{len(alive)}；其余候选：{len(api_list)-len(alive)}\n")
        f.write(f"- 合格直播上游：{len(live_source_records)}/{len(llist)}；中国中文电视台 {len(merged_channels)} 台、{live_address_count} 条台号+地址记录（全局唯一地址 {len(output_urls)} 个）\n")
        f.write(f"- 更新时间截止：{live_manifest['cutoff']}；超过滚动一个月、未知或核验失败均不收录，不使用抓取时间代替更新时间\n")
        f.write(f"- 直播拒绝原因：{dict(live_rejections)}；未直接发布的独立直播引擎 {live_provider_count} 个\n")
        f.write(f"- 缺少可用绝对 JAR、未写入的非 HTTP CSP 站点：{len(non_http_dropped)}\n")
        f.write("- 分类仓收录：" + " / ".join(f"{category_names[k]} {counts[k][0]}站" for k in category_names) + "\n")
        f.write(f"- 直播列表：{sum(v[1] for v in counts.values())} 条；三类普通仓与全量备选仓已生成\n")
        f.write(f"- 站点去重：名称重复 {dup_name} / 内容重复 {dup_content}；直播地址记录合并或剔除 {live_dup}；路由审计 {live_merge_diagnostics}\n")
        f.write(f"- 探测未收录原因：{dict(dead_reason)}\n")
        f.write("- 说明：仅发布影视、直播、音频。成人/色情入口和子仓不展开；站点、接口分类或样本、规则、直播列表检出成人内容时整体排除，"
                "不保留成人/黄色仓。检测涵盖原始及清理后的名称、元数据、上游上下文、已知混合接口、可读取规则、频道/分组/流地址。"
                "三类仓与全量备选仓均在写入前复核成人证据、拒绝指纹与网盘候选。"
                "未知源、加密或无法读取的规则、闭源 JAR、读取上限及后续上游变更仍存在检测边界，不能据此证明远端永远安全。"
                "jar-local = 相对路径本地 JAR 无法独立验证；jar-dead = JAR 地址不可达。\n\n")
        for index, (bucket, title) in enumerate(category_names.items()):
            f.write(f"## {title}收录站点（{len(buckets[bucket])}）\n\n")
            for st in buckets[bucket][:300]:
                f.write(f"- {st['name']} → {st['api']}\n")
            if index + 1 < len(category_names):
                f.write("\n")
    write_json_atomic(os.path.join(outdir, "state.json"), {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "entries": len(entries),
        "adult_sources_excluded": source_exclusions["adult"],
        "adult_configs_blocked": len(blocked_config_urls),
        "adult_sites_blocked": len(blocked_adult_apis), "adult_lives_blocked": len(blocked_adult_live_urls),
        "adult_fingerprints": {kind: len(values) for kind, values in denylist.items()},
        "cloud_sources_excluded": source_exclusions["cloud"],
        "cloud_sites_blocked": cloud_sites, "cloud_lives_blocked": cloud_lives,
        "sites": serialized_total_sites, "categories": {k: counts[k][0] for k in category_names},
        "live_sources": len(live_alive), "live_upstreams": len(live_source_records),
        "live_candidates": len(llist), "live_channels": len(merged_channels), "live_addresses": live_address_count,
        "live_unique_addresses": len(output_urls), "live_merge_diagnostics": live_merge_diagnostics,
        "live_cutoff": live_manifest["cutoff"], "live_rejections": dict(sorted(live_rejections.items())),
        "live_providers_skipped": live_provider_count,
        "live_playlist": LIVE_TXT_FILENAME, "live_legacy_m3u": LIVE_M3U_FILENAME,
        "live_details": LIVE_JSON_FILENAME,
        "multi_repo": "tvbox-multi-repo.json", "fallback": "tvbox-all.json",
    })
    print("[done] wrote ordinary category catalogs, tvbox-multi-repo.json, and tvbox-all.json")


if __name__ == "__main__":
    main()