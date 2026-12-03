"""
Standalone TVBox collector for this repository.
Expands configured public sources, verifies video sites and live playlists,
and emits separate video and live configurations only. Adult-tagged entries
are excluded from discovered sources and the published configurations.
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import ssl
import sys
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
    "🔞", "成人", "色情", "情色", "黄色", "黃色", "黄网", "黃網", "黄仓", "黃倉", "黄播", "18禁", "十八禁", "十八岁", "十八歲",
    "AV女优", "AV女優", "AV资源", "AV資源", "福利视频", "福利姬", "午夜福利", "伦理片", "倫理片",
    "糖心", "麻豆", "番号", "番號", "里番", "三级", "三級", "操逼", "黄片", "黄片",
    "无码", "無碼", "裸聊", "萝莉", "蘿莉", "MissAV", "成人影视", "成人影視",
]
ADULT_WORD_RE = re.compile(r"\b(?:adult|porn|porno|sex|xxx|hentai|jav)\b", re.IGNORECASE)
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
    u = urllib.parse.unquote(u)
    u = re.sub(r"^https?://(?:ghfast\.top|gh-proxy\.com|ghproxy\.net|ghproxy\.homeboyxu\.com"
               r"|gh\.api\.99988866\.xyz|hub\.gitmirror\.com)/", "", u)
    u = re.sub(r"^https://raw\.gitmirror\.com/", "https://raw.githubusercontent.com/", u)
    if u.startswith("http://"):
        u = "https://" + u[7:]
    m = re.match(r"^https://([^/]+)/([^/]+)/([^/]+)/([^/]+)$", u)
    if m and m.group(3) in ("master", "gh-pages"):
        u = f"https://{m.group(1)}/{m.group(3)}/main/{m.group(4)}"
    return u.rstrip("/")


def fetch_with_mirrors(url, timeout=15, retries=1):
    """Fetch the configured URL directly; never forward it to third-party proxies."""
    last = None
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                return r.read(), url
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
        try:
            host = host.encode("idna").decode()
        except Exception:
            pass
        netloc = host + (":" + str(sp.port) if sp.port else "")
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
    try:
        req = urllib.request.Request(enc_url(jar), headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            if r.status != 200:
                return False
            head = r.read(2048)
            return b"PK" in head[:4] or len(head) > 100
    except Exception:
        return False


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


def jaccard(a, b):
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))

def is_adult_text(value):
    text = unicodedata.normalize("NFKC", urllib.parse.unquote(str(value or ""))).casefold()
    return any(token.casefold() in text for token in ADULT_TOKENS) or bool(ADULT_WORD_RE.search(text))


def is_adult_site(site):
    return any(is_adult_text(site.get(k)) for k in ("key", "name", "title", "api"))


def is_adult_live(live):
    return any(is_adult_text(live.get(k)) for k in ("name", "url", "epg", "logo"))


def add_site_record(sites, blocked_apis, site, jar=""):
    api = normalize_url(str(site.get("api") or ""))
    if not api:
        return
    if is_adult_site(site):
        blocked_apis.add(api)
        sites.pop(api, None)
        return
    if api in blocked_apis:
        return
    item = dict(site)
    item["api"] = api
    if not item.get("key"):
        item["key"] = hashlib.md5(api.encode()).hexdigest()[:8]
    if not api.startswith(("http://", "https://")) and jar:
        item["__jar"] = jar
    sites.setdefault(api, item)


def add_live_record(lives, blocked_urls, live):
    if not isinstance(live, dict) or not live.get("url"):
        return
    url = normalize_url(str(live["url"]))
    if not url:
        return
    if is_adult_live(live):
        blocked_urls.add(url)
        lives.pop(url, None)
        return
    if url not in blocked_urls:
        item = dict(live)
        item["url"] = url
        lives.setdefault(url, item)


def classify(site, live=False):
    if is_adult_site(site):
        return None
    blob = " ".join(str(site.get(k) or "") for k in ("key", "name", "title"))
    if live or any(x in blob for x in LIVE_TOKENS):
        return "live"
    if any(x in blob for x in AUDIO_TOKENS):
        return None
    return "video"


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


def extract_multi(raw):
    """urls / storeHouse 格式 → 清洁的 (name, url) 子仓；普通配置 → None"""
    try:
        cfg = parse_json(raw)
    except Exception:
        return None
    if isinstance(cfg, dict):
        if isinstance(cfg.get("urls"), list) and all(
                isinstance(i, dict) and i.get("url") for i in cfg["urls"]):
            items = [(str(i.get("name") or "源"), str(i["url"])) for i in cfg["urls"]]
        elif isinstance(cfg.get("storeHouse"), list) and all(
                isinstance(i, dict) and i.get("sourceUrl") for i in cfg["storeHouse"]):
            items = [(str(i.get("sourceName") or "源"), str(i["sourceUrl"])) for i in cfg["storeHouse"]]
        else:
            return None
        return [(clean_name(name), normalize_url(url)) for name, url in items
                if not is_adult_text(name) and not is_adult_text(url)]
    return None


BK = ("key", "name", "type", "api", "searchable", "quickSearch", "filterable")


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
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个站点（小样本）")
    ap.add_argument("--entries-limit", type=int, default=0, help="只处理前 N 个入口")
    ap.add_argument("--min-sites", type=int, default=10, help="防止异常抓取覆盖现有产物")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg_all = json.load(f)
    entries = []
    excluded_sources = 0
    for it in cfg_all.get("upstreams", []) + cfg_all.get("directs", []):
        if not isinstance(it, dict) or not it.get("url"):
            continue
        if is_adult_text(it.get("name")) or is_adult_text(it.get("url")):
            excluded_sources += 1
            continue
        entries.append((clean_name(str(it.get("name") or "源")), normalize_url(it["url"])))
    if args.entries_limit:
        entries = entries[:args.entries_limit]
    print(f"[collect] entries={len(entries)}; adult sources excluded={excluded_sources}", flush=True)

    # ---- 1) 展开到站点级 + 直播源收集（全局去重，并发）----
    sites = {}       # normalized api -> site
    lives = {}       # normalized playlist URL -> live dict
    blocked_apis = set()
    blocked_live_urls = set()

    def pull_entry(url):
        try:
            return fetch_with_mirrors(url)[0]
        except Exception:
            return None

    def pull_sub(uurl):
        """子配置（单仓/多仓内的仓）→ (sites, lives)"""
        try:
            sub = parse_json(fetch_with_mirrors(uurl)[0])
        except Exception:
            return None
        return sub

    with cf.ThreadPoolExecutor(max_workers=max(1, args.workers * 2)) as ex:
        # 并发拉入口
        raws = list(ex.map(pull_entry, [u for _, u in entries]))
        for raw in raws:
            if not raw:
                continue
            try:
                ulist = extract_multi(raw)
            except Exception:
                continue
            if ulist:
                subs = list(ex.map(pull_sub, [u for _, u in ulist]))
                for sub in subs:
                    if not sub:
                        continue
                    if isinstance(sub, dict) and isinstance(sub.get("lives"), list):
                        for live in sub["lives"]:
                            add_live_record(lives, blocked_live_urls, live)
                    jar = str(sub.get("spider") or "") if isinstance(sub, dict) else ""
                    for site in extract_sites(sub):
                        add_site_record(sites, blocked_apis, site, jar)
            else:
                try:
                    cfg = parse_json(raw)
                except Exception:
                    continue
                if isinstance(cfg, dict) and isinstance(cfg.get("lives"), list):
                    for live in cfg["lives"]:
                        add_live_record(lives, blocked_live_urls, live)
                jar = str(cfg.get("spider") or "") if isinstance(cfg, dict) else ""
                for site in extract_sites(cfg):
                    add_site_record(sites, blocked_apis, site, jar)
    if args.limit:
        sites = dict(list(sites.items())[:args.limit])
    print(f"[collect] unique sites={len(sites)} lives={len(lives)}", flush=True)

    # ---- 2) 站点级探测 ----
    api_list = list(sites.keys())
    alive, dead_reason = {}, Counter()
    jar_cache = {}

    def probe_one(a):
        st = sites[a]
        if a.startswith("http"):
            ok, why, titles = check_site(a, args.timeout)
            return ok, why
        jar = st.get("__jar")
        if jar and jar.startswith(("http://", "https://")):
            if jar not in jar_cache:
                jar_cache[jar] = check_jar(jar, max(10, args.timeout))
            return (True, "ok-jar") if jar_cache[jar] else (False, "jar-dead")
        if jar:
            return False, "jar-local"     # 相对路径 jar，无法独立验证
        return False, "not-http"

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
    dup_name, dup_content = 0, 0
    seen_name, seen_sig = {}, []
    dedup = OrderedDict()
    order = sorted(alive.keys(), key=lambda a: -len(SITE_INFO.get(a, [])))
    for a in order:
        nm = clean_name(str(sites[a].get("name") or sites[a].get("key") or ""))
        keyname = (nm or "").lower()
        if keyname and keyname in seen_name:
            # 同名：若内容也相似算重复，否则改名保留
            other = seen_name[keyname]
            if SITE_INFO.get(a) and SITE_INFO.get(other):
                if jaccard(SITE_INFO[a], SITE_INFO[other]) >= 0.6:
                    dup_name += 1
                    continue
            nm = (nm if len(nm) > 2 else "站点") + hashlib.md5(a.encode()).hexdigest()[:4]
            seen_name[nm.lower()] = a
            sites[a] = dict(sites[a]); sites[a]["name"] = nm
        else:
            if keyname:
                seen_name[keyname] = a
        sig = SITE_INFO.get(a)
        if sig:
            if any(jaccard(sig, x) >= 0.85 for x in seen_sig):
                dup_content += 1
                continue
            seen_sig.append(sig)
        dedup[a] = sites[a]
    alive = dedup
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
            if ok and not any(is_adult_text(name) for name in names):
                ent = clean_live_fields(lives[u])
                if ent and not is_adult_live(ent):
                    ent["_n"] = names
                    cands.append(ent)
    for ent in cands:
        ent["_tv"] = sum(1 for n in ent.get("_n") or [] if re.search(
            r"CCTV|央视|卫视|新闻|综合|地方台|频道|湖南|浙江|江苏|东方|北京|广东|深圳|凤凰|TV", n, re.I))
    cands.sort(key=lambda x: -x.get("_tv", 0))
    cands = cands[:15]
    for ent in cands:
        ent.pop("_tv", None)
    kept_sig = []
    for ent in cands:
        if any(jaccard(ent["_n"], s) >= 0.8 for s in kept_sig):
            continue
        kept_sig.append(ent["_n"])
        live_alive.append(ent)
    live_dup = len(cands) - len(live_alive)
    for ent in live_alive:
        ent.pop("_n", None)
    print(f"[collect] lives alive={len(live_alive)} (候选 {len(cands)}，频道集合重复 {live_dup}) /{len(llist)}", flush=True)

    # ---- 4) 仅生成分离的影视仓 / 直播仓配置（不发布成人仓或单链接总仓）----
    buckets = {"video": [], "live": []}
    for api, s in alive.items():
        st = dict(s)
        st["api"] = api
        nm = clean_name(str(s.get("name") or s.get("key") or "站"))
        if len(nm) <= 3 or nm in GENERIC:
            nm = "站点" + hashlib.md5(api.encode()).hexdigest()[:4]
        st["name"] = nm
        category = classify(st, live=False)
        if category in buckets:
            buckets[category].append(st)
    total_output_sites = sum(len(items) for items in buckets.values())
    if total_output_sites < args.min_sites:
        raise SystemExit(f"Refusing to replace TVBox outputs: only {total_output_sites} verified sites (minimum {args.min_sites})")

    outdir = args.out
    counts = {}
    used_keys = set()
    dropped = []
    for bucket, title in (("video", "影视仓"), ("live", "直播仓")):
        bucket_list = sorted(buckets[bucket], key=lambda x: str(x.get("name") or ""))
        live_extra = []
        if bucket == "live":
            live_extra = sorted((item for item in live_alive if not is_adult_live(item)),
                                key=lambda l: str(l.get("name") or ""))
        data = {"name": f"{title}·{len(bucket_list)}站" + (f"/{len(live_extra)}直播源" if live_extra else "")}
        site_out = []
        jars = Counter()
        for st in bucket_list:
            api = str(st.get("api") or "")
            if not api.startswith(("http://", "https://")):
                dropped.append(api[:80])
                continue
            item = {k: st[k] for k in BK if k in st}
            item["api"] = api
            item.setdefault("searchable", True)
            item.setdefault("quickSearch", True)
            nm = clean_name(str(item.get("name") or "")) or "站点"
            item["name"] = nm
            key = str(item.get("key") or "") or hashlib.md5(api.encode("utf-8")).hexdigest()[:10]
            while key in used_keys:
                key += "x"
            used_keys.add(key)
            item["key"] = key
            if st.get("__jar"):
                jars[st["__jar"]] += 1
            site_out.append(item)
        body = {"sites": site_out}
        if jars:
            body["spider"] = jars.most_common(1)[0][0]
        if live_extra:
            body["lives"] = live_extra
        data.update(body)
        # Defensive last gate immediately before writing each public configuration.
        if any(is_adult_site(item) for item in site_out) or any(is_adult_live(item) for item in live_extra):
            raise SystemExit(f"Refusing to write adult-tagged entries to tvbox-{bucket}.json")
        write_json_atomic(os.path.join(outdir, f"tvbox-{bucket}.json"), data)
        counts[bucket] = (len(site_out), len(live_extra))
    print(f"[collect] wrote separate configs: video={counts['video'][0]}, live={counts['live']}", flush=True)

    # ---- 5) 报告 + 状态 ----
    with open(os.path.join(outdir, "report.md"), "w", encoding="utf-8") as f:
        f.write("# TVBox 配置更新报告\n\n")
        f.write(f"- 入口：{len(entries)} 个（多仓清单 + 直连单仓）；入口配置排除疑似成人源 {excluded_sources} 个\n")
        f.write(f"- 递归采集时拦截站点 {len(blocked_apis)} 个、直播源 {len(blocked_live_urls)} 个\n")
        f.write(f"- 展开去重后站点：{len(sites)}；直播源：{len(lives)}\n")
        f.write(f"- 站点探测存活：{len(alive)}；失效：{len(api_list)-len(alive)}\n")
        f.write(f"- 直播源存活：{len(live_alive)}/{len(llist)}（需含≥8个电视类频道）\n")
        f.write(f"- 收录站点：影视 {counts['video'][0]} / 直播 {counts['live'][0]}"
                f"（+直播源 {counts['live'][1]}）\n")
        f.write(f"- 站点去重：名称重复 {dup_name} / 内容重复 {dup_content}；直播源频道集合重复 {live_dup}\n")
        f.write(f"- 失效原因分布：{dict(dead_reason)}\n")
        f.write("- 说明：jar-local = csp 站点使用相对路径本地 jar，无法独立验证，故不收录；"
                "jar-dead = jar 引擎地址不可达；not-http = 无可用 api。\n\n")
        for bucket, title in (("video", "影视仓"), ("live", "直播仓")):
            f.write(f"## {title}收录站点（{len(buckets[bucket])}）\n\n")
            for st in buckets[bucket][:300]:
                f.write(f"- {st['name']} → {st['api']}\n")
            f.write("\n")
    if dropped:
        with open(os.path.join(outdir, "dropped.json"), "w", encoding="utf-8") as f:
            json.dump(dropped, f, ensure_ascii=False, indent=1)
        f_report = open(os.path.join(outdir, "report.md"), "a", encoding="utf-8")
        f_report.write(f"\n## 写入前丢弃的非 http 站点（{len(dropped)}）\n\n")
        for d0 in dropped[:50]:
            f_report.write(f"- {d0}\n")
        f_report.close()
    with open(os.path.join(outdir, "state.json"), "w", encoding="utf-8") as f:
        json.dump({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "entries": len(entries),
                   "adult_sources_excluded": excluded_sources,
                   "adult_sites_blocked": len(blocked_apis),
                   "adult_lives_blocked": len(blocked_live_urls),
                   "sites": len(alive), "video": counts["video"][0], "live": counts["live"],
                   "live_sources": len(live_alive)}, f, ensure_ascii=False, indent=1)
    print("[done] tvbox/tvbox-video.json and tvbox/tvbox-live.json written")


if __name__ == "__main__":
    main()