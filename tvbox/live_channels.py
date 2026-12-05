"""Offline, standard-library-only IPTV channel parsing and aggregation.

``parse_playlist`` returns one ``{name, url, ...}`` record per stream.  It does
not decide whether a source is adult; callers must reject an adult source using
its original body *before* selecting channels.  ``merge_channels`` applies the
conservative Chinese-channel policy and returns stations with a sorted ``urls``
list.  Optional ``url_metadata`` keeps per-stream headers and player options.
No function performs I/O or evaluates configuration code.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from functools import lru_cache
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

__all__ = ["decode_playlist", "parse_playlist", "is_chinese_channel", "merge_channels", "render_m3u", "render_demo_txt"]

_SCHEMES = frozenset({"http", "https", "rtmp", "rtmps", "rtsp", "udp", "rtp"})
# These are source/configuration/documents, not individual playable streams.
_NON_STREAM_EXT = re.compile(
    r"\.(?:json[5c]?|html?|xhtml|xml|txt|m3u|ya?ml|js|py|css|png|jpe?g|gif|svg|webp|ico)$",
    re.IGNORECASE,
)
_ATTR = re.compile(r'''([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s,]+))''')
_MULTI_URL = re.compile(r"#(?=(?:https?|rtmps?|rtsp|udp|rtp)://)", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_OPT_KEY = re.compile(r"[A-Za-z0-9_.:-]+\Z")
_HEADER_KEY = re.compile(r"[A-Za-z0-9-]+\Z")
_HEADER_OPTIONS = {
    "http-user-agent": "User-Agent",
    "http-referrer": "Referer",
    "http-referer": "Referer",
    "http-origin": "Origin",
    "http-cookie": "Cookie",
}
_TRADITIONAL = str.maketrans({
    "臺": "台", "灣": "湾", "國": "国", "廣": "广", "東": "东", "門": "门",
    "鳳": "凤", "聞": "闻", "衛": "卫", "視": "视", "綜": "综", "藝": "艺",
    "資": "资", "訊": "讯", "財": "财", "經": "经", "娛": "娱", "樂": "乐",
    "華": "华", "語": "语", "閩": "闽", "晉": "晋", "陝": "陕", "龍": "龙",
    "寧": "宁", "遼": "辽", "蘇": "苏", "慶": "庆", "雲": "云", "貴": "贵",
    "烏": "乌", "魯": "鲁", "濟": "济", "鄭": "郑", "長": "长", "連": "连",
    "瀋": "沈", "陽": "阳", "陰": "阴", "爾": "尔", "齊": "齐", "無": "无",
    "線": "线", "麗": "丽", "濱": "滨", "澤": "泽", "莊": "庄", "島": "岛",
    "煙": "烟", "濰": "潍", "臨": "临", "馬": "马", "銅": "铜", "張": "张",
    "關": "关", "義": "义", "蘭": "兰", "漢": "汉", "峽": "峡",
    "豐": "丰", "懷": "怀", "婁": "娄", "賓": "宾", "達": "达", "貢": "贡",
    "壽": "寿", "審": "审", "體": "体", "兒": "儿", "紀": "纪", "實": "实",
    "愛": "爱", "間": "间", "緯": "纬", "鏡": "镜", "蓮": "莲", "開": "开",
    "電": "电", "齡": "龄", "懸": "悬", "環": "环", "亞": "亚", "歐": "欧",
    "韓": "韩", "鮮": "鲜", "紐": "纽", "倫": "伦", "賽": "赛", "術": "术",
    "數": "数", "頻": "频", "農": "农", "業": "业", "書": "书", "畫": "画",
    "風": "风", "劇": "剧", "場": "场", "發": "发", "現": "现", "檔": "档",
    "純": "纯", "粵": "粤", "簡": "简", "閒": "闲", "標": "标", "清": "清",
    "藍": "蓝", "測": "测", "試": "试", "聯": "联", "動": "动",
    "維": "维", "羅": "罗", "黨": "党", "網": "网", "際": "际", "話": "话",
    "隴": "陇", "錫": "锡", "錦": "锦", "撫": "抚", "鶴": "鹤", "樹": "树",
    "廈": "厦", "巖": "岩", "寶": "宝", "邊": "边", "極": "极",
    "雞": "鸡", "鴨": "鸭", "雙": "双", "畢": "毕", "銳": "锐", "貞": "贞",
    "肅": "肃", "隨": "随", "荊": "荆", "榮": "荣", "壹": "壹", "僑": "侨",
    "駐": "驻", "滬": "沪", "黽": "黾", "寰": "寰", "岡": "冈", "雜": "杂",
})

_REGIONS = frozenset("""
北京 天津 上海 重庆 河北 河南 湖北 湖南 山东 山西 陕西 四川 贵州 云南 广东 广西 福建 江西 江苏 浙江 安徽
辽宁 吉林 黑龙江 内蒙古 海南 甘肃 青海 宁夏 新疆 西藏 香港 澳门 台湾 台北 新北 台中 台南 高雄 基隆 新竹
嘉义 苗栗 彰化 南投 云林 屏东 宜兰 花莲 台东 澎湖 金门 连江
广州 深圳 珠海 佛山 东莞 中山 江门 惠州 汕头 湛江 梅州 潮州 肇庆 茂名 韶关 清远 揭阳 汕尾 阳江 河源 云浮
南京 苏州 无锡 常州 南通 扬州 徐州 镇江 泰州 盐城 淮安 连云港 宿迁 杭州 宁波 温州 嘉兴 湖州 绍兴 金华
台州 舟山 衢州 丽水 福州 厦门 泉州 漳州 莆田 龙岩 南平 三明 宁德 济南 青岛 烟台 威海 潍坊 济宁 淄博
泰安 临沂 日照 德州 东营 滨州 菏泽 枣庄 聊城 武汉 鄂州 黄石 宜昌 襄阳 荆州 荆门 孝感 黄冈 咸宁 随州
十堰 恩施 仙桃 潜江 天门 神农架 长沙 株洲 湘潭 衡阳 常德 岳阳 邵阳 益阳 郴州 永州 怀化 娄底 湘西 张家界
成都 绵阳 乐山 宜宾 泸州 德阳 广元 遂宁 内江 南充 达州 眉山 资阳 雅安 自贡 攀枝花 广安 巴中 凉山 甘孜 阿坝
郑州 洛阳 开封 南阳 安阳 新乡 濮阳 许昌 漯河 商丘 周口 信阳 驻马店 三门峡 鹤壁 济源 平顶山 合肥 芜湖 蚌埠
马鞍山 安庆 黄山 阜阳 淮南 淮北 滁州 六安 宣城 铜陵 池州 亳州 宿州 石家庄 唐山 保定 邯郸 秦皇岛 沧州 衡水
承德 张家口 邢台 廊坊 南昌 九江 赣州 吉安 宜春 萍乡 上饶 抚州 景德镇 鹰潭 新余 沈阳 大连 鞍山 抚顺 锦州
丹东 阜新 朝阳 营口 辽阳 铁岭 盘锦 葫芦岛 本溪 长春 四平 通化 延边 辽源 白山 松原 白城 哈尔滨 齐齐哈尔
牡丹江 佳木斯 大庆 鸡西 伊春 七台河 黑河 绥化 双鸭山 大兴安岭 太原 大同 阳泉 长治 晋城 晋中 忻州 临汾 吕梁
运城 朔州 西安 咸阳 宝鸡 渭南 铜川 延安 榆林 汉中 安康 商洛 南宁 柳州 桂林 北海 玉林 梧州 钦州 贵港 百色
防城港 贺州 河池 崇左 来宾 海口 三亚 儋州 昆明 大理 丽江 曲靖 玉溪 保山 昭通 普洱 临沧 楚雄 红河 文山
西双版纳 德宏 怒江 迪庆 贵阳 遵义 安顺 六盘水 铜仁 毕节 黔东南 黔南 黔西南 兰州 天水 白银 金昌 酒泉 武威
定西 平凉 庆阳 陇南 张掖 嘉峪关 临夏 甘南 银川 石嘴山 吴忠 固原 中卫 西宁 海东 呼和浩特 包头 鄂尔多斯 赤峰
呼伦贝尔 通辽 乌海 巴彦淖尔 乌兰察布 锡林郭勒 阿拉善 兴安 乌鲁木齐 昌吉 克拉玛依 哈密 阿克苏 喀什 库尔勒
伊犁 和田 塔城 阿勒泰 博尔塔拉 克孜勒苏 吐鲁番 石河子 拉萨 日喀则 昌都 林芝 山南 那曲 阿里
""".split())
_REGIONS_LONGEST = sorted(_REGIONS, key=lambda value: (-len(value), value))
_PROVINCES = frozenset("""
北京 天津 上海 重庆 河北 河南 湖北 湖南 山东 山西 陕西 四川 贵州 云南 广东 广西 福建 江西 江苏 浙江 安徽
辽宁 吉林 黑龙江 内蒙古 海南 甘肃 青海 宁夏 新疆 西藏 香港 澳门 台湾
""".split())
_CHANNEL_WORDS = re.compile(
    r"卫视|电视|频道|新闻|综合|影视|公共|经济|财经|都市|城市|体育|少儿|儿童|生活|法治|科教|交通|教育|"
    r"农村|农业|文旅|文化|文艺|娱乐|时尚|剧场|购物|纪实|纪录|卡通|民生|资讯|健康|政法|青年|戏曲|[0-9]"
)
_DOMESTIC_NAMES = (
    "东方卫视", "东方影视", "东方财经", "东方购物", "第一财经", "五星体育", "纪实人文", "纪实科教",
    "金鹰卡通", "金鹰纪实", "炫动卡通", "哈哈炫动", "卡酷少儿", "优漫卡通", "嘉佳卡通", "南方卫视",
    "广东珠江", "广东南方",
    "大湾区卫视", "东南卫视", "海峡卫视", "三沙卫视", "兵团卫视", "农林卫视",
    "凤凰中文", "凤凰资讯", "凤凰香港", "凤凰卫视", "香港卫视", "澳门卫视", "莲花卫视", "澳门莲花",
    "澳视澳门", "澳视新闻", "澳视体育", "澳视综艺", "澳广视中文", "翡翠台", "无线翡翠", "无线新闻",
    "无线财经", "无线财金", "有线新闻", "有线财经", "香港开电视", "港台电视31", "港台电视32", "港台电视33",
    "台视", "中视", "华视", "公视", "民视", "大爱", "人间卫视", "中天", "东森", "三立", "年代新闻",
    "年代综合", "壹电视", "纬来", "龙华", "八大", "寰宇新闻", "非凡新闻", "非凡商业", "镜电视",
)
_CCTV_PAY_NAMES = (
    "风云剧场", "风云音乐", "风云足球", "怀旧剧场", "第一剧场", "世界地理", "兵器科技", "女性时尚",
    "央视台球", "文化精品", "高尔夫网球", "卫生健康", "中学生", "发现之旅", "老故事", "书画", "电视指南",
)
_CHINESE_COUNTRIES = frozenset({
    "cn", "chn", "prc", "china", "peoplesrepublicofchina", "hk", "hkg", "hongkong", "hongkongchina",
    "mo", "mac", "macau", "macao", "macauchina", "macaochina", "tw", "twn", "taiwan", "taiwanchina",
    "republicofchina", "中国", "中华人民共和国", "中华民国", "中国大陆", "大陆", "香港", "澳门", "台湾",
    "中国香港", "中国澳门", "中国台湾",
})
_CHINESE_LANGUAGES = frozenset({
    "zh", "zho", "chi", "zhcn", "zhhk", "zhmo", "zhtw", "zhhans", "zhhant", "zhhanscn", "zhhanttw",
    "zhhanthk", "cmn", "cmnhans", "cmnhant", "yue", "yuehk", "wuu", "nan", "hak", "gan", "cdo", "cjy",
    "chinese", "mandarin", "cantonese", "mandarinchinese", "cantonesechinese", "chinesemandarin",
    "chinesecantonese", "chinesesimplified", "chinesetraditional", "hakka", "hokkien", "minnan", "wu",
    "中文", "汉语", "普通话", "国语", "粤语", "闽南语", "客家话", "客家语", "潮州话", "台语", "上海话", "沪语",
})
_UNKNOWN = frozenset({"", "unknown", "undefined", "null", "none", "na", "未知", "未分类"})
_FOREIGN_TEXT = re.compile(
    r"美国|英国|法国|德国|日本|韩国|朝鲜|新加坡|马来西亚|印度|印尼|印度尼西亚|泰国|越南|缅甸|菲律宾|"
    r"俄罗斯|澳大利亚|澳洲|加拿大|新西兰|纽西兰|土耳其|沙特|阿拉伯|巴西|意大利|西班牙|葡萄牙|"
    r"欧美|日韩|外国|国外|外语|海外|境外外语|欧洲|非洲|美洲|"
    r"(?<![a-z])(?:usa?|uk|japan|korea|singapore|malaysia|france|germany|russia|australia|canada|"
    r"thailand|vietnam|india|indonesia|united\s*states|united\s*kingdom|foreign)(?![a-z])",
    re.IGNORECASE,
)
_FOREIGN_BRANDS = re.compile(
    r"(?<![a-z])(?:bbc|cnn|nhk|kbs|fox(?:sports?|news|movies)?|cbs|nbc|abc|pbs|msnbc|cnbc|"
    r"sky(?:sports?|news)?|france\s*24|al[ -]?jazeera|arirang|euronews|cgtn|discovery|national\s*geographic|"
    r"hbo|cinemax|axn)|法国24|半岛电视|福克斯|福斯|探索频道|国家地理",
    re.IGNORECASE,
)
_NON_CHINESE_LABEL = re.compile(
    r"英语|英文|外国语|外语|非中文|非汉语|法语|德语|俄语|西班牙语|西语|阿拉伯语|阿语|日语|韩语|朝鲜语|葡语|葡文|"
    r"蒙语|蒙文|蒙古语|藏语|藏文|维语|维文|维吾尔语|哈萨克语|哈语|朝语|彝语|壮语|"
    r"安多卫视|康巴卫视|延边卫视|明珠台|TVB[- _]*PEARL|VIUTV[- _]*(?:SIX|6)|"
    r"RTHK[- _]*34|港台电视34|TAIWAN[- _]*PLUS|台湾PLUS|台湾\+|"
    r"(?<![a-z])(?:english|french|german|russian|spanish|arabic|japanese|korean|portuguese|hindi|"
    r"thai|vietnamese|mongolian|tibetan|uyghur|pearl|en|eng|fr|fra|de|deu|ger|es|spa|ar|ara|ru|rus|ja|jpn|ko|kor|pt|por)(?![a-z])|"
    r"CCTV[- _]?NEWS",
    re.IGNORECASE,
)
_GENERIC_GROUPS = frozenset({
    "", "中国", "中国大陆", "CHINA", "CN", "央视", "央视频道", "卫视", "卫视频道", "地方",
    "地方台", "地方频道", "中国频道", "高清", "超清", "直播", "综合", "新闻", "港澳台", "港台", "电视", "电视直播",
})
_GENERIC_NAMES = re.compile(
    r"(?:新闻|综合|新闻综合|都市|生活|影视|公共|经济|体育|少儿|科教|教育|文化|娱乐|法治|文旅|交通|农业|农村|购物)"
    r"(?:电视)?(?:台|频道)?\Z"
)
_QUALITY = re.compile(
    r"超高清|超清|极清|高清|标清|蓝光|原画|高码率|低码率|高码|低码|"
    r"(?<![a-z])(?:full\s*hd|fhd|uhd|hd|sd|hdr|sdr|hevc|h[. ]?26[45]|[0-9]{3,4}p|[0-9]{2,3}fps)(?![a-z])",
    re.IGNORECASE,
)


def _text(value) -> str:
    if not isinstance(value, str) or _CONTROL.search(value):
        return ""
    return value.strip()


def _norm(value: str) -> str:
    return unicodedata.normalize("NFKC", value).translate(_TRADITIONAL)


def _compact(value: str) -> str:
    return re.sub(r"[\W_]+", "", _norm(value).casefold())


def _values(value) -> str:
    if isinstance(value, (list, tuple)):
        return "/".join(_values(part) for part in value)
    # Preserve unsafe metadata until validation, rather than silently erasing
    # an explicit country/language conflict or a line-injection attempt.
    if isinstance(value, str) and _CONTROL.search(value):
        return value
    return _text(value)


def _evidence_status(value, accepted: frozenset) -> int:
    """1 = affirmative, 0 = absent, -1 = explicit incompatible metadata."""
    raw = _values(value)
    if _CONTROL.search(raw):
        return -1
    if not raw:
        return 0
    whole = _compact(raw)
    if whole in accepted:
        return 1
    if whole in _UNKNOWN:
        return 0
    tokens = [_compact(part) for part in re.split(r"[,;/|+&，、；]+", raw)]
    meaningful = [part for part in tokens if part not in _UNKNOWN]
    return 1 if meaningful and all(part in accepted for part in meaningful) else -1


def _safe_map(value, *, headers=False) -> dict:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    pattern = _HEADER_KEY if headers else _OPT_KEY
    for key, item in value.items():
        key = _text(key)
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            item = str(item)
        item = _text(item)
        if not key or not item or not pattern.fullmatch(key):
            continue
        if headers:
            key = "-".join(part.capitalize() for part in key.split("-"))
            if key.casefold() == "referer":
                key = "Referer"
        result[key] = item
    return result


_ROUTE_QUERY_KEYS = frozenset({
    "id", "channel", "cid", "chid", "channelid", "channel_id", "channel-id",
    "chanid", "chan_id", "liveid", "live_id", "streamid", "stream_id", "vid",
})
_OPAQUE_QUERY_KEYS = frozenset({
    "token", "access_token", "auth_token", "playtoken", "jwt", "key", "auth",
    "auth_key", "authorization", "sign", "signature", "wssecret", "txsecret",
    "hdnts", "hdnea",
})
_ROUTE_LABEL = re.compile(r"\$(?:(?:LR[•·]|线路|可回放)[^|&#?]*|加载慢|陕西电信酒店)(?=[&#?]|\Z)", re.I)


def _strip_route_label(address: str) -> str:
    """Remove explicit TVBox annotations, preserving opaque tokens and query fields."""
    if _CONTROL.search(address):
        return address
    for match in reversed(list(_ROUTE_LABEL.finditer(address))):
        prefix = address[:match.start()]
        if "?" in prefix:
            last_parameter = prefix.partition("?")[2].rsplit("&", 1)[-1]
            key = unquote(last_parameter.partition("=")[0]).casefold()
            # Complete human route metadata is distinct from ordinary token data.
            complete_label = re.fullmatch(r"\$LR[•·]\d+[•·]IPV[46]『线路\d+』", address[match.start():match.end()], re.I)
            if key in _OPAQUE_QUERY_KEYS and not complete_label:
                continue
        address = prefix + address[match.end():]
    return address


def _url(value, base_url="", *, logo=False) -> str:
    value = _text(value)
    if not value or any(char.isspace() for char in value) or any(char in value for char in '<>"\\'):
        return ""
    # Reject encoded control characters as well as literal line injection.
    decoded = value
    for _ in range(3):
        if _CONTROL.search(decoded):
            return ""
        updated = unquote(decoded)
        if updated == decoded:
            break
        decoded = updated
    if _CONTROL.search(decoded):
        return ""
    try:
        parts = urlsplit(value)
        if not parts.scheme:
            base = urlsplit(_text(base_url))
            if base.scheme.casefold() not in {"http", "https"} or not base.hostname:
                return ""
            value = urljoin(base_url, value)
            parts = urlsplit(value)
        scheme = parts.scheme.casefold()
        if scheme not in ({"http", "https"} if logo else _SCHEMES) or not parts.hostname:
            return ""
        if not logo and any(key.casefold() in _ROUTE_QUERY_KEYS and not value.strip()
                            for key, value in parse_qsl(parts.query, keep_blank_values=True)):
            return ""
        port = parts.port  # Raises for malformed/out-of-range ports.
        if port is not None and port <= 0:
            return ""
        if scheme in {"udp", "rtp"}:
            if port is None or parts.password is not None or parts.username not in {None, ""}:
                return ""
            ipaddress.ip_address(parts.hostname)
        elif not re.fullmatch(r"[^\s/@?#:]+|[0-9a-fA-F:.%]+", parts.hostname):
            return ""
        if not logo and _NON_STREAM_EXT.search(unquote(parts.path).rstrip("/")):
            return ""
        # Host case is immaterial; keep explicit ports, path, and the exact query.
        userinfo, separator, authority = parts.netloc.rpartition("@")
        netloc = (userinfo + separator if separator else "") + authority.lower()
        return urlunsplit((scheme, netloc, parts.path, parts.query, ""))
    except (TypeError, ValueError, UnicodeError):
        return ""


def _url_parts(value, base_url="") -> tuple[str, dict]:
    if not isinstance(value, str):
        return "", {}
    # Kodi's pipe syntax is separate from the stream query, so it must not be
    # discarded with a URL fragment or used to distinguish duplicate streams.
    address, separator, parameters = value.partition("|")
    headers = _safe_map(dict(parse_qsl(parameters, keep_blank_values=True)), headers=True) if separator else {}
    return _url(_strip_route_label(address), base_url), headers


def _name_parts(value):
    if isinstance(value, str):
        if value:
            yield value
    elif isinstance(value, (list, tuple)):
        for part in value:
            yield from _name_parts(part)


def _merge_metadata(*sources) -> dict:
    """Union compatible playback fields; lexical minimum wins each conflict.

    The rule is commutative and does not create duplicate URLs. VLC HTTP options
    and their pipe-header equivalents are kept consistent with each other.
    """
    merged = {}
    for kind in ("headers", "options"):
        values = {}
        for source in sources:
            if not isinstance(source, Mapping):
                continue
            for key, value in _safe_map(source.get(kind, {}), headers=kind == "headers").items():
                values[key] = min(values.get(key, value), value)
        if values:
            merged[kind] = values
    options = merged.get("options", {})
    headers = merged.get("headers", {})
    for header in set(_HEADER_OPTIONS.values()):
        keys = [key for key in options if _HEADER_OPTIONS.get(key.casefold()) == header]
        if keys:
            values = [options[key] for key in keys]
            if header in headers:
                values.append(headers[header])
            headers[header] = min(values)
            for key in keys:
                options[key] = headers[header]
    if headers:
        merged["headers"] = headers
    return {kind: dict(sorted(values.items())) for kind, values in sorted(merged.items())}


def _entry(name, address, meta, base_url="") -> dict | None:
    name = _text(name)
    if not name:
        return None
    address, inline_headers = _url_parts(address, base_url)
    if not address:
        return None
    result = {"name": name, "url": address}
    for key in ("tvg_id", "tvg_name", "group", "country", "language"):
        value = _values(meta.get(key, ""))
        if _CONTROL.search(value):
            return None
        if value:
            result[key] = value
    names = list(_name_parts(meta.get("name_evidence", [])))
    if any(_CONTROL.search(value) for value in names):
        return None
    if names:
        result["name_evidence"] = list(dict.fromkeys(names))
    logo = _url(meta.get("logo", ""), base_url, logo=True)
    if logo:
        result["logo"] = logo
    for key in ("headers", "options"):
        values = _safe_map(meta.get(key, {}), headers=key == "headers")
        if key == "headers":
            values.update(inline_headers)
        if values:
            result[key] = values
    return result


def _extinf(line: str) -> tuple[str, dict] | None:
    quote = ""
    comma = -1
    for index, char in enumerate(line):
        if char in "\"'":
            if not quote:
                quote = char
            elif quote == char:
                quote = ""
        elif char == "," and not quote:
            comma = index
            break
    if comma < 0:
        return None
    attributes = {}
    for match in _ATTR.finditer(line[:comma]):
        key = match.group(1).casefold()
        value = html.unescape(next(part for part in match.groups()[1:] if part is not None))
        # Conflicting region/language/group attributes must not erase evidence.
        if key in {"tvg-country", "tvg-language", "group-title", "tvg-name"} and key in attributes:
            value = attributes[key] + "/" + value
        attributes[key] = value
    aliases = {"tvg-id": "tvg_id", "tvg-name": "tvg_name", "tvg-logo": "logo", "group-title": "group",
               "tvg-country": "country", "tvg-language": "language"}
    meta = {target: attributes[source] for source, target in aliases.items() if attributes.get(source)}
    name = html.unescape(line[comma + 1:].strip()) or meta.get("tvg_name", "")
    return name, meta


def _parse_m3u(lines: list[str], base_url: str) -> list[dict]:
    entries = []
    pending = None
    for original in lines:
        line = original.strip()
        upper = line.upper()
        if upper.startswith("#EXTINF:"):
            pending = _extinf(line)
        elif upper.startswith("#EXTGRP:") and pending:
            groups = (pending[1].get("group", ""), line.partition(":")[2].strip())
            pending[1]["group"] = " / ".join(dict.fromkeys(group for group in groups if group))
        elif upper.startswith(("#EXTVLCOPT:", "#KODIPROP:")) and pending:
            key, separator, value = line.partition(":")[2].partition("=")
            if separator:
                if upper.startswith("#KODIPROP:"):
                    key = "kodi:" + key
                pending[1].setdefault("options", {}).update(_safe_map({key: value}))
                header = _HEADER_OPTIONS.get(key.casefold())
                if header:
                    pending[1].setdefault("headers", {}).update(_safe_map({header: value}, headers=True))
        elif line and not line.startswith("#"):
            if pending:
                item = _entry(pending[0], line, pending[1], base_url)
                if item:
                    entries.append(item)
            pending = None
    return entries


def _parse_txt(lines: list[str], base_url: str) -> list[dict]:
    entries = []
    group = ""
    for original in lines:
        line = original.strip()
        if not line or line.startswith(("#", "//", "<")) or "," not in line:
            continue
        name, address = (part.strip() for part in line.split(",", 1))
        if address.casefold() == "#genre#":
            group = _text(name)
            continue
        if not name or not address:
            continue
        # TXT uses #http:// as a multi-line delimiter; split it BEFORE defrag.
        for value in _MULTI_URL.split(address):
            item = _entry(name, value, {"group": group}, base_url)
            if item:
                entries.append(item)
    return entries


_JSON_META = {
    "tvg_id": ("tvg-id", "tvg_id", "epg_id", "epgId"),
    "tvg_name": ("tvg-name", "tvg_name"),
    "logo": ("tvg-logo", "tvg_logo", "logo", "icon", "pic"),
    "group": ("group-title", "group_title", "group", "groupTitle", "group_name", "category"),
    "country": ("tvg-country", "tvg_country", "country", "countries"),
    "language": ("tvg-language", "tvg_language", "language", "languages", "lang"),
}
_JSON_URLS = ("url", "urls", "playUrl", "play_url", "streamUrl", "stream_url", "stream", "streams")
_JSON_CHILDREN = ("groups", "lives", "channels", "data", "items", "list", "result")


def _first(node: Mapping, keys, default=""):
    for key in keys:
        if key in node and node[key] not in (None, "", [], {}):
            return node[key]
    return default


def _json_meta(node: Mapping, inherited: dict) -> dict:
    meta = dict(inherited)
    names = list(_name_parts(inherited.get("name_evidence", [])))
    for key in ("name_evidence", "name", "title", "channel_name", "channelName", "tvg-name", "tvg_name"):
        names.extend(_name_parts(node.get(key, "")))
    if names:
        # Canonical tvg_name may change on a child route; veto evidence cannot.
        meta["name_evidence"] = list(dict.fromkeys(names))
    for target, keys in _JSON_META.items():
        values = [_values(node[key]) for key in keys if key in node and _values(node[key])]
        if values:
            if target in {"country", "language", "group"}:
                if inherited.get(target):
                    values.insert(0, _values(inherited[target]))
                meta[target] = "/".join(dict.fromkeys(values))
            else:
                meta[target] = values[0]
    for key in ("headers", "options"):
        values = _safe_map(node.get(key, {}), headers=key == "headers")
        if values:
            meta[key] = {**meta.get(key, {}), **values}
    return meta


def _json_urls(value, meta: dict, depth=0):
    if depth > 24:
        return
    if isinstance(value, str):
        for address in _MULTI_URL.split(value):
            yield address, meta
    elif isinstance(value, list):
        for item in value:
            yield from _json_urls(item, meta, depth + 1)
    elif isinstance(value, Mapping):
        child_meta = _json_meta(value, meta)
        keys = [key for key in _JSON_URLS if key in value]
        if keys:
            for key in keys:
                yield from _json_urls(value[key], child_meta, depth + 1)
        else:
            # A mapping under an explicit `urls` field may name its lines.
            for key, item in value.items():
                if (key not in {"name", "title", "channel_name", "channelName", "name_evidence", "headers", "options"}
                        and not any(key in aliases for aliases in _JSON_META.values())):
                    yield from _json_urls(item, child_meta, depth + 1)


def _parse_json(payload, base_url: str) -> list[dict]:
    entries = []

    def visit(node, inherited, depth=0):
        if depth > 24:
            return
        if isinstance(node, list):
            for child in node:
                visit(child, inherited, depth + 1)
            return
        if not isinstance(node, Mapping):
            return
        meta = _json_meta(node, inherited)
        name = _first(node, ("name", "tvg-name", "tvg_name", "channel_name", "channelName", "title"))
        children = [key for key in _JSON_CHILDREN if isinstance(node.get(key), (list, dict))]
        url_keys = [key for key in _JSON_URLS if key in node]
        if name and url_keys:
            for key in url_keys:
                for address, url_meta in _json_urls(node[key], meta):
                    item = _entry(name, address, url_meta, base_url)
                    if item:
                        entries.append(item)
        if children:
            if not url_keys and isinstance(name, str) and _text(name):
                own_group = meta.get("group", "")
                if name not in own_group:
                    meta["group"] = " / ".join(part for part in (own_group, name) if part)
            for key in children:
                visit(node[key], meta, depth + 1)

    visit(payload, {})
    return entries


def decode_playlist(raw) -> str:
    """Strictly decode a source before any source-level safety filtering.

    UTF-8 (with an optional BOM) is tried before GB18030. Neither path ever
    substitutes replacement characters. Invalid bytes or forbidden C0/C1
    controls raise UnicodeError; tab, carriage return and newline are allowed.
    The returned source text is otherwise preserved for whole-source checks.
    """
    if isinstance(raw, (bytes, bytearray)):
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeError:
            text = raw.decode("gb18030")
    elif isinstance(raw, str):
        text = raw.lstrip("\ufeff")
    else:
        raise TypeError("playlist must be text or bytes")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]", text):
        raise UnicodeError("playlist contains forbidden control characters")
    return text


def parse_playlist(raw, base_url="") -> list[dict]:
    """Parse M3U, Chinese TXT genre lists, or JSON channel containers.

    Relative stream/logo references are resolved only against an HTTP(S) base.
    JSON source/configuration links, unsupported protocols, and unsafe records
    are ignored. Metadata is kept for the caller's source-level safety checks.
    Unreadable source bytes are rejected by the shared strict decoder.
    """
    if isinstance(raw, (dict, list)):
        return _parse_json(raw, base_url)
    try:
        raw = decode_playlist(raw).strip()
    except (TypeError, UnicodeError):
        return []
    if not raw or raw.startswith("<"):
        return []
    if raw.startswith(("{", "[")):
        try:
            return _parse_json(json.loads(raw), base_url)
        except (ValueError, RecursionError):
            return []
    lines = raw.splitlines()
    if any(line.strip().upper().startswith(("#EXTM3U", "#EXTINF:")) for line in lines):
        return _parse_m3u(lines, base_url)
    return _parse_txt(lines, base_url)


def _clean_name(value: str) -> str:
    value = _norm(value)
    value = "".join(char for char in value if unicodedata.category(char) not in {"So", "Sk", "Cf"} and char not in "\ufe0f\ufe0e\u20e3")
    # 4K/8K are native CCTV station identities, but ordinary quality suffixes
    # on e.g. 湖南卫视. Protect those identities before removing decorations.
    native_ultra = re.match(r"(?i)^(?:CCTV|中国中央电视台|中央电视台|央视)[\s-]*[48]\s*K", value)
    value = re.sub(r"(?i)(?:FULL\s*HD|FHD|UHD|HD|SD|HDR|SDR)(?=$|[^a-z])", "", value)
    value = _QUALITY.sub("", value)
    if not native_ultra:
        value = re.sub(r"(?i)(?<![0-9])(?:4K|8K)(?![a-z0-9])", "", value)
    value = re.sub(r"(?i)(?<![a-z0-9])(?:ipv[46]|备用|电信|联通|移动)(?![a-z0-9])", "", value)
    value = re.sub(r"[\s\[\](){}【】《》〈〉|｜·•★☆_]+", "", value)
    value = re.sub(r"^\d{1,3}[.、:-]+(?=(?:CCTV|CETV|BRTV|BTV))", "", value, flags=re.I)
    value = value.strip("-—–:：,，。.").upper()
    if value.endswith("NOT24/7"):
        base = value[:-len("NOT24/7")].rstrip("-—–:：")
        if base and _known_chinese_name(base):
            return _clean_name(base)
    return value


def _central_name(name: str) -> str:
    compact = name.replace("-", "")
    compact = re.sub(r"^(?:中国中央电视台|中央电视台|央视)", "CCTV", compact)
    compact = re.sub(r"^中国教育(?:电视台|电视)?", "CETV", compact)
    for prefix, maximum in (("CCTV", 17), ("CETV", 4)):
        if not compact.startswith(prefix):
            continue
        tail = compact[len(prefix):]
        if prefix == "CCTV" and re.match(r"(?:4K|8K)(?![A-Z0-9])", tail):
            return "CCTV-" + tail[:2]
        match = re.match(r"(\d{1,2})(\+|PLUS)?(.*)\Z", tail)
        if not match:
            numerals = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
                        "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15, "十六": 16, "十七": 17}
            for numeral in sorted(numerals, key=len, reverse=True):
                if tail.startswith(numeral) and tail[len(numeral):] in {"", "台", "套", "频道", "综合", "新闻", "体育"}:
                    number = numerals[numeral]
                    if number <= maximum:
                        return f"{prefix}-{number}"
            continue
        number, plus, suffix = int(match[1]), match[2], match[3]
        if 1 <= number <= maximum and (not plus or (prefix == "CCTV" and number == 5)) and not re.search(r"[A-Z0-9+]", suffix):
            return f"{prefix}-{number}" + ("+" if plus else "")
    return ""


def _region(value: str) -> str:
    value = _clean_name(value)
    matches = [region for region in _REGIONS_LONGEST if region in value]
    if not matches:
        return ""
    # Prefer an identified city to its enclosing province. Without this,
    # 山东 / 青岛 and 山东 / 济南 would both become 山东新闻综合.
    local = [region for region in matches if region not in _PROVINCES]
    return max(local or matches, key=lambda region: (value.rfind(region), len(region), region))


_STATION_ALIASES = {
    "凤凰中文": "凤凰中文台", "凤凰卫视中文台": "凤凰中文台", "凤凰卫视中文": "凤凰中文台",
    "凤凰资讯": "凤凰资讯台", "凤凰卫视资讯台": "凤凰资讯台", "凤凰卫视资讯": "凤凰资讯台",
    "上海卫视": "东方卫视", "福建东南卫视": "东南卫视",
    "RTHK31": "港台电视31", "RTHK32": "港台电视32", "RTHK33": "港台电视33",
    "上海东方影视": "东方影视", "北京卫视": "BRTV北京卫视", "北京新闻": "BRTV新闻",
    "北京新闻频道": "BRTV新闻",
    "北京文艺": "BRTV文艺", "北京科教": "BRTV科教", "北京影视": "BRTV影视",
    "北京财经": "BRTV财经", "北京体育": "BRTV体育休闲", "北京体育休闲": "BRTV体育休闲",
    "北京生活": "BRTV生活", "北京青年": "BRTV青年", "北京卡酷少儿": "BRTV卡酷少儿",
}
_BRTV_CHANNELS = {
    "卫视": "北京卫视", "体育": "体育休闲", "卡酷": "卡酷少儿", "卡酷动画": "卡酷少儿",
    "1": "北京卫视", "2": "文艺", "3": "科教", "4": "影视", "5": "财经",
    "6": "体育休闲", "7": "生活", "8": "青年", "9": "新闻", "10": "卡酷少儿",
}
_NAME_KEYS = ("name", "title", "channel_name", "channelName", "tvg_name", "tvg-name", "name_evidence")
_AUDIO_LABEL = re.compile(r"广播(?!电视)|电台|之声|音频", re.I)
_ENGLISH_AUDIO = re.compile(r"(?<![A-Z])(?:RADIO|AUDIO)(?![A-Z])", re.I)
_EVENT_REPLAY = re.compile(r"(?<!可)回放|单场(?:赛事|比赛)?|定时赛事|赛事预告|比赛预告")
_EVENT_VERSUS = re.compile(r"(?<![A-Z])VS\.?(?![A-Z])|对阵|对决", re.I)
_EVENT_TIME = re.compile(
    r"(?<!\d)(?:20\d{2}[-/.年](?:0?[1-9]|1[0-2])[-/.月](?:0?[1-9]|[12]\d|3[01])日?|"
    r"(?:0?[1-9]|1[0-2])[-/.月](?:0?[1-9]|[12]\d|3[01])日?|"
    r"(?:[01]?\d|2[0-3])[:：][0-5]\d|20\d{2}赛季|第[一二三四五六七八九十百\d]+轮)(?!\d)"
)
_EVENT_SPORT = re.compile(r"村超|世界杯|中超|英超|欧冠|NBA|CBA|足球|篮球|决赛|小组赛|揭幕战", re.I)


def _station_alias(name: str) -> str:
    """Only explicit station aliases, never inferred shared-city identities."""
    name = re.sub(r"^RTHK-(3[123])$", r"RTHK\1", name)
    name = _STATION_ALIASES.get(name, name)
    match = re.fullmatch(r"(?:BRTV|BTV)-?(.+)", name)
    if match:
        tail = match[1]
        if tail.endswith("频道") and tail[:-2] in {
            "新闻", "文艺", "科教", "影视", "财经", "体育", "体育休闲", "生活", "青年", "卡酷少儿",
        }:
            tail = tail[:-2]
        name = "BRTV" + _BRTV_CHANNELS.get(tail, tail)
    return name


def _not_tv_station(entry: Mapping, evidence: list[str]) -> bool:
    for value in evidence:
        clean = _clean_name(value)
        if _AUDIO_LABEL.search(clean):
            return True
        english = re.sub(r"RADIO\s*(?:AND\s*|&\s*)?(?:TELEVISION|TV)", "", value, flags=re.I)
        if _ENGLISH_AUDIO.search(english):
            return True
        if re.search(r"民语|民族语", clean):
            return True
        if _EVENT_REPLAY.search(clean):
            return True
    names = [_norm(value) for key in _NAME_KEYS for value in _name_parts(entry.get(key, "")) if value.strip()]
    scheduled = any(_EVENT_TIME.search(value) for value in evidence)
    if not scheduled:
        return False
    if any(_EVENT_VERSUS.search(value) for value in names):
        return True
    for value in names:
        clean = _clean_name(value)
        is_central = bool(_central_name(clean)) or clean in {"CCTV" + part for part in _CCTV_PAY_NAMES}
        if not is_central and _EVENT_SPORT.search(value):
            return True
    return False


# These broadcaster/locality names cannot establish Han-language programming
# from geography plus generic CN/zh metadata. Unverified identities are unknown,
# not assertions about a particular present-day or historical channel language.
_MULTILINGUAL_PLACES = frozenset("""
新疆 乌鲁木齐 昌吉 克拉玛依 哈密 阿克苏 喀什 库尔勒 伊犁 和田 塔城 阿勒泰 博尔塔拉 克孜勒苏
吐鲁番 石河子 五家渠 图木舒克 巴音郭楞 哈萨克 柯尔克孜 维吾尔
西藏 拉萨 日喀则 昌都 林芝 山南 那曲 阿里
内蒙古 内蒙 呼和浩特 包头 鄂尔多斯 赤峰 呼伦贝尔 通辽 乌海 巴彦淖尔 乌兰察布 锡林郭勒 阿拉善 兴安
延边 延吉 珲春 图们 敦化 龙井 和龙 汪清 安图
德宏 怒江 迪庆 西双版纳 楚雄 红河 文山 凉山 甘孜 阿坝 甘南 临夏 玉树 果洛 黄南 海西 海北 海南藏族
黔东南 黔南 黔西南 湘西 恩施
""".split())
_MULTILINGUAL_PREFIX = re.compile("^(?:" + "|".join(map(re.escape, sorted(_MULTILINGUAL_PLACES, key=lambda v: (-len(v), v)))) + ")")
_MULTILINGUAL_MAIN_CHINESE = frozenset({"新疆卫视", "西藏卫视", "内蒙古卫视"})
_MULTILINGUAL_BRANDS = (("XJTV", "新疆"), ("YBTV", "延边"), ("YATV", "延边"), ("XZTV", "西藏"), ("NMTV", "内蒙古"))
_HAN_NAME = re.compile(r"(?<![非无])(?:汉语|中文|普通话|国语)|(?<![A-Z])(?:MANDARIN|CHINESE)(?![A-Z])", re.I)
_CHANNEL_NUMBER = re.compile(r"(\d+|[〇零一二三四五六七八九十百两壹贰叁肆伍陆柒捌玖拾佰]+)(.*)\Z")
_NUMERAL_TRANSLATION = str.maketrans("〇两壹贰叁肆伍陆柒捌玖拾佰", "零二一二三四五六七八九十百")


def _channel_number(value: str) -> int | None:
    value = value.translate(_NUMERAL_TRANSLATION)
    if value.isdecimal():
        return int(value) if len(value) < 5 else None
    units = {word: number for number, word in enumerate("零一二三四五六七八九")}
    if value in units:
        return units[value]
    match = re.fullmatch(r"([一二三四五六七八九])?十([一二三四五六七八九])?", value)
    if match:
        return units.get(match[1], 1) * 10 + units.get(match[2], 0)
    return None


@lru_cache(maxsize=8192)
def _multilingual_identity(value: str) -> int | None:
    """-1 known conflict; 0 unproved; 1 proven Chinese name; None outside scope."""
    core = _clean_name(value)
    core = re.sub(r"^\d+[.、:：-]+", "", core)
    for prefix in ("中国大陆", "中国", "CHINA"):
        if core.startswith(prefix):
            core = core[len(prefix):]
            break
    candidates = [core] + [re.sub(r"^(?:省|市)", "", core[len(p):])
                           for p in sorted(_PROVINCES, key=lambda v: (-len(v), v)) if core.startswith(p)]
    for candidate in candidates:
        candidate = candidate.lstrip("-—–:：")
        for official, short in (("新疆维吾尔自治区", "新疆"), ("内蒙古自治区", "内蒙古"),
                                ("西藏自治区", "西藏"), ("延边朝鲜族自治州", "延边")):
            if candidate.startswith(official):
                candidate = short + candidate[len(official):]
                break
        for brand, locality in _MULTILINGUAL_BRANDS:
            if candidate.startswith(brand):
                candidate = locality + candidate[len(brand):]
                break
        # 黑龙江甘南县 is not 甘南藏族自治州. Prefix matching also avoids
        # 佛山南海/南昌都市/大兴安岭 accidentally matching 山南/昌都/兴安.
        if candidate.startswith("甘南县"):
            continue
        match = _MULTILINGUAL_PREFIX.match(candidate)
        if not match:
            continue
        locality = match[0]
        tail = candidate[len(locality):]
        tail = re.sub(r"^(?:(?:广播电视总台|广播电视台|电视总台|电视台|电视|卫视|频道|TV|台|汉语|中文|普通话|国语|第)|[-—–:：.、])+", "", tail)
        numbered = _CHANNEL_NUMBER.fullmatch(tail)
        number = _channel_number(numbered[1]) if numbered else None
        # Only stable negative identities supplied by review are hard vetoes;
        # no historical 5/6/7/8/9 numbering table is assumed to be current.
        if (locality == "新疆" and number in {2, 3}) or (locality == "延边" and number == 1):
            return -1
        if re.search(r"非中文|非汉语|非普通话|非国语|外国语|双语|多语|语种不明|未知语种", candidate):
            return 0
        if re.sub(r"[-—–:：]", "", candidate) in _MULTILINGUAL_MAIN_CHINESE or _HAN_NAME.search(candidate):
            return 1
        if locality == "延边" and number == 2 and numbered and re.fullmatch(
            r"(?:台|套)?(?:汉语)?(?:新闻)?(?:综合)?(?:电视台|电视|频道)?", numbered[2]
        ):
            return 1
        return 0
    return None


def _multilingual_evidence_allows(entry: Mapping, names: list[str]) -> bool:
    # Preserve inherited/current negative alias evidence, but an inherited
    # regional container name is not the identity of every channel inside it.
    if any(_multilingual_identity(value) == -1
           for key in _NAME_KEYS for value in _name_parts(entry.get(key, ""))):
        return False
    statuses = [_multilingual_identity(value) for value in names if value]
    if 0 in statuses or -1 in statuses:
        return False
    if 1 in statuses or any(_known_chinese_name(value) for value in names if value):
        return True
    # An explicit different city's station is not reclassified by the source
    # group. This does not turn its place name or number into language evidence.
    if any(_clean_name(value).startswith(region) for value in names if value
           for region in _REGIONS_LONGEST):
        return True
    mixed_scope = any(_multilingual_identity(value) is not None
                      for key in ("group", "group-title", "group_title")
                      for value in _name_parts(entry.get(key, "")))
    return not mixed_scope or any(_HAN_NAME.search(_norm(value)) for value in names if value)


def _known_chinese_name(value: str) -> bool:
    """Positive station identity only; callers check all negative evidence first."""
    clean = _station_alias(_clean_name(value))
    multilingual = _multilingual_identity(clean)
    if multilingual is not None:
        return multilingual == 1
    if clean in _STATION_ALIASES.values():
        return True
    if _central_name(clean):
        return True
    if clean.startswith("CCTV") and any(clean[4:].startswith(part) for part in _CCTV_PAY_NAMES):
        return True
    if clean.startswith("CETV早期教育") or clean.startswith(_DOMESTIC_NAMES):
        return True
    if re.fullmatch(r"(?:TVBS|TVBS新闻|TVBS欢乐|VIUTV(?:99)?|HOY(?:TV|77|78|资讯)|RTHK[- ]?3[123])", clean):
        return True
    if re.match(r"TVB(?:翡翠|星河|经典|功夫|新闻|财经|财金|华语|PLUS|J2)", clean):
        return True
    if re.match(r"(?:BRTV|BTV)(?:[1-9]|北京|新闻|文艺|科教|影视|财经|体育|生活|青年|卡酷|纪实)", clean):
        return True
    return any(clean.startswith(region) and _CHANNEL_WORDS.search(clean[len(region):])
               for region in _REGIONS_LONGEST)


def is_chinese_channel(entry) -> bool:
    """Require Chinese origin AND language, with explicit conflicts winning.

    A recognized domestic Chinese station supplies both facts. Unknown names
    need separate origin and language evidence; Hanzi or a single CN/Chinese
    metadata field never suffices. Server geography is never consulted.
    """
    if not isinstance(entry, Mapping):
        return False
    name = _text(entry.get("name", ""))
    if not name:
        return False
    evidence = []
    for key in _NAME_KEYS + ("group", "group-title", "group_title"):
        for value in _name_parts(entry.get(key, "")):
            if _CONTROL.search(value):
                return False
            if value.strip():
                evidence.append(_norm(value))
    if _not_tv_station(entry, evidence):
        return False
    text = " / ".join(evidence + [_clean_name(value) for value in evidence])
    geography = text.replace("延边朝鲜族自治州", "延边")
    if _FOREIGN_TEXT.search(geography) or _FOREIGN_BRANDS.search(text) or _NON_CHINESE_LABEL.search(text):
        return False
    countries = [entry[key] for key in ("country", "countries", "tvg-country", "tvg_country") if entry.get(key)]
    languages = [entry[key] for key in ("language", "languages", "lang", "tvg-language", "tvg_language") if entry.get(key)]
    origins = [_evidence_status(value, _CHINESE_COUNTRIES) for value in countries]
    tongues = [_evidence_status(value, _CHINESE_LANGUAGES) for value in languages]
    if -1 in origins or -1 in tongues:
        return False
    names = [name, _text(entry.get("tvg_name", "")), _text(entry.get("tvg-name", ""))]
    if not _multilingual_evidence_allows(entry, names):
        return False
    if any(_known_chinese_name(value) for value in names if value):
        return True
    origin = 1 in origins
    chinese = 1 in tongues
    for key in ("group", "group-title", "group_title"):
        group = _norm(_text(entry.get(key, "")))
        region = _region(group)
        tokens = [_compact(part) for part in re.split(r"[/,;|，、；]+", group)]
        origin = origin or bool(region) or any(part in {
            "中国", "中国大陆", "中国频道", "大陆", "国内", "china", "cn", "央视", "央视频道", "港澳台", "港台"
        } for part in tokens)
        chinese = chinese or any(part in {
            "中文", "中文频道", "汉语", "汉语频道", "chinese", "chinesechannels", "中国中文", "国内中文"
        } for part in tokens)
        # A recognized genre scoped to a domestic city/province is a known
        # station pattern, unlike an arbitrary Chinese-looking unknown name.
        if region and any(_GENERIC_NAMES.fullmatch(_clean_name(value)) for value in names if value):
            chinese = True
    return bool(origin and chinese)


def _station(entry: Mapping) -> tuple[str, str]:
    name = _clean_name(_text(entry.get("name", "")))
    tvg_id = _text(entry.get("tvg_id", ""))
    stem = _compact(name) + "::"
    if re.fullmatch(re.escape(stem) + r"[0-9a-f]{16}", tvg_id):
        return tvg_id, name  # Preserve our scoped identity through rendering.
    if not _known_chinese_name(name):
        aliases = {_clean_name(_text(entry.get(key, ""))) for key in ("tvg_name", "tvg-name")}
        specific = {alias for alias in aliases if alias and not _GENERIC_NAMES.fullmatch(alias)
                    and _known_chinese_name(alias)}
        if len(specific) == 1:
            name = specific.pop()
    name = _station_alias(name)
    central = _central_name(name)
    if central:
        return central.casefold(), central
    if name in {"TVB翡翠", "TVB翡翠台", "无线翡翠", "无线翡翠台", "翡翠台"}:
        name = "TVB翡翠台"
    if _GENERIC_NAMES.fullmatch(name):
        group = _text(entry.get("group", ""))
        region = _region(group)
        display = region + name if region else name
        # EPG identity takes priority over broad province/group labels. A
        # province alone cannot distinguish all of its local news stations.
        if not tvg_id and region and (region not in _PROVINCES or region in {"北京", "天津", "上海", "重庆", "香港", "澳门"}):
            return _compact(display), display
        scope = _clean_name(group)
        if scope in _GENERIC_GROUPS:
            scope = ""
        identity = "epg:" + tvg_id if tvg_id else "url:" + entry["url"]
        value = json.dumps([region or scope, identity], ensure_ascii=False)
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
        return _compact(display) + "::" + digest, display
    return _compact(name), name


def _logo_rank(logo: str) -> tuple:
    placeholder = bool(re.search(r"default|placeholder|no[-_]?logo|blank|transparent", logo, re.I))
    return (placeholder, not logo.startswith("https://"), logo)


def _station_sort(channel: dict) -> tuple:
    name = channel["name"]
    match = re.fullmatch(r"CCTV-(\d+)([+K]?)", name)
    if match:
        return 0, int(match[1]) + (100 if match[2] == "K" else 0), match[2], name, channel["id"]
    match = re.fullmatch(r"CETV-(\d+)", name)
    if match:
        return 1, int(match[1]), "", name, channel["id"]
    return 2, 0, "", name.casefold(), channel["id"]


def merge_channels(entries: Iterable[dict], diagnostics: dict | None = None) -> list[dict]:
    """Filter and deterministically merge stations without losing route URLs.

    Queries and explicit ports remain significant.  HTTP fragments and repeated
    identical addresses do not create extra routes.  Ambiguous generic labels
    retain geographic/group/EPG scope rather than merging unrelated stations.
    Exact URLs claimed by multiple remaining station IDs are removed from all
    stations. Optional diagnostics reports per-call ambiguous_urls (URLs),
    ambiguous_routes (station/URL pairs), and empty_stations (pruned stations).
    """
    stations = {}
    for raw in entries:
        if not isinstance(raw, Mapping) or not is_chinese_channel(raw):
            continue
        item = _entry(raw.get("name", ""), raw.get("url", ""), raw)
        if not item:
            continue
        identifier, name = _station(item)
        if not identifier or not name:
            continue
        station = stations.setdefault(identifier, {
            "id": identifier, "name": name, "groups": set(), "logos": set(), "routes": {},
            "country": set(), "language": set(),
        })
        station["name"] = min(station["name"], name, key=lambda candidate: (len(candidate), candidate))
        if item.get("group"):
            station["groups"].add(_norm(item["group"]))
        if item.get("logo"):
            station["logos"].add(item["logo"])
        for key in ("country", "language"):
            if item.get(key):
                station[key].update(part for part in re.split(r"[/;|，、；]+", item[key]) if part)
        metadata = {key: item[key] for key in ("headers", "options") if item.get(key)}
        old = station["routes"].get(item["url"], {})
        station["routes"][item["url"]] = _merge_metadata(old, metadata)
    owners = {}
    for identifier, station in stations.items():
        for address in station["routes"]:
            owners.setdefault(address, set()).add(identifier)
    ambiguous = {address for address, identifiers in owners.items() if len(identifiers) > 1}
    ambiguous_routes = sum(len(owners[address]) for address in ambiguous)
    empty_stations = 0
    result = []
    for station in stations.values():
        for address in ambiguous.intersection(station["routes"]):
            del station["routes"][address]
        if not station["routes"]:
            empty_stations += 1
            continue
        name = station["name"]
        default_group = "央视频道" if name.startswith("CCTV-") else "教育频道" if name.startswith("CETV-") else "中国频道"
        groups = sorted(station["groups"], key=lambda group: (-bool(_region(group)), len(group), group))
        identifier = station["id"]
        canonical_group = ""
        if (re.fullmatch(r"cctv-(?:[1-9]|1[0-7]|[48]k|5\+)", identifier)
                or identifier in {_compact("CCTV" + part) for part in _CCTV_PAY_NAMES}):
            canonical_group = "央视频道"
        elif re.fullmatch(r"cetv-[1-4]", identifier) or identifier == _compact("CETV早期教育"):
            canonical_group = "教育频道"
        channel = {
            "id": station["id"], "name": name, "group": canonical_group or (groups[0] if groups else default_group),
            "logo": min(station["logos"], key=_logo_rank) if station["logos"] else "",
            "urls": sorted(station["routes"]),
        }
        for key in ("country", "language"):
            if station[key]:
                channel[key] = "/".join(sorted(station[key]))
        metadata = {address: station["routes"][address] for address in channel["urls"] if station["routes"][address]}
        if metadata:
            channel["url_metadata"] = metadata
        result.append(channel)
    if diagnostics is not None:
        diagnostics.update(ambiguous_urls=len(ambiguous), ambiguous_routes=ambiguous_routes,
                           empty_stations=empty_stations)
    return sorted(result, key=_station_sort)


def _demo_group(channel: Mapping) -> str:
    """Choose a stable human-readable category for the Guovin #genre# format."""
    name = _text(channel.get("name", ""))
    folded = name.casefold()
    if folded.startswith("cctv-") or folded.startswith("cctv"):
        return "📺央视频道"
    if folded.startswith("cetv"):
        return "📚教育频道"
    if any(token in name for token in ("香港", "澳门", "台湾", "港台", "凤凰中文台", "凤凰资讯台")):
        return "🌐港澳台频道"
    if "卫视" in name:
        return "📡卫视频道"
    if any(token in name for token in ("广东", "广州", "深圳", "珠海", "佛山", "东莞", "中山", "江门",
                                        "惠州", "汕头", "湛江", "梅州", "潮州", "肇庆", "茂名", "韶关",
                                        "清远", "揭阳", "汕尾", "阳江", "河源", "云浮")):
        return "☘️广东频道"
    return "🏙️地方频道"


