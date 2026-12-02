"""天体维基百科资料获取（GUI-free）。

双击星图中的天体时，不再直接跳转到外部浏览器（旧逻辑 ``info_links.get_info_url``
+ ``webbrowser.open`` 经常指向空搜索页或只有图没解说的 Aladin），而是：

1. 从天体 hit 字典派生一组「维基词条候选标题」（按类型智能选择语言与别名，
   例如行星优先中文名、深空天体优先英文名以拿到更稳定的实拍图）；
2. 依次用 Wikipedia REST ``/page/summary`` 接口查询，命中即返回
   ``{title, extract, image_url, page_url, lang}``；
3. 图片字节单独拉取，由调用方（面板）转成 QPixmap。

本模块不依赖任何 PySide/业务配置，可独立 import；网络走 ``client.cached_get``，
自动获得连接池、超时、重试与 TTL 缓存。

「全面检索」兜底：当所有精确候选词都未命中（404 或无摘要）时，会用维基
``action=query&list=search`` 接口按天体原名检索最相关的一条结果，再取它的摘要。
这样即使编号/别名不标准（例如某些中文星官细分名），也能尽力给出相关内容，
而不是一片空白。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from app.api.client import cached_get, get_session, get_wiki_session, get_with_fallback

# 摘要/搜索缓存 1 天：同一天体反复双击无需重复联网
_SUMMARY_TTL = 60 * 60 * 24

# 去除天体名里的前缀 emoji（⭐ 🪐 🌙 🌑 等）与变体选择符
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u2B00-\u2BFF\u2190-\u21FF\u2300-\u23FF]",
    flags=re.UNICODE,
)

# 判断是否含汉字（用于区分中/英文搜索的相关性判据）
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 行星：中文名 -> 英文名（维基英文条目更全、图更稳定）
_PLANET_EN = {
    "水星": "Mercury",
    "金星": "Venus",
    "地球": "Earth",
    "火星": "Mars",
    "木星": "Jupiter",
    "土星": "Saturn",
    "天王星": "Uranus",
    "海王星": "Neptune",
    "冥王星": "Pluto",
}

# 亮星：常见中文名 -> 英文维基条目标题（覆盖绝大多数会被双击的恒星）。
# 数据集 BRIGHT_STARS 里所有「有国际通用英文名」的中文专名都应补到这里，
# 这样即使中文维基因网络不通而失败时，仍可命中英文维基拿到解说+实拍图。
_STAR_EN = {
    # —— 原有映射 ——
    "天狼星": "Sirius",
    "织女星": "Vega",
    "牛郎星": "Altair",
    "河鼓二": "Altair",
    "大角星": "Arcturus",
    "北极星": "Polaris",
    "参宿四": "Betelgeuse",
    "参宿七": "Rigel",
    "心宿二": "Antares",
    "南门二": "Alpha Centauri",
    "五车二": "Capella",
    "毕宿五": "Aldebaran",
    "轩辕十四": "Regulus",
    "北河三": "Pollux",
    "北河二": "Castor",
    "角宿一": "Spica",
    "天津四": "Deneb",
    "娄宿三": "Hamal",
    "老人星": "Canopus",
    "南河三": "Procyon",
    "北落师门": "Fomalhaut",
    "大陵五": "Algol",
    "贯索四": "Alphecca",
    "弧矢七": "Naos",
    "造父一": "Delta Cephei",
    "辇道增七": "Albireo",
    "天琴座α": "Vega",
    "天蝎座α": "Antares",
    "猎户座α": "Betelgeuse",
    "猎户座β": "Rigel",
    "牧夫座α": "Arcturus",
    "大犬座α": "Sirius",
    "天鹰座α": "Altair",
    "小犬座α": "Procyon",
    "御夫座α": "Capella",
    "金牛座α": "Aldebaran",
    "狮子座α": "Regulus",
    "双子座β": "Pollux",
    "双子座α": "Castor",
    "室女座α": "Spica",
    "南鱼座α": "Fomalhaut",
    # —— 新增：BRIGHT_STARS 中此前缺失英文名的中文专名 ——
    "水委一": "Achernar",
    "土司空": "Diphda",
    "马腹一": "Hadar",
    "十字架二": "Acrux",
    "尾宿八": "Shaula",
    "北斗一": "Dubhe",
    "北斗二": "Merak",
    "北斗三": "Phecda",
    "北斗四": "Megrez",
    "北斗五": "Alioth",
    "北斗六": "Mizar",
    "北斗七": "Alkaid",
    "渐台二": "Sulafat",
    "天大将军": "Almach",
    "阁道三": "Segin",
    "开阳伴": "Alcor",
    "玉衡": "Alioth",
}

# 人造卫星：中文名 -> 英文名
_SAT_EN = {
    "国际空间站": "International Space Station",
    "中国空间站": "Tiangong space station",
    "天宫空间站": "Tiangong space station",
    "天宫": "Tiangong space station",
    "哈勃空间望远镜": "Hubble Space Telescope",
    "哈勃望远镜": "Hubble Space Telescope",
    "国际通信卫星": "Intelsat",
}


def _clean(name: str) -> str:
    """去掉前缀 emoji 与首尾空白。"""
    return _EMOJI_RE.sub("", name or "").strip()


def _paren_common(raw: str) -> str:
    """从 'M1(Crab Nebula)' 形式提取括号内的常见名（若有）。"""
    m = re.search(r"[（(]([^（）()]+)[)）]", raw or "")
    return m.group(1).strip() if m else ""


def _cat_oid(name: str) -> str:
    """从 'M1(Crab Nebula)' 形式解析出星表编号 'M1'。"""
    return name.split("(")[0].strip()


_CATALOG_RE = re.compile(r"\b(M|NGC|IC|HIP|HD|HR|TYC|SAO)\s*\d", re.IGNORECASE)


def _is_catalog_id(s: str) -> bool:
    """判断是否为星表编号（含数字前缀），维基通常无对应条目。

    注意：'M' 必须后接数字（``\\bM\\d``），否则会误判含字母 M 的普通星名
    （如 Mizar、Mirfak、Markab）或彗星名中的 M，导致这些天体被当成星表编号、
    跳过维基查询而显示空白面板。
    """
    if not s:
        return True
    return bool(_CATALOG_RE.search(s))


def _is_ascii_letters(s: str) -> bool:
    return bool(s) and all(c.isascii() and (c.isalpha() or c.isspace()) for c in s)


def _minor_wiki_candidates(name: str) -> List[Tuple[str, str]]:
    """小行星 / 彗星 的维基候选标题。

    目录名形如 ``"谷神星 1 Ceres"`` / ``"灶神星 4 Vesta"`` / ``"C/2020 F3 (NEOWISE)"``，
    若直接拿整串查维基必然 404。这里规范化为维基真实条目标题：

    - 英文：``"1 Ceres"``（编号+专名，维基标准写法）、并补 ``"Ceres"``（去编号兜底）；
    - 中文：前缀连续汉字 ``"谷神星"``；
    - 彗星括号里的专名（如 ``NEOWISE``）也作为补充候选。

    纯编号、无中文名也无专名的小天体返回空列表 —— 它们通常没有维基词条，
    调用方会回退到详情面板的本地轨道数据，而不是显示成「无内容」。
    """
    raw = _clean(name)
    if not raw:
        return []

    zh = ""
    m = re.match(r"^([\u4e00-\u9fff]+)", raw)
    if m:
        zh = m.group(1)

    # 英文 / 编号部分
    en = ""
    if "/" in raw:
        # 彗星 provisional designation：``C/2020 F3 (NEOWISE)`` -> ``C/2020 F3``
        en = re.split(r"[（(]", raw)[0].strip()
    else:
        m = re.search(r"\d+\s+[A-Za-z][\w\-]*", raw)
        if m:
            en = m.group(0).strip()
    if not en:
        m = re.search(r"[A-Za-z][\w\-\s]*?(?=\s*[（(]|$|\s+[\u4e00-\u9fff])", raw)
        if m:
            en = m.group(0).strip()

    # 彗星 / 小行星括号里的专名（NEOWISE、阿波罗…）
    mp = re.search(r"[（(]([^（）()]+)[)）]", raw)
    paren = mp.group(1).strip() if mp else ""

    cands: List[Tuple[str, str]] = []
    if en:
        cands.append((en, "en"))
        bare = re.sub(r"^\d+\s+", "", en).strip()  # "1 Ceres" -> "Ceres"
        if bare and bare != en:
            cands.append((bare, "en"))
    if paren:
        cands.append((paren, "zh" if not _is_ascii_letters(paren) else "en"))
    if zh and zh not in [c[0] for c in cands]:
        cands.append((zh, "zh"))

    # 去重保序
    seen = set()
    out: List[Tuple[str, str]] = []
    for c in cands:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out



def _aircraft_family(code: Optional[str]) -> Optional[Tuple[str, str]]:
    """ADS-B 的 ICAO 机型代码 -> ``(中文维基标题, 英文维基标题)``；无法识别返回 None。

    统一归到机型「系列」条目而非具体子型号：子型号（如 B738=波音737-800）多数
    没有独立词条，系列条目（波音737）图文最全，且维基会自动跟随重定向。
    """
    c = (code or "").strip().upper()
    if not c:
        return None
    # 波音 737 MAX：B37M / B38M / B39M / B3XM
    if re.fullmatch(r"B3[0-9X]M", c):
        return ("波音737MAX", "Boeing 737 MAX")
    # 波音 7x7：B712/B732…B78X，第 3 位即系列数字
    m = re.fullmatch(r"B7([1-9])[0-9A-Z]", c)
    if m:
        return (f"波音7{m.group(1)}7", f"Boeing 7{m.group(1)}7")
    # 空客窄体：A318/A319/A320/A321 与 neo 系列 A19N/A20N/A21N
    if re.fullmatch(r"A(31[89]|32[01]|19N|20N|21N)", c):
        return ("空中巴士A320系列", "Airbus A320 family")
    # 空客宽体：A33x/A34x/A35x/A38x
    m = re.fullmatch(r"A3([3-8])[0-9A-Z]", c)
    if m:
        return (f"空中巴士A3{m.group(1)}0", f"Airbus A3{m.group(1)}0")
    if re.fullmatch(r"BCS[13]", c):
        return ("空中巴士A220", "Airbus A220")
    if re.fullmatch(r"E1[79][05]|E29[05]|E7[05][A-Z]", c):
        return ("巴西航空工业E喷射机", "Embraer E-Jet family")
    if c.startswith("CRJ"):
        return ("庞巴迪CRJ系列客机", "Bombardier CRJ")
    if re.fullmatch(r"AT4[0-9]", c):
        return ("ATR 42", "ATR 42")
    if re.fullmatch(r"AT7[0-9]", c):
        return ("ATR 72", "ATR 72")
    if re.fullmatch(r"DH8[A-D]", c):
        return ("庞巴迪Dash 8", "De Havilland Canada Dash 8")
    if c in ("SU95", "SU9"):
        return ("苏霍伊超级喷射机100", "Sukhoi Superjet 100")
    if c == "C919":
        return ("中国商飞C919", "Comac C919")
    if c in ("ARJ21", "AJ27"):
        return ("中国商飞ARJ21", "Comac ARJ21")
    if re.fullmatch(r"MD1[13]", c):
        return ("麦道MD-11", "McDonnell Douglas MD-11")
    if re.fullmatch(r"MD8[0-9]|MD9[0-9]", c):
        return ("麦道MD-80", "McDonnell Douglas MD-80")
    return None


def _aircraft_family_from_text(text: Optional[str]) -> Optional[Tuple[str, str]]:
    """从机型描述文本（如 '737-800'、'A320系列'）兜底推导机型系列。

    含 ``/`` 的多机型描述（如 'A320/737系列'，来自呼号前缀的粗略猜测）无法确定
    具体机型，返回 None，避免给出张冠李戴的资料。
    """
    t = (text or "").strip().upper()
    if not t or "/" in t:
        return None
    m = re.search(r"A(3\d\d)", t)
    if m:
        return _aircraft_family("A" + m.group(1))
    m = re.search(r"7([1-9])7", t)
    if m:
        return (f"波音7{m.group(1)}7", f"Boeing 7{m.group(1)}7")
    return None


def get_body_wiki_query(obj: dict) -> List[Tuple[str, str]]:
    """根据天体 hit 字典返回维基查询候选列表 ``[(title, lang), ...]``。

    顺序即尝试优先级：靠前的命中即采用。返回空列表表示该类型不适合走维基
    （如航空器、纯星表编号恒星），调用方应回退到本地观测数据。
    """
    if not isinstance(obj, dict):
        return []
    obj_type = (obj.get("type") or "").lower()
    raw_name = (obj.get("name") or "").strip()
    name = _clean(raw_name)

    if obj_type == "sun":
        return [("太阳", "zh"), ("Sun", "en")]

    if obj_type == "moon":
        return [("月球", "zh"), ("Moon", "en")]

    if obj_type == "planet":
        en = _PLANET_EN.get(name)
        cands = [(name, "zh")] if name else []
        if en:
            cands.append((en, "en"))
        return cands or [("行星", "zh")]

    if obj_type == "star":
        # 中文专名 -> 英文候选
        en = _STAR_EN.get(name)
        cands: List[Tuple[str, str]] = []
        if name:
            if _is_ascii_letters(name):
                # 已是英文专名（如 Vega），英文维基命中率最高
                cands.append((name, "en"))
            elif not _is_catalog_id(name):
                cands.append((name, "zh"))
                if en:
                    cands.append((en, "en"))
            # 星表编号（如 HIP 32349）维基基本无条目，直接放弃在线查询
        return cands

    if obj_type == "dso":
        # 关键修复：dso_catalog.json 里 id 形如 "M031"/"NGC0292"/"IC4592"，
        # 维基条目却是 "Messier 31"/"NGC 292"/"IC 4592"（M 去补零、NGC/IC
        # 在数字前加空格并去前导零）。直接拿原始 id 查必然 404，必须规范化。
        oid = _cat_oid(name)
        common = _paren_common(raw_name)
        cands: List[Tuple[str, str]] = []
        u = oid.upper()
        if u.startswith("M"):
            try:
                num = str(int(re.sub(r"\D", "", oid)))
            except ValueError:
                num = oid[1:].strip()
            cands.append((f"Messier {num}", "en"))
            cands.append((f"梅西耶{num}", "zh"))
        elif u.startswith("NGC") or u.startswith("IC"):
            m = re.match(r"(NGC|IC)\s*0*(\d+)", u)
            if m:
                norm = f"{m.group(1)} {int(m.group(2))}"
                cands.append((norm, "en"))
                cands.append((norm, "zh"))
            # 兜底：保留原始编号（某些维基条目可能用无空格写法）
            cands.append((oid, "en"))
        elif oid:
            cands.append((oid, "en"))
            cands.append((oid, "zh"))
        # 括号内常见名（若有，且与编号不同）作为补充候选
        if common and common != oid:
            cands.append((common, "en" if _is_ascii_letters(common) else "zh"))
        return cands

    if obj_type == "satellite":
        en = _SAT_EN.get(name)
        cands = [(name, "zh")] if name else []
        if en:
            cands.append((en, "en"))
        return cands

    if obj_type in ("asteroid", "comet", "minor"):
        return _minor_wiki_candidates(name)

    if obj_type == "aircraft":
        # 呼号（CCA1234）本身没有维基条目，真正有资料的是「机型」。
        fam = _aircraft_family(obj.get("aircraft_type")) or _aircraft_family_from_text(
            obj.get("aircraft_model") or obj.get("model")
        )
        if not fam:
            return []
        zh, en = fam
        return [(zh, "zh"), (en, "en")]

    return []


def _summary_url(lang: str, title: str) -> str:
    safe = quote(title.replace(" ", "_"), safe="")
    return f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{safe}"


def _build_ok(data: Dict, lang: str, title: str) -> Optional[Dict]:
    """从 REST summary JSON 构造规范化结果；缺摘要或消歧义页则返回 None。"""
    if data.get("type") == "disambiguation":
        return None
    extract = data.get("extract")
    if not isinstance(extract, str) or not extract.strip():
        return None
    image_url = None
    for key in ("thumbnail", "originalimage"):
        node = data.get(key)
        if isinstance(node, dict) and isinstance(node.get("source"), str) and node["source"]:
            image_url = node["source"]
            break
    cu = data.get("content_urls")
    desktop = cu.get("desktop") if isinstance(cu, dict) else None
    page_url = desktop.get("page") if isinstance(desktop, dict) else None
    return {
        "ok": True,
        "lang": lang,
        "title": data.get("title", title),
        "extract": extract.strip(),
        "description": data.get("description", ""),
        "image_url": image_url,
        "page_url": page_url or data.get("page_url") or "",
    }


def _search_relevant(hint: str, title: str) -> bool:
    """判断搜索结果 ``title`` 是否与原名 ``hint`` 真正相关，避免误导命中。

    例如搜「天琴增一」可能返回「古琴」（乐器），标题不含「天琴」应判为不相关。
    - 标题与原名完全相同 -> 相关；
    - 英文：二者互含 -> 相关；
    - 中文：取原名前两个汉字作为关键片段，片段出现在标题中 -> 相关
      （「天琴增一」取「天琴」，可匹配「天琴座α/织女星」但排除「古琴」）。
    """
    if not title:
        return False
    if title == hint:
        return True
    if not _CJK_RE.search(hint):
        h, t = hint.lower(), title.lower()
        return h in t or t in h
    chars = [c for c in hint if _CJK_RE.match(c)]
    if len(chars) >= 2:
        return "".join(chars[:2]) in title
    return hint in title


# 维基网络不可达时 cached_get 返回这些错误码；遇到其一即可判定「不是词条不存在，
# 而是网络不通」，应立即放弃后续候选词与兜底搜索，避免面板卡在加载态数分钟。
_NETWORK_ERRORS = frozenset({"connection_error", "timeout", "ssl_error", "unknown"})

# 维基查询专用超时：网络不可达时一次短超时即返回，配合无重试 Session 快速回退。
_WIKI_TIMEOUT = 6


def _is_network_error(data) -> bool:
    if not isinstance(data, dict):
        return False
    code = data.get("code")
    return (data.get("error") in _NETWORK_ERRORS or
            isinstance(code, int) and (code in (403, 429) or 500 <= code < 600))


def _wiki_search(title_hint: str, lang: str) -> Optional[List[str]]:
    """用维基 search API 按原名检索最相关的若干结果标题（最多 3 条）；无结果返回 []。"""
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "list": "search",
        "srsearch": title_hint,
        "srlimit": 3,
        "format": "json",
    }
    data = cached_get(
        url, params=params, ttl=_SUMMARY_TTL, timeout=_WIKI_TIMEOUT,
        session=get_wiki_session(),
    )
    titles: List[str] = []
    if _is_network_error(data):
        return None
    if isinstance(data, dict) and isinstance(data.get("query"), dict):
        for r in data["query"].get("search") or []:
            t = r.get("title") if isinstance(r, dict) else None
            if isinstance(t, str) and t:
                titles.append(t)
    return titles


def _search_hint(obj: dict) -> Optional[str]:
    """生成用于搜索兜底的原名提示；对无意义类型（呼号/编号恒星）返回 None。"""
    obj_type = (obj.get("type") or "").lower()
    if obj_type in ("sun", "moon"):
        return None
    if obj_type == "aircraft":
        # 呼号搜索无意义，改用机型英文名（如 "Boeing 737"）作为检索词
        fam = _aircraft_family(obj.get("aircraft_type")) or _aircraft_family_from_text(
            obj.get("aircraft_model") or obj.get("model")
        )
        return fam[1] if fam else None
    name = _clean(obj.get("name") or "")
    if not name:
        return None
    # 纯星表编号（HIP/HD/NGC…）维基无对应条目，搜索也是浪费请求
    if obj_type == "star" and _is_catalog_id(name):
        return None
    return name


def fetch_wiki_summary(obj) -> Dict:
    """查维基摘要；返回规范化结果或错误结构。

    成功::
        {"ok": True, "lang": "en", "title": "Sirius",
         "extract": "...", "image_url": "https://...", "page_url": "https://..."}
    失败::
        {"ok": False, "reason": "not_found" | "network" | "error" | "unsupported",
         "detail": "..."}

    注意：维基在部分网络（如中国大陆）下会被屏蔽，连接会被静默丢弃。
    一旦某个候选词出现网络错误（而非 404），立刻放弃其余候选与兜底搜索，
    返回 ``reason="network"``，让面板秒级回退到本地观测数据，而不是卡在
    「正在获取资料…」数分钟。
    """
    candidates = get_body_wiki_query(obj)
    tried = []
    net_failed = False
    for title, lang in candidates:
        tried.append(f"{lang}:{title}")
        data = cached_get(
            _summary_url(lang, title), ttl=_SUMMARY_TTL, timeout=_WIKI_TIMEOUT,
            session=get_wiki_session(),
        )
        if _is_network_error(data):
            # 网络不通：后续候选（同主机）必然同样失败，无需再等
            net_failed = True
            break
        if isinstance(data, dict) and data.get("error"):
            continue  # 404 / 无摘要等「词条本身问题」才尝试下一个候选
        ok = _build_ok(data, lang, title) if isinstance(data, dict) else None
        if ok:
            return ok

    if net_failed:
        return {"ok": False, "reason": "network", "detail": "；".join(tried)}

    if not candidates:
        return {"ok": False, "reason": "unsupported", "detail": "该类型暂无在线资料"}

    # —— 全面检索兜底：精确候选全失败时，按原名检索最相关条目 ——
    # 必须对结果做相关性过滤，否则可能把「天琴增一」误匹配成「古琴」之类无关条目。
    hint = _search_hint(obj)
    if hint:
        for lang in ("zh", "en"):
            titles = _wiki_search(hint, lang)
            if titles is None:
                return {"ok": False, "reason": "network", "detail": "；".join(tried)}
            for t in titles:
                if not _search_relevant(hint, t):
                    continue
                data = cached_get(
                    _summary_url(lang, t), ttl=_SUMMARY_TTL, timeout=_WIKI_TIMEOUT,
                    session=get_wiki_session(),
                )
                if _is_network_error(data):
                    return {"ok": False, "reason": "network", "detail": "；".join(tried)}
                ok = _build_ok(data, lang, t) if isinstance(data, dict) else None
                if ok:
                    return ok
                tried.append(f"search:{lang}:{t}")

    return {"ok": False, "reason": "not_found", "detail": "；".join(tried)}


def fetch_image_bytes(url: str, timeout: int = 20) -> Optional[bytes]:
    """拉取维基图片字节（不走 JSON 缓存）。失败返回 None。"""
    if not url:
        return None
    try:
        limit = 8 * 1024 * 1024
        with get_with_fallback(url, session=get_wiki_session(), timeout=timeout, stream=True) as resp:
            if resp.status_code != 200 or int(resp.headers.get("Content-Length", 0)) > limit:
                return None
            content = bytearray()
            for chunk in resp.iter_content(64 * 1024):
                if len(content) + len(chunk) > limit:
                    return None
                content.extend(chunk)
            return bytes(content) or None
    except (OSError, ValueError):
        return None
    return None
