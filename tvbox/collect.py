"""
Standalone TVBox collector for this repository.
Expands public multi-repository sources, verifies video sites and live
playlists, and emits category catalogs plus a combined fallback configuration.
Cloud-drive resources are filtered before publication.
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
            if r.status != 200:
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
        return check_resource(api, timeout)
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
            if isinstance(rows, list) and rows:
                titles = [str(x.get("name") or x.get("title") or x.get("vod_name") or "")
                          for x in rows[:60] if isinstance(x, dict)]
                titles = [t for t in titles if t]
                SITE_INFO[api] = titles
                if response_is_adult(obj, rows):
                    SITE_ADULT.add(api)
                return True, "ok", titles
        except Exception:
            continue
    return False, "bad-json", []


def check_live(url, timeout=8):
    """直播源探测：必须返回频道列表（m3u #EXTINF 或频道数组）且频道 >= 20，
    且包含 >= 8 个「电视类」频道（CCTV/央视/卫视/新闻/综合/地方台/频道）。
    返回 (ok, names)。"""
    if not url.startswith(("http://", "https://")):
        return False, []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            if r.status != 200:
                return False, []
            raw = r.read(2_000_000)
    except Exception:
        return False, []
    body = raw.decode("utf-8", "ignore")
    if b"404" in raw[:200] or b"Not Found" in raw[:200]:
        return False, []
    names = []
    if "#EXTINF" in body:
        for line in body.splitlines():
            if not line.startswith("#EXTINF"):
                continue
            seg = line.split(",")
            nm = seg[-1].strip() if len(seg) > 1 else ""
            m = re.search(r'tvg-name="([^"]+)"', line)
            if m and m.group(1):
                nm = m.group(1)
            if nm:
                names.append(nm)
    else:
        obj = None
        try:
            obj = json.loads(strip_jsonc(body))
        except Exception:
            obj = None
        arr = obj if isinstance(obj, list) else (
            obj.get("list") or obj.get("data") or obj.get("lives")
            if isinstance(obj, dict) else [])
        if isinstance(arr, list):
            for it in arr:
                if isinstance(it, dict):
                    nm = str(it.get("name") or it.get("title") or "").strip()
                    if nm:
                        names.append(nm)
    if len(names) < 20:
        return False, []
    tv = sum(1 for n in names if re.search(r"CCTV|央视|卫视|新闻|综合|地方台|频道|湖南|浙江|江苏|东方|北京|广东|深圳|凤凰", n, re.I))
    return (tv >= 30), names


def check_live(url, timeout=8):
    """直播源探测：必须返回频道列表（m3u #EXTINF 或频道数组）且频道 >= 20。
    返回 (ok, names)。"""
    if not url.startswith(("http://", "https://")):
        return False, []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            if r.status != 200:
                return False, []
            raw = r.read(2_000_000)
    except Exception:
        return False, []
    body = raw.decode("utf-8", "ignore")
    if b"404" in raw[:200] or b"Not Found" in raw[:200]:
        return False, []
    names = []
    if "#EXTINF" in body:
        for line in body.splitlines():
            if not line.startswith("#EXTINF"):
                continue
            seg = line.split(",")
            nm = seg[-1].strip() if len(seg) > 1 else ""
            m = re.search(r'tvg-name="([^"]+)"', line)
            if m and m.group(1):
                nm = m.group(1)
            if nm:
                names.append(nm)
    else:
        obj = None
        try:
            obj = json.loads(strip_jsonc(body))
        except Exception:
            obj = None
        arr = obj if isinstance(obj, list) else (
            obj.get("list") or obj.get("data") or obj.get("lives")
            if isinstance(obj, dict) else [])
        if isinstance(arr, list):
            for it in arr:
                if isinstance(it, dict):
                    nm = str(it.get("name") or it.get("title") or "").strip()
                    if nm:
                        names.append(nm)
    return (len(names) >= 20), names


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
    return any(normalize_text(token) in text for token in ADULT_TOKENS) or bool(ADULT_WORD_RE.search(text))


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
                    result = rule_content_is_adult(response.read(400_000))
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


def inspect_site_rules(site, timeout=8):
    if classify(site) == "adult":
        return
    urls = list(ext_rule_urls(site.get("ext")))
    api = str(site.get("api") or "")
    if str(site.get("type")) == "3" and api.startswith(("http://", "https://")):
        urls.append(api)
    if any(rule_is_adult(url, timeout) for url in dict.fromkeys(urls)):
        site["__content_adult"] = True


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
    return {"video": 0, "live": 1, "audio": 2, "adult": 3}.get(category, -1)


def site_identity(api, site):
    try:
        site_type = int(site.get("type") or 0)
    except (TypeError, ValueError):
        site_type = 0
    is_http = api.startswith(("http://", "https://"))
    if is_http and site_type != 3:
        return api
    payload = json.dumps([site_type, site.get("ext"), site.get("__jar") or site.get("jar")],
                         ensure_ascii=False, sort_keys=True, default=str)
    return f"{api}@@{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]}"


def add_site_record(sites, blocked_apis, site, jar="", source_context="", source_url=""):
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
    if is_cloud_site(item):
        blocked_apis.add(identity)
        sites.pop(identity, None)
        return
    if identity in blocked_apis:
        return
    if not item.get("key"):
        item["key"] = hashlib.md5(identity.encode()).hexdigest()[:8]
    old = sites.get(identity)
    if old is None or category_rank(classify(item)) > category_rank(classify(old)):
        sites[identity] = item


def add_live_record(lives, blocked_urls, live, source_context="", source_url=""):
    if not isinstance(live, dict) or not live.get("url"):
        return
    url = resolve_url_reference(str(live["url"]), source_url)
    if not url:
        return
    item = dict(live)
    item["url"] = url
    for field in ("epg", "logo", "pic"):
        if isinstance(item.get(field), str):
            item[field] = resolve_url_reference(item[field], source_url)
    item["__source"] = source_context
    if is_cloud_live(item):
        blocked_urls.add(url)
        lives.pop(url, None)
        return
    if url in blocked_urls:
        return
    old = lives.get(url)
    if old is None or category_rank(classify(item, live=True)) > category_rank(classify(old, live=True)):
        lives[url] = item


def classify(site, live=False):
    local_fields = ("name", "url", "epg", "logo") if live else ("key", "name", "title", "api")
    category_fields = local_fields + ("ext", "jar", "__jar", "playUrl", "playerUrl", "pic",
                                      "categories", "__source", "__raw_name")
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


def extract_multi(raw, base_url=""):
    """urls / storeHouse 格式 → 清洁的 (name, url) 子仓；普通配置 → None"""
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
        return [(name, url) for name, url in resolved
                if not is_cloud_text(name) and not is_cloud_text(url) and not is_cloud_url(url)]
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


def validate_adult_isolation(bucket, sites, lives, data):
    if bucket == "adult":
        return
    # Check original evidence before private metadata is stripped, then check
    # what the application will read after names and keys have been rewritten.
    if (any(s.get("__content_adult") or is_adult_site(s) for s in sites) or
            any(l.get("__category") == "adult" or is_adult_live(l) for l in lives) or
            any(is_adult_site(s) for s in data.get("sites", [])) or
            any(is_adult_live(l) for l in data.get("lives", [])) or
            is_adult_text(data.get("spider"))):
        raise SystemExit(f"Refusing to write adult entries to tvbox-{bucket}.json")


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
                    help="递归最多抓取的唯一配置数；0 表示不限，成人/黄色上下文优先")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个站点（小样本）")
    ap.add_argument("--entries-limit", type=int, default=0, help="只处理前 N 个入口")
    ap.add_argument("--min-sites", type=int, default=10, help="防止异常抓取覆盖现有产物")
    args = ap.parse_args()
    SITE_INFO.clear()
    SITE_ADULT.clear()
    RULE_ADULT.clear()

    with open(args.config, encoding="utf-8") as f:
        cfg_all = json.load(f)
    entries = []
    excluded_cloud_sources = 0
    for it in cfg_all.get("upstreams", []) + cfg_all.get("directs", []):
        if not isinstance(it, dict) or not it.get("url"):
            continue
        if is_cloud_text(it.get("name")) or is_cloud_text(it.get("url")) or is_cloud_url(it.get("url")):
            excluded_cloud_sources += 1
            continue
        entries.append((str(it.get("name") or "源").strip(), normalize_url(it["url"])))
    if args.entries_limit:
        entries = entries[:args.entries_limit]
    print(f"[collect] entries={len(entries)}; cloud sources excluded={excluded_cloud_sources}", flush=True)

    # ---- 1) 展开到站点级 + 直播源收集（全局去重，并发）----
    sites = {}       # normalized api -> site
    lives = {}       # normalized playlist URL -> live dict
    blocked_apis = set()
    blocked_live_urls = set()

    def pull_entry(url):
        try:
            return fetch_with_mirrors(url, timeout=args.fetch_timeout)
        except Exception:
            return None

    def context_class(context):
        return "adult" if is_adult_text(context) else "neutral"

    def fetch_many(urls):
        urls = list(dict.fromkeys(urls))
        with cf.ThreadPoolExecutor(max_workers=max(1, args.workers * 2)) as ex:
            return dict(zip(urls, ex.map(pull_entry, urls)))

    # Breadth-first expansion supports multi-repository links nested at any level.
    pending, visited_contexts = {}, set()
    expansion_round = 0
    truncated_configs = 0
    root_urls = [url for _, url in entries]
    root_raws = fetch_many(root_urls)
    for (entry_name, url) in entries:
        signature = (url, context_class(entry_name))
        if signature in visited_contexts:
            continue
        visited_contexts.add(signature)
        pending.setdefault(url, []).append(entry_name)
    while pending:
        expansion_round += 1
        current, pending = pending, {}
        new_urls = [url for url in current if url not in root_raws]
        if args.max_configs and len(new_urls) > max(0, args.max_configs - len(root_raws)):
            remaining = max(0, args.max_configs - len(root_raws))

            def category_priority(url):
                classes = {context_class(context) for context in current[url]}
                return 0 if "adult" in classes else 1

            selected_urls = set(sorted(new_urls, key=category_priority)[:remaining])
            truncated_configs += len(new_urls) - len(selected_urls)
            current = {url: contexts for url, contexts in current.items()
                       if url in root_raws or url in selected_urls}
            new_urls = [url for url in new_urls if url in selected_urls]
            print(f"[collect] config cap={args.max_configs}: prioritized adult/yellow markers; "
                  f"kept={len(new_urls)} skipped={truncated_configs}", flush=True)
        print(f"[collect] expansion round {expansion_round}: configs={len(current)} fetch={len(new_urls)}", flush=True)
        raw_by_url = fetch_many(new_urls)
        root_raws.update(raw_by_url)
        for config_url, parent_contexts in current.items():
            fetched = root_raws.get(config_url)
            if not fetched:
                continue
            raw, final_url = fetched
            final_url = normalize_url(str(final_url or config_url))
            if not raw:
                continue
            try:
                cfg = parse_json(raw)
            except Exception:
                continue
            cfg_name = str(cfg.get("name") or "") if isinstance(cfg, dict) else ""
            try:
                children = extract_multi(raw, final_url)
            except Exception:
                continue
            if children is not None:
                for parent_context in parent_contexts:
                    base_context = " ".join(x for x in (parent_context, cfg_name, config_url, final_url) if x)
                    if is_cloud_text(base_context) or is_cloud_url(config_url) or is_cloud_url(final_url):
                        excluded_cloud_sources += 1
                        continue
                    for child_name, child_url in children:
                        child_context = " ".join(x for x in (base_context, child_name, child_url) if x)
                        if is_cloud_text(child_context) or is_cloud_url(child_url):
                            excluded_cloud_sources += 1
                            continue
                        signature = (child_url, context_class(child_context))
                        if signature in visited_contexts:
                            continue
                        visited_contexts.add(signature)
                        pending.setdefault(child_url, []).append(child_context)
                continue
            for parent_context in parent_contexts:
                context = " ".join(x for x in (parent_context, cfg_name, config_url, final_url) if x)
                if is_cloud_text(context) or is_cloud_url(config_url) or is_cloud_url(final_url):
                    excluded_cloud_sources += 1
                    continue
                if isinstance(cfg, dict) and isinstance(cfg.get("lives"), list):
                    for live in cfg["lives"]:
                        add_live_record(lives, blocked_live_urls, live, context, final_url)
                jar = str(cfg.get("spider") or "") if isinstance(cfg, dict) else ""
                for site in extract_sites(cfg):
                    add_site_record(sites, blocked_apis, site, jar, context, final_url)
        print(f"[collect] expansion round {expansion_round} complete: fetched={len(root_raws)} next={len(pending)}", flush=True)
        if args.max_configs and len(root_raws) >= args.max_configs and pending:
            skipped_urls = [url for url in pending if url not in root_raws]
            truncated_configs += len(skipped_urls)
            pending = {url: contexts for url, contexts in pending.items() if url in root_raws}
            if skipped_urls:
                print(f"[collect] max-configs reached; deferred={len(skipped_urls)} nested configs", flush=True)
    if args.limit:
        sites = dict(list(sites.items())[:args.limit])
    print(f"[collect] unique sites={len(sites)} lives={len(lives)}", flush=True)

    # ---- 2) 站点级探测 ----
    api_list = list(sites.keys())
    alive, dead_reason = {}, Counter()
    jar_cache = {}

    def probe_one(a):
        st = sites[a]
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
        if result[0]:
            inspect_site_rules(st, args.timeout)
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
                if ok:
                    alive[a] = sites[a]
                else:
                    dead_reason[why] += 1
                done += 1
        print(f"  probed {done}/{len(api_list)} alive={len(alive)}", flush=True)
    print(f"[collect] alive={len(alive)} dead={len(api_list)-len(alive)} {dict(dead_reason)}", flush=True)

    # ---- 2b) 站点级去重：名称重复 + 内容重复 ----
    alive, dup_name, dup_content = deduplicate_site_candidates(alive, SITE_INFO)
    print(f"[collect] 去重后 alive={len(alive)} (名称重复 {dup_name} / 内容重复 {dup_content})", flush=True)

    # ---- 3) 直播源探测 ----
    live_alive = []
    llist = list(lives.keys())
    with cf.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(check_live, u, args.timeout): u for u in llist}
        cands = []
        for fut in cf.as_completed(futs):
            u = futs[fut]
            try:
                ok, names = fut.result()
            except Exception:
                ok, names = False, []
            if ok:
                ent = clean_live_fields(lives[u])
                if ent:
                    ent["__source"] = lives[u].get("__source", "")
                    ent["__category"] = classify_live_channels(lives[u], names)
                    if not is_cloud_live({**ent, "url": lives[u].get("url", "")}):
                        ent["_n"] = names
                        cands.append(ent)
    grouped_cands = {}
    for ent in cands:
        ent["_tv"] = sum(1 for n in ent.get("_n") or [] if re.search(
            r"CCTV|央视|卫视|新闻|综合|地方台|频道|湖南|浙江|江苏|东方|北京|广东|深圳|凤凰|TV", n, re.I))
        grouped_cands.setdefault(ent.get("__category") or "live", []).append(ent)
    cands = []
    # Keep up to 15 playlists per category so ordinary TV sources do not
    # crowd out adult sources from the dedicated catalog.
    for category in ("live", "adult", "audio", "video"):
        candidates = grouped_cands.get(category, [])
        candidates.sort(key=lambda x: -x.get("_tv", 0))
        cands.extend(candidates[:15])
    for ent in cands:
        ent.pop("_tv", None)
    live_alive, live_dup = deduplicate_live_candidates(cands)
    for ent in live_alive:
        ent.pop("_n", None)
    print(f"[collect] lives alive={len(live_alive)} (候选 {len(cands)}，频道集合重复 {live_dup}) /{len(llist)}", flush=True)

    # ---- 4) Emit category warehouses, a multi-repo entry, and a single-file fallback ----
    category_names = {
        "video": "影视仓", "live": "直播仓", "audio": "听书音频仓",
        "adult": "成人资源仓",
    }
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
            if category == "adult" and not is_adult_text(nm):
                nm = "成人·" + nm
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
        data = {"name": f"{title}·{len(site_out)}站", "sites": site_out}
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
        validate_adult_isolation(bucket, bucket_list, source_lives, data)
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

    serialized_total_sites = len(all_sites)
    if serialized_total_sites < args.min_sites:
        raise SystemExit(f"Refusing to replace TVBox outputs: only {serialized_total_sites} serializable sites (minimum {args.min_sites})")

    repo = {"urls": [{"name": f"{category_names[bucket]}·{counts[bucket][0]}站"
                       + (f"/{counts[bucket][1]}直播源" if counts[bucket][1] else ""),
                       "url": f"https://cdn.jsdelivr.net/gh/fokeyou/moontv-aggregate-actions@main/tvbox/tvbox-{bucket}.json"}
                      for bucket in category_names]}
    pending_outputs["tvbox-all.json"] = fallback
    pending_outputs["tvbox-multi-repo.json"] = repo
    for filename, data in pending_outputs.items():
        write_json_atomic(os.path.join(outdir, filename), data)
    obsolete_yellow_catalog = os.path.join(outdir, "tvbox-yellow.json")
    if os.path.isfile(obsolete_yellow_catalog):
        os.remove(obsolete_yellow_catalog)
    print("[collect] wrote categories=" + ", ".join(f"{k}:{v[0]}" for k, v in counts.items()), flush=True)

    # ---- 5) Report and state snapshot ----
    with open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write("# TVBox 配置更新报告\n\n")
        f.write(f"- 入口：{len(entries)} 个；排除网盘入口 {excluded_cloud_sources} 个\n")
        f.write(f"- 递归配置上限：{args.max_configs or '不限'}；因上限跳过 {truncated_configs} 个候选\n")
        f.write(f"- 递归采集时排除站点 {len(blocked_apis)} 个、直播源 {len(blocked_live_urls)} 个网盘候选\n")
        f.write(f"- 展开去重后站点：{len(sites)}；直播源：{len(lives)}\n")
        f.write(f"- 站点探测存活：{len(alive)}；失效：{len(api_list)-len(alive)}\n")
        f.write(f"- 直播源存活：{len(live_alive)}/{len(llist)}（需含≥8个电视类频道）\n")
        f.write(f"- 缺少可用绝对 JAR、未写入的非 HTTP CSP 站点：{len(non_http_dropped)}\n")
        f.write("- 分类仓收录：" + " / ".join(f"{category_names[k]} {counts[k][0]}站" for k in category_names) + "\n")
        f.write(f"- 直播列表：{sum(v[1] for v in counts.values())} 条；分类仓入口与全量备选仓已生成\n")
        f.write(f"- 站点去重：名称重复 {dup_name} / 内容重复 {dup_content}；直播源频道集合重复 {live_dup}\n")
        f.write(f"- 失效原因分布：{dict(dead_reason)}\n")
        f.write("- 说明：影视、直播、音频、成人资源分别输出；黄色/福利/情色与成人资源合并，混合成人分类的接口整体移入成人仓。"
                "检测覆盖 key、name、title、api、ext、jar、categories、上游上下文、接口返回分类和样本、远程规则文本及直播频道名。"
                "普通分类仓写入前再次检查成人证据；所有输出再次检查网盘候选。检测范围限于可读取的文本与接口响应，上游内容可能变化。"
                "jar-local = csp 站点使用相对路径本地 jar，无法独立验证；jar-dead = jar 引擎地址不可达。\n\n")
        for index, (bucket, title) in enumerate(category_names.items()):
            f.write(f"## {title}收录站点（{len(buckets[bucket])}）\n\n")
            for st in buckets[bucket][:300]:
                f.write(f"- {st['name']} → {st['api']}\n")
            if index + 1 < len(category_names):
                f.write("\n")
    with open(os.path.join(outdir, "state.json"), "w", encoding="utf-8") as f:
        json.dump({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "entries": len(entries),
                   "cloud_sources_excluded": excluded_cloud_sources,
                   "cloud_sites_blocked": len(blocked_apis), "cloud_lives_blocked": len(blocked_live_urls),
                   "sites": len(alive), "categories": {k: counts[k][0] for k in category_names},
                   "live_sources": len(live_alive), "multi_repo": "tvbox-multi-repo.json",
                   "fallback": "tvbox-all.json"}, f, ensure_ascii=False, indent=1)
    print("[done] wrote category catalogs, tvbox-multi-repo.json, and tvbox-all.json")


if __name__ == "__main__":
    main()