def render_demo_txt(channels: Iterable[dict]) -> str:
    """Render grouped ``name,url`` rows using Guovin/iptv-api's #genre# syntax.

    The companion M3U remains available for players that need its extended
    per-route playback options. HTTP headers are carried in TXT's pipe syntax.
    """
    groups = {}
    for channel in channels:
        if not isinstance(channel, Mapping):
            continue
        name = _text(channel.get("name", "")).replace(",", "，")
        if not name or _CONTROL.search(name):
            continue
        addresses = channel.get("urls", [])
        if not isinstance(addresses, (list, tuple)):
            continue
        group = _demo_group(channel)
        routes = groups.setdefault(group, [])
        for raw_address in addresses:
            address, inline_headers = _url_parts(raw_address)
            if not address:
                continue
            per_url = channel.get("url_metadata", {})
            metadata = per_url.get(address, {}) if isinstance(per_url, Mapping) else {}
            if not isinstance(metadata, Mapping):
                metadata = {}
            headers = _safe_map(metadata.get("headers", channel.get("headers", {})), headers=True)
            headers.update(inline_headers)
            if headers:
                address += "|" + urlencode(sorted(headers.items()))
            routes.append((name, address))

    lines = []
    for group in ("📺央视频道", "📚教育频道", "📡卫视频道", "🌐港澳台频道", "☘️广东频道", "🏙️地方频道"):
        routes = groups.get(group, [])
        if not routes:
            continue
        lines.append(group + ",#genre#")
        lines.extend(name + "," + address for name, address in routes)
    return "\n".join(lines) + ("\n" if lines else "")


def render_m3u(channels: Iterable[dict]) -> str:
    """Render one EXTINF per address, keeping each station's routes together."""
    lines = ["#EXTM3U"]
    for channel in channels:
        if not isinstance(channel, Mapping):
            continue
        name = _text(channel.get("name", ""))
        identifier = _text(channel.get("id", "")) or name
        group = _text(channel.get("group", ""))
        if not name or any(isinstance(channel.get(key), str) and _CONTROL.search(channel[key]) for key in ("id", "name", "group", "logo")):
            continue
        logo = _url(channel.get("logo", ""), logo=True)
        attributes = {"tvg-id": identifier, "tvg-name": name, "tvg-logo": logo, "group-title": group}
        for key in ("country", "language"):
            value = _values(channel.get(key, ""))
            if value and not _CONTROL.search(value):
                attributes["tvg-" + key] = value
        extinf = "#EXTINF:-1 " + " ".join(f'{key}="{html.escape(value, quote=True)}"' for key, value in attributes.items()) + "," + html.escape(name, quote=False)
        addresses = channel.get("urls", [])
        if not isinstance(addresses, (list, tuple)):
            continue
        seen = set()
        for raw_address in addresses:
            address, inline_headers = _url_parts(raw_address)
            if not address or address in seen:
                continue
            seen.add(address)
            per_url = channel.get("url_metadata", {})
            metadata = per_url.get(address, {}) if isinstance(per_url, Mapping) else {}
            if not isinstance(metadata, Mapping):
                metadata = {}
            headers = _safe_map(metadata.get("headers", channel.get("headers", {})), headers=True)
            headers.update(inline_headers)
            options = _safe_map(metadata.get("options", channel.get("options", {})))
            lines.append(extinf)
            for key, value in sorted(options.items()):
                prefix, option = ("#KODIPROP:", key[5:]) if key.startswith("kodi:") else ("#EXTVLCOPT:", key)
                if option:
                    lines.append(prefix + option + "=" + value)
            if headers:
                address += "|" + urlencode(sorted(headers.items()))
            lines.append(address)
    return "\n".join(lines) + "\n"
