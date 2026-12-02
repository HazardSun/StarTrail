import math
import json
import hashlib
import os
import time
import threading
import logging
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

from app.config import config
from app.core.time_utils import site_now, site_tz, to_site
from app.api.client import get_session, get_with_fallback
from app.core.shutdown import is_shutting_down

try:
    from skyfield.api import (load as _sf_load, wgs84 as _sf_wgs84,
                               Star as _sf_Star, EarthSatellite as _sf_EarthSatellite)
    _SF_AVAILABLE = True
except ImportError:
    _sf_load = _sf_wgs84 = _sf_Star = _sf_EarthSatellite = None
    _SF_AVAILABLE = False

try:
    import numpy as _np
except ImportError:
    _np = None

# ══════════════════════════════════════════════════════════════════════════
# 恒星数据源：HYG v4.1（Hipparcos + Yale BSC + Gliese 合并，CC BY-SA-4.0）
#
# 原来这里是一张 48 行的硬编码表 BRIGHT_STARS，其中 15 行是整数坐标的占位数据
# （"北极增一"/"织女伴"/"天鹰增一"… 均非真实恒星）。现已换成 data/hyg_stars.json
# （108,071 颗，亮于 10 等），由 tools/build_hyg_stars.py 生成。
# 数据结构见 _load_hyg_stars()。
# ══════════════════════════════════════════════════════════════════════════
HYG_STARS_FILE = "hyg_stars.json"
HYG_ROWS: list = []
HYG_BY_MAG: list = []          # 按星等升序（亮者在前），便于切片取最亮的 N 颗
_HYG_LOADED = False
_HYG_LOCK = threading.Lock()


def _load_hyg_stars():
    """惰性加载 HYG 星表并建索引。线程安全；文件缺失时静默降级为空表。"""
    global _HYG_LOADED
    if _HYG_LOADED:
        return
    with _HYG_LOCK:
        if _HYG_LOADED:
            return
        path = DATA_DIR / HYG_STARS_FILE
        if not path.exists():
            logger.warning("HYG 星表缺失: %s", path)
            _HYG_LOADED = True
            return
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("HYG 星表加载失败: %s", e)
            _HYG_LOADED = True
            return
        # 旧目录会将缺失视差的 HYG 标记 100000 pc 换算成 326156 ly。
        # 此时绝对光度也由占位距离推得，应与距离一起留空。
        for row in rows:
            distance = row.get("d")
            if isinstance(distance, (float, int)) and distance >= 326156:
                row["d"] = row["l"] = None
        # 先写满 HYG_ROWS/HYG_BY_MAG，最后才发布 loaded 标志。
        HYG_ROWS.extend(rows)
        HYG_BY_MAG.extend(sorted(HYG_ROWS, key=lambda r: r.get("m", 99)))
        _HYG_LOADED = True


# 向后兼容的模块级名称。历史上的 BRIGHT_STARS 是 (name, ra, dec, mag, color) 元组列表，
# 只有 get_bright_stars_altaz 消费；现在统一走 HYG 表，这里保留空列表以防外部 import 报错。
BRIGHT_STARS: list = []


# 每档设备一次返回的星数上限。屏幕物理容纳约 400 颗即饱和，再多纯拖慢 paint；
# 但"相机/大型望远镜"档的语义是"能看到暗星"，所以放宽上限并按星等分层采样，
# 保证最亮的 400 颗之后仍能拿到一些暗星，而不是全部截断在 mag≈3.8。
MAX_STARS_PER_DEVICE = {
    "肉眼": 400,        # 亮于 5.5 等的可见部分（实际约 100~200 颗在地平上）
    "双筒望远镜": 600,
    "小型望远镜": 900,
    "大型望远镜": 1200,
    "相机": 1200,
    "相机/目镜": 1200,
}


# 亮星锚点：任何更大的设备都必须完整保留肉眼档的这 400 颗亮星。
# 旧抽样按全表等距切箱，会把亮星也一起抽掉（切到大型望远镜时 98% 的
# 肉眼恒星消失，星座主星突然不见），表现为「整个天空突然变了」。
NAKED_EYE_STAR_QUOTA = 400

# 望远镜档位按口径逐级累积：每一档只在前一档基础上新增暗星，
# 绝不移除任何已显示的恒星，这样切换设备时天空是连续变密而不是整体换一批。
_DEVICE_TIER_ORDER = (
    ("肉眼", 5.5),
    ("双筒望远镜", 9.0),
    ("小型望远镜", 12.0),
    ("大型望远镜", 99.0),
)
_ADVANCED_STAR_DEVICES = {"双筒望远镜", "小型望远镜", "大型望远镜", "相机/目镜", "相机"}
_STAR_TIERS = None
_STAR_TIER_LOCK = threading.Lock()


def _eligible_rows(cutoff: float) -> list:
    """HYG_BY_MAG 中亮于 cutoff 的连续前缀（已按星等升序）。"""
    out = []
    for r in HYG_BY_MAG:
        if r.get("m", 99) > cutoff:
            break
        out.append(r)
    return out


def _derive_device_star_tiers():
    """Generate all display tiers from the authoritative full catalog."""
    _load_hyg_stars()
    tiers = {}
    prev = []
    prev_ids = set()
    for name, cutoff in _DEVICE_TIER_ORDER:
        quota = MAX_STARS_PER_DEVICE.get(name, NAKED_EYE_STAR_QUOTA)
        eligible = _eligible_rows(cutoff)
        if not prev:
            selected = eligible[:quota]
        else:
            selected = list(prev)
            need = quota - len(selected)
            if need > 0:
                remaining = [r for r in eligible if id(r) not in prev_ids]
                if len(remaining) <= need:
                    selected.extend(remaining)
                else:
                    selected.extend(_sample_by_magnitude(remaining, need))
        tiers[name] = selected
        prev = selected
        prev_ids = {id(r) for r in selected}
    tiers["相机/目镜"] = list(tiers["大型望远镜"])
    tiers["相机"] = list(tiers["大型望远镜"])
    return tiers


def _display_tier_policy():
    return [[name, cutoff, MAX_STARS_PER_DEVICE[name]] for name, cutoff in _DEVICE_TIER_ORDER]


def _packaged_star_tiers():
    try:
        index = json.loads((DATA_DIR / "hyg_display.json").read_bytes())
        if index["tiers"] != _display_tier_policy():
            return None
        with (DATA_DIR / HYG_STARS_FILE).open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != index["source_sha256"]:
                return None
        rows = index["rows"]
        if (not isinstance(rows, list) or len(rows) != MAX_STARS_PER_DEVICE["大型望远镜"]
                or not all(isinstance(r, dict) and "ra" in r and "dec" in r and "m" in r for r in rows)):
            return None
        tiers = {name: rows[:MAX_STARS_PER_DEVICE[name]] for name, _ in _DEVICE_TIER_ORDER}
        tiers["相机/目镜"] = tiers["相机"] = tiers["大型望远镜"]
        return tiers
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _build_device_star_tiers() -> dict:
    global _STAR_TIERS
    if _STAR_TIERS is None:
        with _STAR_TIER_LOCK:
            if _STAR_TIERS is None:
                _STAR_TIERS = _packaged_star_tiers() or _derive_device_star_tiers()
    return _STAR_TIERS


def _stars_for_limit(mag_limit: float, max_count: int = 400,
                     device_name: Optional[str] = None) -> list:
    """按设备星等上限取星，返回 HYG row dict 列表（含 n/ra/dec/m/c/s/d/con/e/l）。

    望远镜/相机档使用缓存的逐级星表：更大设备 = 更小设备的严格超集。
    非设备调用（例如脚本按极限星等取星）走「亮星锚点 + 暗星分层抽样」。
    """
    if device_name and device_name in MAX_STARS_PER_DEVICE:
        max_count = MAX_STARS_PER_DEVICE[device_name]

    if device_name in _ADVANCED_STAR_DEVICES:
        rows = _build_device_star_tiers().get(device_name)
        if rows is not None:
            return list(rows[:max_count])

    cutoff = mag_limit if mag_limit < 99 else 99.0
    if 0 <= max_count <= NAKED_EYE_STAR_QUOTA:
        bright = _build_device_star_tiers()["肉眼"]
        if cutoff <= _DEVICE_TIER_ORDER[0][1] or len(bright) >= max_count:
            return [r for r in bright[:max_count] if r.get("m", 99) <= cutoff]
    _load_hyg_stars()
    eligible = _eligible_rows(cutoff)
    if len(eligible) > max_count:
        anchors = eligible[:min(NAKED_EYE_STAR_QUOTA, max_count)]
        tail = eligible[len(anchors):]
        remaining = max_count - len(anchors)
        if remaining > 0 and tail:
            if len(tail) <= remaining:
                eligible = anchors + tail
            else:
                eligible = anchors + _sample_by_magnitude(tail, remaining)
        else:
            eligible = anchors

    return eligible


def _star_tuple(row: dict) -> tuple:
    """HYG row → (name, ra, dec, mag, color)，兼容历史元组接口。"""
    return (row.get("n", "?"), row.get("ra", 0.0), row.get("dec", 0.0),
            row.get("m", 99), row.get("c", "#FFFFFF"))


def _sample_by_magnitude(rows: list, quota: int) -> list:
    """按星等分箱抽样，使返回的星覆盖整个星等范围而不是堆在最亮端。

    rows 已按星等升序。直接用位置等距切箱（而非按星等值切箱），
    保证每箱拿到的星数大致相等——HYG 亮于 5 等的星只占 5000/10万，
    按星等值分箱会让亮箱立刻溢出、暗箱全空。
    """
    if len(rows) <= quota:
        return rows
    n = len(rows)
    per = max(1, quota // 10)          # 10 个位置箱
    out = []
    for k in range(10):
        start = n * k // 10
        end = max(start + 1, n * (k + 1) // 10)
        seg = rows[start:end]
        if len(seg) <= per:
            out.extend(seg)
        else:
            step = len(seg) / per
            out.extend(seg[int(i * step)] for i in range(per))
    # 补齐到 quota（若某些箱不满）
    if len(out) < quota:
        picked = {id(r) for r in out}
        for r in rows:
            if len(out) >= quota:
                break
            if id(r) not in picked:
                out.append(r)
    return out[:quota]

DEVICE_CONFIGS = [
    {"name": "肉眼", "icon": "👁", "mag_limit": 5.5, "desc": "裸眼观测"},
    {"name": "双筒望远镜", "icon": "🔭", "mag_limit": 9.0, "desc": "7×50 标准双筒"},
    {"name": "小型望远镜", "icon": "🔬", "mag_limit": 12.0, "desc": "口径 80mm 折射"},
    {"name": "大型望远镜", "icon": "🛸", "mag_limit": 99.0, "desc": "口径 200mm 以上"},
    {"name": "相机/目镜", "icon": "📷", "mag_limit": 99.0, "desc": "相机传感器或望远镜目镜视场", "is_camera": True},
]

DATA_DIR = Path(__file__).parent.parent.parent / "data"
ROOT_DIR = Path(__file__).parent.parent.parent
DSO_CATALOG = []
_DSO_LOCK = threading.Lock()

def _load_dso():
    global DSO_CATALOG
    if DSO_CATALOG:
        return
    with _DSO_LOCK:
        if DSO_CATALOG:
            return
        path = DATA_DIR / "dso_catalog.json"
        if path.exists():
            try:
                rows = json.loads(path.read_text(encoding="utf-8"))
                DSO_CATALOG = rows
            except Exception:
                pass
            return

def dso_magnitude(obj):
    return obj.get("mag", 99)

def dso_category(obj_type):
    if any(key in obj_type for key in ("星云", "超新星", "电离氢")):
        return "nebula"
    if "星团" in obj_type and "星系团" not in obj_type:
        return "cluster"
    if "星系" in obj_type:
        return "galaxy"
    return "other"


def dso_observing_hint(obj, user_bortle=None):
    # 旧目录的 bortle 是反向生成的经验值，不能作为目标可见阈值。
    if user_bortle is None:
        user_bortle = {"暗空区": 2, "乡村": 4, "郊区": 6, "城市": 8}.get(config.light_pollution, 8)
    mag = obj.get("mag")
    if not isinstance(mag, (int, float)) or not math.isfinite(mag) or mag >= 99:
        return "亮度资料不足，未评估可见性", 0.7
    if user_bortle >= 7:
        return "光污染较强，建议暗空观测（估计）", 0.55
    if user_bortle >= 4:
        return "有光污染，观测依赖器材（估计）", 0.8
    return "暗空条件较有利，非可见保证（估计）", 1.0

def dso_aladin_url(obj_id):
    from app.api.info_links import dso_aladin_url as _aladin
    return _aladin(obj_id)

def get_dso_detail(obj):
    return {
        "id": obj.get("id", ""),
        "name": obj.get("name", ""),
        "type": obj.get("type", ""),
        "constellation": obj.get("const", ""),
        "magnitude": obj.get("mag", 99),
        "size_arcmin": obj.get("size", 0),
        "distance_ly": obj.get("dist_ly", 0),
        "bortle": obj.get("bortle", 9),
        "description": obj.get("desc", ""),
        "aladin_url": dso_aladin_url(obj.get("id", "")),
    }

def filter_dso_for_night(dt=None, mag_limit=12.0, min_alt=30, user_bortle=8):
    _load_dso()
    if dt is None:
        dt = site_now()
    results = []
    lat, lon = config.latitude, config.longitude
    lst = _approx_lst(lat, lon, dt)
    candidates = [obj for obj in DSO_CATALOG if obj.get("mag", 99) <= mag_limit]
    for obj, _, alt_deg, _ in _dso_positions(candidates, dt, lat, lon, lst):
        mag = obj.get("mag", 99)
        if alt_deg < min_alt:
            continue
        hint, _opacity = dso_observing_hint(obj, user_bortle)
        results.append({
            "id": obj.get("id", ""),
            "name": obj.get("name", "未知天体"),
            "cn": obj.get("cn", ""),
            "type": obj.get("type", ""),
            "mag": mag,
            "altitude": round(alt_deg, 1),
            "observing_hint": hint,
            "size": obj.get("size", 0),
            "dist_ly": obj.get("dist_ly", 0),
        })
    return sorted(results, key=lambda x: (x["mag"], -x["altitude"]))

PLANET_DATA = [
    ("水星", "#B5B5B5"), ("金星", "#FFD700"), ("火星", "#FF6B6B"),
    ("木星", "#D4A574"), ("土星", "#E8D5A3"), ("天王星", "#7EC8E3"),
    ("海王星", "#4A90D9"),
]

# 中文显示名 → de421 星历键。get_planet_positions 曾直接用中文名查
# self._planets（键为英文），每颗行星都 KeyError 被 except 吞掉，
# 结果只要星历加载成功，行星列表永远为空。
PLANET_BODY_KEYS = {
    "水星": "mercury", "金星": "venus", "火星": "mars",
    "木星": "jupiter", "土星": "saturn", "天王星": "uranus",
    "海王星": "neptune",
}

MOON_PHASES = [
    (0.0,    0.0625, "🌑", "新月"),
    (0.0625, 0.1875, "🌒", "蛾眉月"),
    (0.1875, 0.3125, "🌓", "上弦月"),
    (0.3125, 0.4375, "🌔", "盈凸月"),
    (0.4375, 0.5625, "🌕", "满月"),
    (0.5625, 0.6875, "🌖", "亏凸月"),
    (0.6875, 0.8125, "🌗", "下弦月"),
    (0.8125, 0.9375, "🌘", "残月"),
    (0.9375, 1.0001, "🌑", "新月"),
]


def moon_illumination(phase: float) -> float:
    """相位角 → 被照亮比例（0=新月，1=满月）。"""
    try:
        p = float(phase) % 1.0
    except (TypeError, ValueError):
        return 0.0
    return (1.0 - math.cos(2.0 * math.pi * p)) / 2.0

EVENTS_2026 = [
    ("2026-01-03", "象限仪座流星雨极大", "流星雨"),
    ("2026-03-20", "春分", "节气"),
    ("2026-04-22", "天琴座流星雨极大", "流星雨"),
    ("2026-05-06", "宝瓶座η流星雨极大", "流星雨"),
    ("2026-06-21", "夏至", "节气"),
    ("2026-07-28", "宝瓶座δ流星雨极大", "流星雨"),
    ("2026-08-12", "英仙座流星雨极大", "流星雨"),
    ("2026-10-04", "土星冲日", "行星动态"),
    ("2026-09-23", "秋分", "节气"),
    ("2026-10-08", "天龙座流星雨极大", "流星雨"),
    ("2026-10-21", "猎户座流星雨极大", "流星雨"),
    ("2026-11-17", "狮子座流星雨极大", "流星雨"),
    ("2026-12-14", "双子座流星雨极大", "流星雨"),
    ("2026-12-22", "冬至", "节气"),
]

# ── 节气动态化（E11 后续）────────────────────────────────────────────
# EVENTS_2026 里的节气/流星雨后文中已由动态引擎接管（compute_meteor_showers
# 按年漂移计算），但**节气**仍在硬编码表中。这里按年生成：节气时刻由太阳
# 视黄经决定，每年日期会在 0~3 天间浮动。2026 基准日 + 每 4 年闰年修正
# 已足够精确到"日"级别；更严格的算法需要日月轨道根数，收益不成比例。
_SOLAR_TERMS_2026 = [
    (1, 5, "小寒"), (1, 20, "大寒"), (2, 3, "立春"), (2, 18, "雨水"),
    (3, 5, "惊蛰"), (3, 20, "春分"), (4, 4, "清明"), (4, 20, "谷雨"),
    (5, 5, "立夏"), (5, 21, "小满"), (6, 5, "芒种"), (6, 21, "夏至"),
    (7, 7, "小暑"), (7, 23, "大暑"), (8, 7, "立秋"), (8, 23, "处暑"),
    (9, 7, "白露"), (9, 23, "秋分"), (10, 8, "寒露"), (10, 23, "霜降"),
    (11, 7, "立冬"), (11, 22, "小雪"), (12, 7, "大雪"), (12, 21, "冬至"),
]


# 24 节气对应的太阳视黄经（度）。春分 0°、夏至 90°、秋分 180°、冬至 270°。
_SOLAR_TERM_LONGITUDES = [
    (285, "小寒"), (300, "大寒"), (315, "立春"), (330, "雨水"),
    (345, "惊蛰"), (0, "春分"), (15, "清明"), (30, "谷雨"),
    (45, "立夏"), (60, "小满"), (75, "芒种"), (90, "夏至"),
    (105, "小暑"), (120, "大暑"), (135, "立秋"), (150, "处暑"),
    (165, "白露"), (180, "秋分"), (195, "寒露"), (210, "霜降"),
    (225, "立冬"), (240, "小雪"), (255, "大雪"), (270, "冬至"),
]
_SOLAR_TERM_CACHE: dict = {}


def _solar_apparent_longitude(jd: float) -> float:
    """Meeus 低精度太阳视黄经（度，0-360），误差约 0.01°（≈15 分钟）。"""
    t = (jd - 2451545.0) / 36525.0
    l0 = 280.46646 + 36000.76983 * t + 0.0003032 * t * t
    m = 357.52911 + 35999.05029 * t - 0.0001537 * t * t
    m_r = math.radians(m % 360.0)
    c = ((1.914602 - 0.004817 * t - 0.000014 * t * t) * math.sin(m_r)
         + (0.019993 - 0.000101 * t) * math.sin(2 * m_r)
         + 0.000289 * math.sin(3 * m_r))
    omega = math.radians(125.04 - 1934.136 * t)
    lon = l0 + c - 0.00569 - 0.00478 * math.sin(omega)
    return lon % 360.0


def _jd_to_utc_datetime(jd: float) -> datetime:
    return datetime(2000, 1, 1, 12, tzinfo=timezone.utc) + timedelta(days=jd - 2451545.0)


def _solar_terms_for_year(year: int, tz):
    """用太阳视黄经穿越实算指定年份的 24 节气（按本地日期输出）。"""
    # 从 1 月 1 日前一天开始按天下采样，检测每个目标黄经的穿越点。
    start = datetime(year, 1, 1, tzinfo=timezone.utc)
    jd0 = _julian_day_utc(start) - 1.0
    lon_prev = _solar_apparent_longitude(jd0)
    hits = {}
    for i in range(1, 368):
        jd = jd0 + i
        lon_cur = _solar_apparent_longitude(jd)
        delta = (lon_cur - lon_prev) % 360.0
        # 正常每天前进约 1°；超过 10° 说明采样跨了异常边界，跳过。
        if 0 < delta < 10:
            for target, name in _SOLAR_TERM_LONGITUDES:
                if name in hits:
                    continue
                dist = (target - lon_prev) % 360.0
                if dist <= delta:
                    frac = dist / delta if delta else 0.0
                    dt_utc = _jd_to_utc_datetime(jd - 1 + frac)
                    dt_local = dt_utc.astimezone(tz)
                    if dt_local.year == year:
                        hits[name] = dt_local.strftime("%Y-%m-%d")
        lon_prev = lon_cur
        if len(hits) == len(_SOLAR_TERM_LONGITUDES):
            break
    return [(hits[name], name, "节气")
            for _, name in _SOLAR_TERM_LONGITUDES if name in hits]


def get_solar_terms(year=None):
    """返回指定年份的 24 节气 [(date_str, name, '节气')]，按时间升序。

    由太阳视黄经穿越实算（缓存按年）。旧实现把 2026 基准日按
    ``round((year-2026)*0.2422)`` 统一平移，24 个节气共用同一位移，
    2026 立春甚至会早一天；节气日期必须逐年独立计算。
    """
    tz = site_tz()
    if year is None:
        year = datetime.now(tz).year
    key = (year, tz)
    if key not in _SOLAR_TERM_CACHE:
        try:
            terms = _solar_terms_for_year(year, tz)
        except Exception:
            terms = []
        if not terms:
            # 极端情况下回退到基准表；只对 2026 有效，其他年份宁可为空，
            # 也不能把 2026 的月日当成 2028 的节气。
            if year == 2026:
                terms = [(datetime(year, m, d).strftime("%Y-%m-%d"), name, "节气")
                         for m, d, name in _SOLAR_TERMS_2026]
        terms.sort(key=lambda x: x[0])
        _SOLAR_TERM_CACHE[key] = terms
    return list(_SOLAR_TERM_CACHE[key])

# ══════════════════════════════════════════════════════════════════════════
# 星座连线：IAU 88 星座（原实现只硬编码 6 个星座）
# 数据来自 data/constellations.json（由 tools/build_constellations.py 生成，
# 端点取 Stellarium skycultures + HYG 星表，坐标单位：度）。
# 惰性加载 + 线程安全；文件缺失时降级为空表（星图不画星座线但不崩）。
# ══════════════════════════════════════════════════════════════════════════
CONSTELLATION_FILE = "constellations.json"
_CONSTELLATION_LINES: dict = {}
_CONST_LOADED = False
_CONST_LOCK = threading.Lock()


def _load_constellation_lines() -> None:
    """惰性加载 88 星座连线数据，并转成与历史格式一致的 4 元组列表。"""
    global _CONST_LOADED
    if _CONST_LOADED:
        return
    with _CONST_LOCK:
        if _CONST_LOADED:
            return
        path = DATA_DIR / CONSTELLATION_FILE
        if not path.exists():
            logger.warning("星座连线数据缺失: %s", path)
            _CONST_LOADED = True
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("星座连线数据加载失败: %s", e)
            _CONST_LOADED = True
            return
        for cn, segs in raw.items():
            tuples = []
            for s in segs:
                if isinstance(s, (list, tuple)) and len(s) == 4:
                    tuples.append((float(s[0]), float(s[1]),
                                   float(s[2]), float(s[3])))
            if tuples:
                _CONSTELLATION_LINES[cn] = tuples
        _CONST_LOADED = True


def get_constellation_lines() -> dict:
    """返回 {星座中文名: [(ra1, dec1, ra2, dec2), ...]}（引入时自动加载）。"""
    _load_constellation_lines()
    return _CONSTELLATION_LINES

EVENT_TYPE_COLORS = {
    "流星雨": "#E8915D",
    "节气": "#5B9F8F",
    "行星动态": "#8B7EC8",
    "天文现象": "#D4868F",
    "日食": "#E8C15D",
    "月食": "#C96A5A",
    "月相": "#7FA8D9",
}

HEMISPHERE_EVENTS = {
    "象限仪座流星雨": "北半球",
    "英仙座流星雨": "北半球",
    "天龙座流星雨": "北半球",
    "狮子座流星雨": "北半球",
    "双子座流星雨": "北半球",
    "宝瓶座η流星雨": "南半球",
    "宝瓶座δ流星雨": "南半球",
    "天琴座流星雨": "南北皆可",
    "猎户座流星雨": "南北皆可",
}


def get_hemisphere_label(event_title):
    for keyword, hemi in HEMISPHERE_EVENTS.items():
        if keyword in event_title:
            return hemi
    return "全球"


def get_visible_hemisphere(latitude):
    return "南半球" if latitude < 0 else "北半球"


def _enrich_static_event(title, etype, date_str):
    """为静态天象表事件补充观测说明（detail 字段），让卡片/日历有可读的时间明细。"""
    t = title
    if "流星雨" in t:
        return (f"极大期 {date_str} · 辐射点后半夜升起，"
                f"建议凌晨 1–4 时观测，远离光污染效果更好")
    if "冲日" in t:
        return "行星与太阳相冲：整夜可见，亮度与视直径达年度最大，为最佳观测窗口"
    if "合" in t or "伴" in t:
        return "两天体角距接近，肉眼或双筒望远镜可见同框"
    if "留" in t:
        return "行星视运动方向发生逆转，适合连续数日追踪"
    if etype == "节气":
        if "分" in t:
            return f"{t}：太阳直射赤道，全球昼夜平分"
        if "至" in t:
            return f"{t}：太阳直射回归线，北半球昼最长（夏至）或最短（冬至）"
        return f"{t}：二十四节气之一，标志季节转换"
    if etype == "天文现象":
        return "值得关注的天文现象，建议结合望远镜实时观测确认"
    return "年度常规天象"


# ══════════════════════════════════════════════════════════════════════════
# 统一时间管线（E6）
# 原则：**内部一律用 aware UTC**，**输出层才转本地**。
#
# 历史上三处口径不一致导致跨时区错位：
#   1) `dt.timetuple().tm_yday` 取本地年积日，而 _approx_lst 用 UTC 儒略日
#      → 中国西部 / UTC 边界附近可差一天
#   2) 月相事件用 UTC 日期输出日历（中国用户看到事件"差一天"）
#   3) 日食用本地时区、月相用 UTC，同一日历里两种口径混用
# ══════════════════════════════════════════════════════════════════════════

def to_utc(dt: Optional[datetime] = None) -> datetime:
    """任意 datetime → aware UTC（naive 按**观测点时区**的墙钟解释）。

    观测点时区由 config.utc_offset_minutes 指定；未指定时跟随系统时区。
    这保证外站坐标（例如北京用户查询纽约）不会把天气预报的当地墙钟
    再按电脑时区解释，导致昼夜判断偏移。
    """
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc)
    return dt.replace(tzinfo=site_tz()).astimezone(timezone.utc)


def to_local(dt_utc: datetime) -> datetime:
    """aware UTC datetime → 观测点本地 aware datetime（用于展示层）。"""
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    return to_site(dt_utc)


def approximate_sun_altitude(lat, lon, dt):
    """按指定经纬度和有效时刻计算太阳高度，用于逐小时天气的昼夜判断。"""
    longitude = _solar_apparent_longitude(SkyCalculator._julian_day(dt))
    ra, dec = SkyCalculator._ecliptic_to_radec(longitude)
    return radec_to_altaz(ra, dec, lat, lon, dt).alt_deg


def tonight_reference(dt: Optional[datetime] = None) -> datetime:
    """“今晚”参考时刻：白天取观测点 22:00，深夜取当前时刻。"""
    dt = to_site(dt) if dt is not None else site_now()
    if 5 <= dt.hour < 22:
        return dt.replace(hour=22, minute=0, second=0, microsecond=0)
    return dt


def local_ymd(dt: datetime) -> tuple:
    """返回给用户看的**本地** (年, 月, 日, 年积日)，供日历 / 事件归属使用。"""
    loc = to_local(to_utc(dt))
    return (loc.year, loc.month, loc.day, loc.timetuple().tm_yday)


def fmt_local(dt: datetime, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """把任意 datetime 按本地时区格式化成字符串。"""
    return to_local(to_utc(dt)).strftime(fmt)


# ══════════════════════════════════════════════════════════════════════════
# 天体可见性引擎（E7）
# 单一入口 radec_to_altaz() + BodyVisibility 输出结构。
# 代替原先 5 处手写副本（filter_dso_for_night / get_dso_visibility /
# 太阳兜底 / 月亮兜底 / get_bright_stars_altaz 兜底）。口径统一后，
# 同一颗天体在 2D 渲染器、GL 渲染器、侧栏列表里的位置与可见性必然一致。
# ══════════════════════════════════════════════════════════════════════════

class BodyVisibility:
    """一个天体在某时刻的完整可见性描述（不可变快照）。"""

    __slots__ = ("alt_deg", "az_deg", "ra_hours", "dec_deg",
                 "is_above", "airmass", "transit_in_hours", "hour_angle_deg")

    def __init__(self, alt_deg: float, az_deg: float, ra_hours: float, dec_deg: float,
                 hour_angle_deg: float = 0.0, lst_hours: float = 0.0):
        self.alt_deg = alt_deg
        self.az_deg = az_deg
        self.ra_hours = ra_hours
        self.dec_deg = dec_deg
        self.hour_angle_deg = hour_angle_deg
        self.is_above = alt_deg > 0.0
        # 大气质量：天顶 1.0 → 地平趋于 38；地平以下给 None（无意义）
        if alt_deg > 0:
            # Kasten & Young (1989): X = 1 / (sin h + a (h + b)^-c)
            self.airmass = round(
                1.0 / (math.sin(math.radians(alt_deg))
                       + 0.50572 * (alt_deg + 6.07995) ** -1.6364), 3)
        else:
            self.airmass = None
        # 距中天还有几小时（负=已过中天）；不要对结果取模，否则已过中天
        # 的目标会被显示成“还有 23.9 小时”。
        self.transit_in_hours = round((-hour_angle_deg) / 15.0, 3)

    def as_dict(self) -> dict:
        out = {
            "altitude": round(self.alt_deg, 2),
            "azimuth": round(self.az_deg, 2),
            "ra": round(self.ra_hours, 4),
            "dec": round(self.dec_deg, 3),
            "is_above": self.is_above,
            "airmass": self.airmass,
            "transit_in_hours": self.transit_in_hours,
        }
        return out

    def __repr__(self):
        return (f"BodyVisibility(alt={self.alt_deg:.2f}°, az={self.az_deg:.2f}°, "
                f"airmass={self.airmass}, transit_in={self.transit_in_hours}h)")


def radec_to_altaz(ra_hours: float, dec_deg: float,
                   lat_deg: float, lon_deg: float,
                   dt: Optional[datetime] = None,
                   lst_hours: Optional[float] = None) -> BodyVisibility:
    """赤道坐标 (ra, dec) → 地平坐标 + 可见性。

    * ``ra_hours``：赤经，**小时**（与 HYG 星表口径一致）
    * ``dec_deg``：赤纬，度
    * ``lat_deg``/``lon_deg``：观测点纬度 / 经度，度（东经为正）
    * ``dt``：任意 datetime（naive 本地或 aware 均可，内部统一 UTC）
    * ``lst_hours``：外部预计算的本地恒星时（小时）。传了就复用，
      不传则内部调用近似 LST —— 吞吐场景应外部算一次传进来。

    方位角口径：**自正北起算，向东为正**（与太阳 / 行星 / 月亮一致）。
    """
    if lst_hours is None:
        lst_hours = _approx_lst(lat_deg, lon_deg, dt)

    ha = (lst_hours - ra_hours) % 24.0
    if ha > 12:
        ha -= 24.0
    ha_deg = ha * 15.0

    lat_r = math.radians(lat_deg)
    dec_r = math.radians(dec_deg)
    ha_r = math.radians(ha_deg)
    sin_lat, cos_lat = math.sin(lat_r), math.cos(lat_r)

    sin_alt = sin_lat * math.sin(dec_r) + cos_lat * math.cos(dec_r) * math.cos(ha_r)
    alt = math.asin(max(-1.0, min(1.0, sin_alt)))
    alt_deg = math.degrees(alt)
    az = math.degrees(math.atan2(
        -math.sin(ha_r),
        math.tan(dec_r) * cos_lat - sin_lat * math.cos(ha_r)))
    return BodyVisibility(alt_deg, az % 360.0, ra_hours, dec_deg, ha_deg, lst_hours)


def _approx_lst(lat_deg: float, lon_deg: float,
                dt: Optional[datetime] = None) -> float:
    """本地恒星时（小时）。格林尼治平恒星时公式，精度约 0.1°（约 24 秒）。

    dt 任意（naive 本地或 aware），内部统一转 UTC 算儒略日。
    """
    jd = _julian_day_utc(to_utc(dt))
    gst = 280.46061837 + 360.98564736629 * (jd - 2451545.0)
    lst = (gst % 360.0) + lon_deg
    return (lst / 15.0) % 24.0


def _julian_day_utc(dt_utc: datetime) -> float:
    """aware UTC datetime → 儒略日。"""
    y, m, d = dt_utc.year, dt_utc.month, dt_utc.day
    if m <= 2:
        y -= 1
        m += 12
    a = y // 100
    b = 2 - a + a // 4
    jd = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5
    h = (dt_utc.hour + dt_utc.minute / 60 + dt_utc.second / 3600
         + dt_utc.microsecond / 3.6e9)
    return jd + h / 24.0


def _precession_angles(dt):
    jd = _julian_day_utc(to_utc(dt))
    T = (jd - 2451545.0) / 36525.0
    zeta = math.radians((2306.2181 * T + 0.30188 * T * T + 0.017998 * T ** 3) / 3600.0)
    z = math.radians((2306.2181 * T + 1.09468 * T * T + 0.018203 * T ** 3) / 3600.0)
    theta = math.radians((2004.3109 * T - 0.42665 * T * T - 0.041833 * T ** 3) / 3600.0)
    return zeta, z, theta


def precess_j2000(ra_deg: float, dec_deg: float, dt: datetime) -> tuple:
    """J2000 赤道坐标 → 观测日期赤道坐标（Meeus 岁差，度）。"""
    zeta, z, theta = _precession_angles(dt)
    ra = math.radians(ra_deg)
    dec = math.radians(dec_deg)
    a = math.cos(dec) * math.sin(ra + zeta)
    b = math.cos(theta) * math.cos(dec) * math.cos(ra + zeta) - math.sin(theta) * math.sin(dec)
    c = math.sin(theta) * math.cos(dec) * math.cos(ra + zeta) + math.cos(theta) * math.sin(dec)
    ra_new = math.degrees(math.atan2(a, b) + z) % 360.0
    dec_new = math.degrees(math.asin(max(-1.0, min(1.0, c))))
    return ra_new, dec_new


def _dso_positions(catalog, dt, latitude, longitude, lst):
    if _np is None:
        for obj in catalog:
            ra, dec = precess_j2000(obj.get("ra", 0), obj.get("dec", 0), dt)
            pos = radec_to_altaz(ra / 15., dec, latitude, longitude, dt, lst_hours=lst)
            yield obj, ra, pos.alt_deg, pos.az_deg
        return

    ra = _np.radians([obj.get("ra", 0.) for obj in catalog])
    dec = _np.radians([obj.get("dec", 0.) for obj in catalog])
    zeta, z, theta = _precession_angles(dt)
    cos_dec, sin_dec = _np.cos(dec), _np.sin(dec)
    a = cos_dec * _np.sin(ra + zeta)
    meridian = cos_dec * _np.cos(ra + zeta)
    b = math.cos(theta) * meridian - math.sin(theta) * sin_dec
    c = math.sin(theta) * meridian + math.cos(theta) * sin_dec
    ra_date = _np.arctan2(a, b) + z
    cos_dec_date = _np.hypot(a, b)
    hour_angle = math.radians(lst * 15) - ra_date
    lat = math.radians(latitude)
    horizontal = cos_dec_date * _np.cos(hour_angle)
    up = math.sin(lat) * c + math.cos(lat) * horizontal
    east = -cos_dec_date * _np.sin(hour_angle)
    north = math.cos(lat) * c - math.sin(lat) * horizontal
    alt = _np.degrees(_np.arcsin(_np.clip(up, -1., 1.)))
    az = _np.degrees(_np.arctan2(east, north)) % 360.
    yield from zip(catalog, (_np.degrees(ra_date) % 360.).tolist(), alt.tolist(), az.tolist())


class SkyCalculator:
    def __init__(self):
        self._ts = None
        self._eph = None
        self._planets = {}
        self._earth = None
        self._observer = None
        self._loaded = False
        self._tried_load = False
        self._load_lock = threading.Lock()
        self._moon_new_times = {}
        self._moon_event_cache = {}
        self._moon_tz = site_tz()
        self._moon_cache_lock = threading.Lock()
        self._dynamic_event_cache = None
        self._dynamic_lock = threading.Lock()
        self._eclipse_cache = {}
        self._eclipse_lock = threading.Lock()
        self._pass_cache = {}
        self._pass_lock = threading.Lock()

    def _ensure_loaded(self):
        if self._loaded:
            return True
        with self._load_lock:
            if self._loaded:
                return True
            if self._tried_load:
                return False
            self._tried_load = True
            if not _SF_AVAILABLE:
                return False
            try:
                self._ts = _sf_load.timescale()
                bsp_path = self._locate_eph_path()
                try:
                    self._eph = _sf_load(bsp_path)
                except Exception as e:
                    logger.warning("星历加载失败: %s", e)
                    return False
                self._earth = self._eph["earth"]
                self._planets = {
                    "mercury": self._eph["mercury"],
                    "venus": self._eph["venus"],
                    "mars": self._eph["mars"],
                    "jupiter": self._eph["jupiter barycenter"],
                    "saturn": self._eph["saturn barycenter"],
                    "uranus": self._eph["uranus barycenter"],
                    "neptune": self._eph["neptune barycenter"],
                    "moon": self._eph["moon"],
                    "sun": self._eph["sun"],
                }
                self._loaded = True
                return True
            except Exception as e:
                logger.warning("SkyCalculator 初始化失败: %s", e)
                return False

    @staticmethod
    def _locate_eph_path():
        """Open the read-only bundled ephemeris directly, including on first launch."""
        for path in (ROOT_DIR / "de421.bsp", DATA_DIR / "de421.bsp",
                     Path.home() / ".startrail" / "skyfield" / "de421.bsp"):
            if path.is_file():
                return str(path)
        raise FileNotFoundError("缺少 de421.bsp")

    def _to_utc(self, dt):
        """naive 本地或 aware datetime → aware UTC。

        保留为实例方法以兼容既有调用；实现委托给模块级 ``to_utc``。
        naive 输入按系统本地时区解释，**不要**再手动叠加 UTC 偏移。
        """
        return to_utc(dt)

    def _utc_tuple(self, dt):
        """Convert datetime to a UTC (y,m,d,h,m,s) tuple for skyfield."""
        utc = self._to_utc(dt)
        return utc.year, utc.month, utc.day, utc.hour, utc.minute, utc.second + utc.microsecond / 1e6

    def get_planet_positions(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        results = []
        if self._ensure_loaded():
            utc_args = self._utc_tuple(dt)
            t = self._ts.utc(*utc_args)
            obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
            try:
                observer = obs.at(t)
            except ValueError:
                return results  # outside the bundled ephemeris' date range
            for name, color in PLANET_DATA:
                key = PLANET_BODY_KEYS.get(name)
                if not key:
                    continue
                try:
                    astro = observer.observe(self._planets[key])
                    app = astro.apparent()
                    alt, az, _ = app.altaz()
                    ra, dec, _ = app.radec()
                    dist = app.distance().au
                    if alt.degrees > 0:
                        from skyfield.magnitudelib import planetary_magnitude
                        try:
                            magnitude = float(planetary_magnitude(astro))
                        except ValueError:
                            magnitude = math.nan
                        approximate = not math.isfinite(magnitude)
                        diameters = {"水星": 4879.4, "金星": 12103.6, "火星": 6792.4,
                                     "木星": 142984, "土星": 120536, "天王星": 51118, "海王星": 49528}
                        results.append({
                            "name": name, "color": color, "altitude": alt.degrees,
                            "azimuth": az.degrees, "ra": ra.hours, "dec": dec.degrees,
                            "distance_au": dist, "magnitude": self._calc_mag(name) if approximate else magnitude,
                            "magnitude_approx": approximate,
                            "diameter_arcsec": 2 * math.degrees(math.atan2(diameters[name] / 2, app.distance().km)) * 3600,
                        })
                except Exception:
                    continue
        else:
            for name, color in PLANET_DATA:
                # CRC32 而非内置 hash：后者受 PYTHONHASHSEED 随机化影响，
                # 同一颗"模拟"行星每次启动都会落在不同方位。
                h = zlib.crc32(f"{name}-{dt.year}-{dt.month}-{dt.day}".encode("utf-8"))
                alt = (h % 60) + 10 if h % 3 != 0 else -10
                if alt > 0:
                    results.append({
                        "name": name, "color": color, "altitude": alt,
                        "azimuth": (h % 360), "ra": (h % 24),
                        "dec": (h % 90) - 45,                         "distance_au": 1.0,
                        "magnitude": self._calc_mag(name),
                        "magnitude_approx": True,
                        "synthetic": True
                    })
        results.sort(key=lambda x: x.get("magnitude", 99))
        return results

    def _calc_mag(self, name):
        mags = {"水星": 0.5, "金星": -4.5, "火星": -1.5, "木星": -2.5,
                "土星": 0.5, "天王星": 5.5, "海王星": 8.0}
        return mags.get(name, 5.0)

    def get_moon_phase(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        dt_utc = self._to_utc(dt)
        phase = None
        approximate = True
        if self._ensure_loaded():
            try:
                from skyfield import almanac
                t = self._ts.from_datetime(dt_utc)
                phase = (float(almanac.moon_phase(self._eph, t).degrees) / 360.0) % 1.0
                approximate = False
            except ValueError:
                phase = None
        # 若有后台预热得到的精确朔时刻，用相邻朔之间的实际间隔插值，
        # 比对平均朔望周期外推准确得多（误差从数小时降到分钟级）。
        if phase is None:
            with self._moon_cache_lock:
                new_snapshot = list(self._moon_new_times.values())
            new_times = sorted(t for times in new_snapshot for t in times)
            if len(new_times) >= 2:
                prev_new = None
                next_new = None
                for t in new_times:
                    if t <= dt_utc:
                        prev_new = t
                    elif next_new is None:
                        next_new = t
                        break
                if prev_new is not None and next_new is not None:
                    span = (next_new - prev_new).total_seconds()
                    if 20 * 86400 < span < 35 * 86400:
                        phase = (dt_utc - prev_new).total_seconds() / span
                        approximate = False
        if phase is None:
            diff = (dt_utc - self._KNOWN_NEW).total_seconds() / 86400.0
            lunation = diff / self._SYNODIC
            phase = lunation % 1.0
        for lo, hi, icon, name in MOON_PHASES:
            if lo <= phase < hi:
                illumination = moon_illumination(phase)
                return {"phase": phase, "name": name, "icon": icon,
                        "illumination": f"{illumination:.0%}",
                        "approximate": approximate}
        return {"phase": 0, "name": "新月", "icon": "🌑",
                "illumination": "0%", "approximate": approximate}

    def _altaz_for(self, body_key, dt):
        if self._ensure_loaded() and body_key in self._planets:
            try:
                t = self._ts.utc(*self._utc_tuple(dt))
                obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
                astro = obs.at(t).observe(self._planets[body_key])
                app = astro.apparent()
                alt, az, _ = app.altaz()
                ra, dec, _ = app.radec()
                return {"altitude": alt.degrees, "azimuth": az.degrees, "ra": ra.hours, "dec": dec.degrees}
            except Exception:
                pass
        return None

    @staticmethod
    def _ecliptic_to_radec(lon_deg: float, eps_deg: float = 23.44) -> tuple:
        """黄道坐标 (经度, 倾角) → 赤道坐标，返回 (ra_hours, dec_deg)。

        纯坐标旋转，**不得**对结果加 180°：黄经 0°=春分点即赤经 0°，
        加 180 会把天体搬到天球对面（时角偏移 12h，昼夜颠倒）。
        """
        lon_r = math.radians(lon_deg)
        eps_r = math.radians(eps_deg)
        ra_deg = math.degrees(math.atan2(
            math.sin(lon_r) * math.cos(eps_r), math.cos(lon_r))) % 360.0
        dec_deg = math.degrees(math.asin(
            math.sin(lon_r) * math.sin(eps_r)))
        return (ra_deg / 15.0, dec_deg)

    def get_sun_position(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        pos = self._altaz_for("sun", dt)
        if pos:
            return pos
        return self._approx_ecliptic_position(dt, 0.0)

    def _approx_ecliptic_position(self, dt, longitude_offset, site=None):
        lon = _solar_apparent_longitude(self._julian_day(dt)) + longitude_offset
        ra, dec = self._ecliptic_to_radec(lon)
        lat, lon = site if site is not None else (config.latitude, config.longitude)
        vis = radec_to_altaz(ra, dec, lat, lon, dt)
        return {"altitude": vis.alt_deg, "azimuth": vis.az_deg, "ra": ra, "dec": dec,
                "approximate": True}

    def get_moon_position(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        pos = self._altaz_for("moon", dt)
        if pos:
            pos["phase"] = self.get_moon_phase(dt)
            return pos
        phase_data = self.get_moon_phase(dt)
        pos = self._approx_ecliptic_position(dt, phase_data["phase"] * 360.0)
        pos["phase"] = phase_data
        return pos

    def get_upcoming_events(self, days=30):
        # 事件 date 字段是本地日期字符串（get_moon_phase_events / eclipses 均已本地化）。
        # 用纯日期字符串比较，避免 aware/naive datetime 混比抛 TypeError。
        today = to_local(to_utc()).strftime("%Y-%m-%d")
        end = (to_local(to_utc()) + timedelta(days=days)).strftime("%Y-%m-%d")
        events = []
        for e in self.get_all_events():
            d = e.get("date", "")
            if today <= d <= end:
                events.append(e)
        return sorted(events, key=lambda x: x["date"])

    _SYNODIC = 29.530588853  # 朔望月（天）
    _KNOWN_NEW = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)  # 已知新月参考点（UTC 时刻）

    def _moon_caches_for(self, tz):
        # 保留当前时区的年份索引。正在运行的旧请求只写其捕获的字典。
        with self._moon_cache_lock:
            if self._moon_tz != tz:
                self._moon_tz = tz
                self._moon_event_cache = {}
                self._moon_new_times = {}
            return self._moon_event_cache, self._moon_new_times

    def precompute_moon_phases(self, year):
        """后台线程预热：用 Skyfield 实算朔望时刻并写入缓存。

        固定朔望周期算术会随年份累积数小时误差，跨日时日历上的"朔/望"
        会显示成前一天/后一天。实算约 120ms/年，不能放在主线程。
        """
        if not self._ensure_loaded():
            return []
        tz = site_tz()
        cache, instants = self._moon_caches_for(tz)
        with self._moon_cache_lock:
            if year in instants and year in cache:
                return cache[year]
        try:
            from skyfield import almanac
            t0 = self._ts.from_datetime(datetime(year, 1, 1, tzinfo=tz))
            t1 = self._ts.from_datetime(datetime(year + 1, 1, 1, tzinfo=tz))
            times, phases = almanac.find_discrete(
                t0, t1, almanac.moon_phases(self._eph))
            precise = []
            new_times = []
            for ti, phase in zip(times, phases):
                phase = int(phase)
                if phase not in (0, 2):
                    continue
                ev_local = ti.utc_datetime().astimezone(tz)
                if phase == 0:
                    new_times.append(ti.utc_datetime())
                    precise.append({
                        "date": ev_local.strftime("%Y-%m-%d"),
                        "title": "🌑 新月", "type": "月相",
                        "detail": f"朔 {ev_local.strftime('%H:%M')} 前后 · 无月光干扰，"
                                  f"深空天体与银河观测最佳窗口",
                    })
                else:
                    precise.append({
                        "date": ev_local.strftime("%Y-%m-%d"),
                        "title": "🌕 满月", "type": "月相",
                        "detail": f"望 {ev_local.strftime('%H:%M')} 前后 · 整夜可见，"
                                  f"适合观月摄月；月光强不宜深空观测",
                    })
        except Exception:
            return []
        with self._moon_cache_lock:
            if precise:
                cache[year] = precise
            if new_times:
                instants[year] = new_times
        return precise

    def get_moon_phase_events(self, year):
        """指定年份的满月/新月事件（轻量算术，主线程可算，按年缓存）。"""
        tz = site_tz()
        cache, _ = self._moon_caches_for(tz)
        with self._moon_cache_lock:
            if year in cache:
                return cache[year]
        events = []
        try:
            start = self._to_utc(datetime(year, 1, 1, tzinfo=tz))
            end = self._to_utc(datetime(year + 1, 1, 1, tzinfo=tz))
            # 从参考新月推进到该年之前最近的一次新月
            n = math.floor((start - self._KNOWN_NEW).total_seconds()
                           / 86400.0 / self._SYNODIC)
            t = self._KNOWN_NEW + timedelta(days=n * self._SYNODIC)
            while t < end + timedelta(days=self._SYNODIC):
                new_moon = t
                full_moon = t + timedelta(days=self._SYNODIC / 2)
                if start <= new_moon < end:
                    # 日期/时刻按本地时区输出：日历页展示给用户的是"我哪天能看到"，
                    # 用 UTC 会让 UTC+8 用户在 08:00–16:00 发生的事件看到前一天。
                    ev_local = new_moon.astimezone(tz)
                    events.append({
                        "date": ev_local.strftime("%Y-%m-%d"),
                        "title": "🌑 新月", "type": "月相",
                        "detail": f"朔 {ev_local.strftime('%H:%M')} 前后 · 无月光干扰，"
                                  f"深空天体与银河观测最佳窗口",
                    })
                if start <= full_moon < end:
                    ev_local = full_moon.astimezone(tz)
                    events.append({
                        "date": ev_local.strftime("%Y-%m-%d"),
                        "title": "🌕 满月", "type": "月相",
                        "detail": f"望 {ev_local.strftime('%H:%M')} 前后 · 整夜可见，"
                                  f"适合观月摄月；月光强不宜深空观测",
                    })
                t += timedelta(days=self._SYNODIC)
        except Exception:
            events = []
        with self._moon_cache_lock:
            # 初算期间后台可能已发布精确朔望；此时沿用精算结果。
            return cache.setdefault(year, events)

    def get_all_events(self):
        local_now = site_now()
        y = local_now.year
        # 节气与流星雨已动态化（按年生成），EVENTS_2026 只保留其中的
        # 特殊说明行；为避免与动态结果重复，静态表仅在本年与目标年不符时补充。
        events = []
        for year in (y, y + 1):
            for d, t, e in get_solar_terms(year):
                events.append({"date": d, "title": t, "type": e,
                               "detail": _enrich_static_event(t, e, d)})
        events.extend(self.get_cached_eclipses())
        events.extend(self.get_moon_phase_events(y))
        events.extend(self.get_moon_phase_events(y + 1))
        # E11：动态事件（流星雨按年漂移 + 行星冲日/合月实算）。
        # 只在后台线程预热后从缓存读，主线程不触发重算（见 precompute_events）。
        with self._dynamic_lock:
            cached = self._dynamic_event_cache
        dynamic = cached[2] if cached and cached[0][:2] == (local_now.date(), local_now.tzinfo) else []
        events.extend(dynamic)
        # 静态表兜底：仅当动态引擎完全没预热成功（缓存为空）时启用。
        # 节气已由 get_solar_terms 动态生成，静态表里只补充**非节气**的
        # 特殊说明行，否则同一节气会出现两次。
        if not dynamic and y == 2026:
            events.extend({"date": d, "title": t, "type": e,
                           "detail": _enrich_static_event(t, e, d)}
                          for d, t, e in EVENTS_2026 if e != "节气")
        # 去重（静态表将来若含同类事件，动态计算优先）
        seen = set()
        out = []
        for e in sorted(events, key=lambda x: x["date"]):
            key = (e["date"], e["title"])
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
        return out

    def precompute_events(self, days: int = 365):
        """后台线程预热动态事件缓存（重计算，切勿在主线程调用）。

        计算完成后 get_all_events() 即可直接取用，无需再次访问 skyfield。
        缓存 6 小时；日历视图重复创建时不重复跑整年 Skyfield 搜索。
        """
        start = site_now()
        key = (start.date(), start.tzinfo, int(days))
        with self._dynamic_lock:
            cached = self._dynamic_event_cache
        if cached and cached[0] == key and time.monotonic() - cached[1] < 6 * 3600:
            return cached[2]
        from app.api.event_engine import get_dynamic_events
        year_start = start.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        span_days = (start.date() - year_start.date()).days + int(days)
        try:
            events = get_dynamic_events(days=span_days, from_date=year_start)
        except Exception:
            return []
        with self._dynamic_lock:
            now = site_now()
            if (now.date(), now.tzinfo) == key[:2]:
                self._dynamic_event_cache = (key, time.monotonic(), events)
        return events

    # ── 日/月食预报（专业功能C） ──
    _R_SUN_KM = 696000.0
    _R_MOON_KM = 1737.4
    _R_EARTH_KM = 6371.0
    _R_EARTH_EQ_KM = 6378.137

    def get_cached_eclipses(self):
        """仅返回已计算完成的食事件（主线程安全，不触发重计算）。"""
        out = []
        with self._eclipse_lock:
            site = (site_tz(), config.latitude, config.longitude)
            snapshot = [events for (year, *context), events in self._eclipse_cache.items()
                        if tuple(context) == site]
        for evs in snapshot:
            out.extend(evs)
        return out

    def compute_eclipses(self, year):
        """计算指定年份的日/月食（重计算，务必在后台线程调用）。结果缓存。"""
        key = (year, site_tz(), config.latitude, config.longitude)
        with self._eclipse_lock:
            if key in self._eclipse_cache:
                return self._eclipse_cache[key]
        events = []
        try:
            if self._ensure_loaded() and _np is not None:
                events = self._compute_lunar_eclipses(*key) + self._compute_solar_eclipses(*key)
            else:
                return []
        except Exception:
            return []
        with self._eclipse_lock:
            self._eclipse_cache[key] = events
        return events

    def _compute_lunar_eclipses(self, year, tz, latitude, longitude):
        from skyfield import eclipselib
        t0 = self._ts.from_datetime(datetime(year, 1, 1, tzinfo=tz))
        t1 = self._ts.from_datetime(datetime(year + 1, 1, 1, tzinfo=tz))
        times, kinds, details = eclipselib.lunar_eclipses(t0, t1, self._eph)
        kind_cn = {0: "半影月食", 1: "月偏食", 2: "月全食"}
        events = []
        for i, (ti, ki) in enumerate(zip(times, kinds)):
            local_dt = ti.utc_datetime().astimezone(tz)
            # 本影食分：(本影半径 + 月半径 - 最近距离) / 月直径
            mag = None
            try:
                u_r = details["umbra_radius_radians"][i]
                m_r = details["moon_radius_radians"][i]
                closest = details["closest_approach_radians"][i]
                mag = round(float((u_r + m_r - closest) / (2 * m_r)), 2)
            except Exception:
                pass
            visible_phase, local_times = self._lunar_visible_phase(
                ti, details, i, int(ki), latitude, longitude, tz)
            visible = visible_phase is not None
            title = kind_cn.get(int(ki), "月食")
            detail = f"全球食甚 {local_dt.strftime('%H:%M')} 本地时"
            if mag is not None and int(ki) != 0:
                detail += f" · 食分 {mag}"
            if visible:
                detail += f" · 本地可见{visible_phase}约 {local_times}（月心高于地平线）"
            else:
                detail += " · 整个食程月心在本站地平线下"
            events.append({
                "date": local_dt.strftime("%Y-%m-%d"),
                "title": title,
                "type": "月食",
                "detail": detail,
                "visible_local": visible,
                "local_phase": visible_phase,
                "path": None,
            })
        return events

    def _lunar_visible_phase(self, peak, details, index, kind, latitude, longitude, tz):
        """Intersect the shadow contacts with the local Moon-above-horizon intervals."""
        from skyfield import almanac
        from skyfield.functions import angle_between

        earth, moon, sun = self._earth, self._planets["moon"], self._planets["sun"]
        moon_vector = moon - earth

        def shadow_offset(t):
            return angle_between(moon_vector.at(t).position.au,
                                 -earth.at(t).observe(sun).apparent().position.au)

        radius = details["moon_radius_radians"][index]
        umbra = details["umbra_radius_radians"][index]
        thresholds = [details["penumbra_radius_radians"][index] + radius,
                      umbra + radius, umbra - radius][:kind+1]
        # Refine contacts on both sides of the known maximum in parallel. Shadow
        # radii are those at greatest eclipse; the displayed windows are approximate.
        correction = details["closest_approach_radians"][index] - shadow_offset(peak)
        limits = _np.repeat(thresholds, 2)
        inside = _np.full(len(limits), peak.tt)
        outside = inside + _np.tile([-0.25, 0.25], len(thresholds))
        for _ in range(15):
            mid = (inside + outside) / 2
            eclipsed = shadow_offset(self._ts.tt_jd(mid)) + correction <= limits
            inside, outside = _np.where(eclipsed, mid, inside), _np.where(eclipsed, outside, mid)
        contacts = ((inside + outside) / 2).reshape(-1, 2)
        first, last = contacts[0]
        place = _sf_wgs84.latlon(latitude, longitude)
        above = almanac.risings_and_settings(self._eph, moon, place, horizon_degrees=0.0)
        transitions, _ = almanac.find_discrete(self._ts.tt_jd(first), self._ts.tt_jd(last), above)
        edges = _np.r_[first, transitions.tt, last]
        up = above(self._ts.tt_jd((edges[1:] + edges[:-1]) / 2))
        labels = ("半影阶段", "偏食阶段", "全食阶段")
        for phase in range(kind, -1, -1):
            start, end = contacts[phase]
            intervals = [(max(start, a), min(end, b)) for a, b, yes in zip(edges, edges[1:], up)
                         if yes and max(start, a) < min(end, b)]
            if intervals:
                def local(jd):
                    return self._ts.tt_jd(jd).utc_datetime().astimezone(tz).strftime("%m-%d %H:%M")
                return labels[phase], "、".join(f"{local(a)}–{local(b)}" for a, b in intervals)
        return None, ""

    def _compute_solar_eclipses(self, year, tz, latitude, longitude):
        """日食：日月地心角距极小值 + 影轴几何（gamma 判据），中心食附路径。"""
        from skyfield.searchlib import find_minima
        t0 = self._ts.from_datetime(datetime(year, 1, 1, tzinfo=tz))
        t1 = self._ts.from_datetime(datetime(year + 1, 1, 1, tzinfo=tz))
        sun_v = self._planets["sun"] - self._earth
        moon_v = self._planets["moon"] - self._earth

        def sep_deg(t):
            e = self._earth.at(t)
            s = e.observe(self._planets["sun"]).apparent()
            m = e.observe(self._planets["moon"]).apparent()
            return s.separation_from(m).degrees
        sep_deg.step_days = 5.0

        tmin, smin = find_minima(t0, t1, sep_deg)
        events = []
        for ti, si in zip(tmin, smin):
            if si > 2.0:
                continue
            sp = sun_v.at(ti).position.km
            mp = moon_v.at(ti).position.km
            axis = mp - sp
            u = axis / _np.linalg.norm(axis)
            closest = sp - _np.dot(sp, u) * u
            gamma = _np.linalg.norm(closest) / self._R_EARTH_EQ_KM
            d_sm = _np.linalg.norm(mp - sp)
            l_umbra = d_sm * self._R_MOON_KM / (self._R_SUN_KM - self._R_MOON_KM)
            d_me = _np.linalg.norm(mp)
            kind = None
            penumbra_limit = (
                self._R_EARTH_EQ_KM
                + self._R_MOON_KM
                + (d_me / d_sm) * (self._R_SUN_KM + self._R_MOON_KM)
            ) / self._R_EARTH_EQ_KM
            if gamma < 0.9972:
                surface_d_me = d_me - self._R_EARTH_KM * math.sqrt(max(0.0, 1.0 - gamma * gamma))
                kind = "日全食" if l_umbra >= surface_d_me else "日环食"
            elif gamma < penumbra_limit:
                kind = "日偏食"
            if kind is None:
                continue
            local_dt = ti.utc_datetime().astimezone(tz)
            path = self._solar_path(ti) if kind in ("日全食", "日环食") else None
            local = self._solar_local_maximum(ti, latitude, longitude)
            visible = local is not None
            if local:
                local_dt = local["time"].astimezone(tz)
                detail = (f"本地最大可见 {local_dt:%H:%M:%S} · 本地{local['kind']}"
                          f" · 食分 {local['magnitude']:.3f}")
            else:
                detail = f"地心最近 {local_dt:%H:%M}（观测地时区） · 本地不可见"
            if path:
                p0, pm, p1 = path[0], path[len(path) // 2], path[-1]
                detail += f" · 中心线 {self._fmt_latlon(p0)}→{self._fmt_latlon(pm)}→{self._fmt_latlon(p1)}"
            events.append({
                "date": local_dt.strftime("%Y-%m-%d"),
                "title": kind,
                "type": "日食",
                "detail": detail,
                "visible_local": visible,
                "local_maximum": local_dt.isoformat() if local else None,
                "local_kind": local["kind"] if local else None,
                "path": path,
            })
        return events

    def _solar_path(self, t_max):
        """采样中心食影轴与地表交点（食甚前后±2h，每 15 分钟）。"""
        path = []
        sun_v = self._planets["sun"] - self._earth
        moon_v = self._planets["moon"] - self._earth
        au_km = 149597870.7
        try:
            from skyfield.positionlib import Geocentric
            for dt_min in range(-120, 121, 15):
                tt = self._ts.tt_jd(t_max.tt + dt_min / 1440.0)
                sp = sun_v.at(tt).position.km
                mp = moon_v.at(tt).position.km
                u = mp - sp
                u = u / _np.linalg.norm(u)
                b = _np.dot(sp, u)
                c = _np.dot(sp, sp) - self._R_EARTH_KM ** 2
                disc = b * b - c
                if disc < 0:
                    continue
                hit = sp + (-b - _np.sqrt(disc)) * u
                g = Geocentric(hit / au_km, t=tt)
                gp = _sf_wgs84.geographic_position_of(g)
                path.append((round(float(gp.latitude.degrees), 1),
                             round(float(gp.longitude.degrees), 1)))
        except Exception:
            pass
        return path or None

    def _solar_local_maximum(self, t_max, latitude, longitude):
        """求站心日面几何食分的极大，另检查日出日落切断的可见食段。"""
        from skyfield import almanac
        from skyfield.searchlib import find_maxima

        place = _sf_wgs84.latlon(latitude, longitude)
        observer = self._earth + place
        sun, moon = self._planets["sun"], self._planets["moon"]

        def discs(t):
            obs = observer.at(t)
            s, m = obs.observe(sun).apparent(), obs.observe(moon).apparent()
            rs = _np.arcsin(self._R_SUN_KM / s.distance().km)
            rm = _np.arcsin(self._R_MOON_KM / m.distance().km)
            return s, rs, rm, s.separation_from(m).radians

        def magnitude(t):
            _, rs, rm, sep = discs(t)
            return (rs + rm - sep) / (2 * rs)

        magnitude.step_days = 1 / 48
        start, end = (self._ts.tt_jd(t_max.tt + h / 24) for h in (-4, 4))
        peaks, _ = find_maxima(start, end, magnitude)
        above = almanac.risings_and_settings(self._eph, sun, place, horizon_degrees=0)
        crossings, states = almanac.find_discrete(start, end, above)
        # 切在地平线上的日食用可见侧一秒。几何判定以太阳中心高度为准。
        candidates = [*peaks, start, end]
        candidates.extend(self._ts.tt_jd(t.tt + (1 if rising else -1) / 86400)
                          for t, rising in zip(crossings, states))
        best = None
        for t in candidates:
            s, rs, rm, sep = discs(t)
            if s.altaz()[0].degrees <= 0 or sep >= rs + rm:
                continue
            mag = float((rs + rm - sep) / (2 * rs))
            if best is None or mag > best["magnitude"]:
                kind = "日偏食"
                if sep <= abs(rm - rs):
                    kind = "日全食" if rm >= rs else "日环食"
                best = {"kind": kind, "magnitude": mag, "time": t.utc_datetime()}
        return best

    @staticmethod
    def _fmt_latlon(p):
        lat, lon = p
        return f"{abs(lat):.0f}°{'N' if lat >= 0 else 'S'},{abs(lon):.0f}°{'E' if lon >= 0 else 'W'}"

    def get_bright_stars_altaz(self, dt: Optional[datetime] = None,
                               mag_limit: float = 99.0, max_count: int = 400,
                               device_name: Optional[str] = None):
        """返回可见恒星列表：name/ra/dec/mag/color/altitude/azimuth + HYG 附加字段。

        数据源为 HYG 星表（见 _stars_for_limit）。``device_name`` 决定取数上限档位；
        ``max_count`` 为兜底默认值。
        """
        if dt is None:
            dt = site_now()
        results = []
        picked_rows = _stars_for_limit(mag_limit, max_count, device_name)

        def _extra(row):
            """把 HYG 附加字段透传到结果里，供详情面板与悬停提示使用。"""
            out = {}
            if row.get("s"):
                out["spect"] = row["s"]
            if row.get("d"):
                out["dist_ly"] = row["d"]
            if row.get("con"):
                out["constellation"] = row["con"]
            if row.get("e"):
                out["proper_en"] = row["e"]
            if row.get("l"):
                out["luminosity"] = row["l"]
            return out

        if self._ensure_loaded():
            t = self._ts.utc(*self._utc_tuple(dt))
            obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
            # 向量化：Skyfield 的 Star 支持 ra/dec 数组，一次 observe 计算全部恒星。
            # 旧实现逐颗 observe：1200 颗约 940ms；向量化后约 47ms（约 20 倍），
            # 对每秒刷新一次的时间模拟尤其关键。
            if _np is not None and picked_rows:
                try:
                    ra_h = _np.asarray(
                        [r.get("ra", 0.0) / 15.0 for r in picked_rows], dtype=float)
                    dec_d = _np.asarray(
                        [r.get("dec", 0.0) for r in picked_rows], dtype=float)
                    star = _sf_Star(ra_hours=ra_h, dec_degrees=dec_d)
                    app = obs.at(t).observe(star).apparent()
                    alt, az, _ = app.altaz()
                    alts = _np.asarray(alt.degrees, dtype=float)
                    azs = _np.asarray(az.degrees, dtype=float)
                    for row, alt_d, az_d in zip(picked_rows, alts, azs):
                        if alt_d > 0:
                            results.append({
                                "name": row.get("n", "?"),
                                "ra": row.get("ra", 0.0),
                                "dec": row.get("dec", 0.0),
                                "mag": row.get("m", 99),
                                "color": row.get("c", "#FFFFFF"),
                                "altitude": float(alt_d),
                                "azimuth": float(az_d),
                                **_extra(row),
                            })
                    return sorted(results, key=lambda x: x.get("mag", 99))
                except Exception:
                    results = []
                    logger.debug("星历不可用，按星表坐标计算恒星", exc_info=True)

        # 星历缺失或模拟日期超出范围时，目录坐标仍能独立转换。
        lst = self._approx_lst(dt)
        for row in picked_rows:
            name, ra, dec, mag, color = _star_tuple(row)
            ra_date, dec_date = precess_j2000(ra, dec, dt)
            vis = radec_to_altaz(ra_date / 15.0, dec_date, config.latitude,
                                 config.longitude, dt, lst_hours=lst)
            if vis.is_above:
                results.append({"name": name, "ra": ra, "dec": dec, "mag": mag,
                                "color": color, "altitude": vis.alt_deg,
                                "azimuth": vis.az_deg, **_extra(row)})
        return sorted(results, key=lambda x: x.get("mag", 99))

    def _approx_lst(self, dt):
        """本地恒星时（小时）。委托模块级实现，保证与 radec_to_altaz 同口径。"""
        from app.config import config
        return _approx_lst(config.latitude, config.longitude, dt)

    def _local_day_window(self, dt):
        """Return skyfield times spanning the *local* calendar day [00:00, 24:00).

        Using the UTC date components of ``dt`` is wrong near local midnight
        (the UTC date can differ by a day, dropping the day's sunrise/sunset
        from the search window). Convert the local midnight to UTC instead.
        """
        local_dt = to_site(dt)
        local_midnight = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        start_utc = self._to_utc(local_midnight)
        t0 = self._ts.from_datetime(start_utc)
        t1 = self._ts.from_datetime(self._to_utc(local_midnight + timedelta(days=1)))
        return t0, t1

    @staticmethod
    def _julian_day(dt):
        return _julian_day_utc(to_utc(dt))

    def get_sun_times(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        lat, lon = config.latitude, config.longitude

        if self._ensure_loaded():
            try:
                from skyfield import almanac
                location = _sf_wgs84.latlon(lat, lon)
                t0, t1 = self._local_day_window(dt)
                f = almanac.sunrise_sunset(self._eph, location)
                times, events = almanac.find_discrete(t0, t1, f)
                sunrise = sunset = None
                for t, e in zip(times, events):
                    local_time = to_site(t.utc_datetime()).strftime("%H:%M")
                    if e == 1:
                        sunrise = local_time
                    else:
                        sunset = local_time
                result = {"sunrise": sunrise or "--:--", "sunset": sunset or "--:--"}
                if sunrise is None and sunset is None:
                    result["polar"] = True
                    result["polar_state"] = "day" if f(t0) else "night"
                return result
            except Exception:
                pass

        lat_rad = math.radians(lat)
        decl = 23.44 * math.sin(math.radians(360 / 365 * (local_ymd(dt)[3] - 81)))
        if abs(lat) >= 89.999:
            return {"sunrise": "--:--", "sunset": "--:--", "polar": True,
                    "polar_state": "day" if (lat * decl) >= 0 else "night"}
        decl_rad = math.radians(decl)
        cos_ha = -math.tan(lat_rad) * math.tan(decl_rad)
        if -1 <= cos_ha <= 1:
            ha = math.degrees(math.acos(cos_ha))
            day_len = ha / 15 * 2
            # 无星历兜底也必须考虑经度：北京/乌鲁木齐同用 UTC+8，
            # 但乌鲁木齐的太阳正午晚约 2 小时（旧代码固定 noon=12）。
            try:
                off_h = to_site(dt).replace(hour=12).utcoffset().total_seconds() / 3600.0
            except Exception:
                off_h = 0.0
            noon = 12.0 + (off_h * 15.0 - lon) / 15.0
            sunrise_h = (noon - day_len / 2) % 24
            sunset_h = (noon + day_len / 2) % 24
        else:
            # 极区：太阳全天在地平线上（极昼）或下（极夜），无真实的日出/日落时刻。
            # 如实返回 --:--（与 skyfield 分支一致），不谎报 12:00。
            return {"sunrise": "--:--", "sunset": "--:--", "polar": True,
                    "polar_state": "night" if cos_ha > 1 else "day"}

        sr_h, sr_m = int(sunrise_h), int((sunrise_h % 1) * 60)
        ss_h, ss_m = int(sunset_h), int((sunset_h % 1) * 60)
        return {"sunrise": f"{sr_h:02d}:{sr_m:02d}", "sunset": f"{ss_h:02d}:{ss_m:02d}",
                "approximate": True}

    def get_moon_times(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        lat, lon = config.latitude, config.longitude
        moon = self.get_moon_phase(dt)

        if self._ensure_loaded():
            try:
                from skyfield import almanac
                location = _sf_wgs84.latlon(lat, lon)
                # 从当前时刻向后搜索，而不是固定 06:00→次日 06:00 后
                # 分别取“最后一个升/最后一个落”——那样会把下午月落和
                # 次日凌晨月升拼成一对，出现“月升在前、月落在后”的倒挂。
                start_utc = to_utc(dt)
                t0 = self._ts.from_datetime(start_utc)
                t1 = self._ts.from_datetime(start_utc + timedelta(hours=48))
                f = almanac.risings_and_settings(self._eph, self._planets["moon"], location)
                times, events = almanac.find_discrete(t0, t1, f)
                seq = [(t, int(e)) for t, e in zip(times, events)]
                rise = next((t for t, e in seq if e == 1), None)
                set_ = next((t for t, e in seq if e == 0), None)

                def _event(t):
                    if t is None:
                        return "--:--", ""
                    local = to_site(t.utc_datetime())
                    return local.strftime("%H:%M"), local.strftime("%m-%d")

                moonrise, mr_date = _event(rise)
                moonset, ms_date = _event(set_)
                # 星历成功时不再用“6+相位×24”编造时刻：
                # 极区月亮可能整天不升/不落，只能如实显示 --:--。
                return {
                    "moonrise": moonrise,
                    "moonset": moonset,
                    "moonrise_date": mr_date,
                    "moonset_date": ms_date,
                    "moon_phase": moon,
                    "no_event": rise is None or set_ is None,
                }
            except Exception:
                pass

        # 无星历时的纯相位估算：显式标记 approximate，避免与真实星历混淆
        phase = moon["phase"]
        mr_h = (6 + phase * 24) % 24
        ms_h = (mr_h + 12) % 24
        mr_hh, mr_mm = int(mr_h), int((mr_h % 1) * 60)
        ms_hh, ms_mm = int(ms_h), int((ms_h % 1) * 60)
        return {
            "moonrise": f"{mr_hh:02d}:{mr_mm:02d}",
            "moonset": f"{ms_hh:02d}:{ms_mm:02d}",
            "moon_phase": moon,
            "approximate": True,
        }

    @staticmethod
    def get_jd(dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        return round(SkyCalculator._julian_day(dt), 5)

    @staticmethod
    def get_mjd(dt: Optional[datetime] = None):
        return round(SkyCalculator.get_jd(dt) - 2400000.5, 5)

    @staticmethod
    def airmass(altitude_deg):
        if altitude_deg <= 0:
            return None
        return round(
            1.0 / (math.sin(math.radians(altitude_deg))
                   + 0.50572 * (altitude_deg + 6.07995) ** -1.6364), 2)

    def get_best_window(self, dt: Optional[datetime] = None):
        """观测地本夜太阳中心低于 −18° 的区间（当地正午至次日正午）。"""
        from app.api.twilight import dark_intervals

        local = to_site(dt) if dt is not None else site_now()
        day = local.date()
        lat, lon = config.latitude, config.longitude
        if local.hour < 12:
            previous, _ = dark_intervals(self, lat, lon, day - timedelta(days=1), local.tzinfo)
            if any(b > local for a, b in previous):
                day -= timedelta(days=1)
        spans, approximate = dark_intervals(self, lat, lon, day, local.tzinfo)
        local_spans = [(a.astimezone(local.tzinfo), b.astimezone(local.tzinfo)) for a, b in spans]
        durations = [(b - a).total_seconds() / 3600 for a, b in spans]
        quality = "太阳中心低于 −18°" if spans else "本夜没有天文黑夜"
        if approximate:
            quality += "（近似太阳位置）"
        return {
            "start": local_spans[0][0].strftime("%H:%M") if spans else "--:--",
            "end": local_spans[-1][1].strftime("%H:%M") if spans else "--:--",
            "start_date": local_spans[0][0].strftime("%m-%d") if spans else "",
            "end_date": local_spans[-1][1].strftime("%m-%d") if spans else "",
            "intervals": local_spans, "duration_hours": round(sum(durations), 1),
            "quality": quality, "approximate": approximate,
        }

    # 星图一次只画 MAX_DSO_DRAW 个，侧栏列表最多展示 20 条，
    # 因此这里按"高度优先"截断，避免为 1.2 万个天体全量算 alt/az/transit。
    def get_dso_visibility(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = site_now()
        results = []
        _load_dso()
        lat, lon = config.latitude, config.longitude
        lst = _approx_lst(lat, lon, dt)
        midnight = to_site(dt).replace(hour=0, minute=0, second=0, microsecond=0)
        lst_mid = _approx_lst(lat, lon, midnight)
        for obj, ra_date, alt_deg, az_deg in _dso_positions(DSO_CATALOG, dt, lat, lon, lst):
            if alt_deg <= 0:
                continue
            transit_h = ((ra_date / 15.0 - lst_mid) % 24) / 1.00273790935
            results.append({
                "id": obj.get("id", ""),
                "name": obj.get("name", ""),
                "cn": obj.get("cn", ""),
                "type": obj.get("type", ""),
                "mag": obj.get("mag", 99),
                "size": obj.get("size", 0),
                "dist_ly": obj.get("dist_ly", 0),
                "bortle": obj.get("bortle", 9),
                "visible": True,
                "altitude": round(alt_deg, 1),
                "azimuth": round(az_deg, 1),
                "transit_hour": round(transit_h, 1),
            })
        # 不再按高度截断：旧实现只保留最高处的 1500 个目标，会把 M31、
        # M7 等低高度亮 DSO 挤掉，渲染器按 ID 查不到位置就完全不画。
        # 这里返回全部地平线以上目标，绘制数量由渲染层按星等/屏幕裁剪。
        return sorted(results, key=lambda x: (x["mag"], -x["altitude"]))

    # =========================================================================
    # 小行星 / 彗星星历（开普勒传播，离线计算地平坐标）
    # =========================================================================
    _MINOR_BODIES = []
    _MINOR_LOADED = False
    _MINOR_LOCK = threading.Lock()

    def _load_minor_bodies(self):
        if self._MINOR_LOADED:
            return
        with self._MINOR_LOCK:
            if self._MINOR_LOADED:
                return
            path = DATA_DIR / "minor_bodies.json"
            try:
                self._MINOR_BODIES = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._MINOR_BODIES = []
            self._MINOR_LOADED = True

    def get_minor_bodies(self, dt: Optional[datetime] = None):
        """Station-centred directions from daily JPL Horizons astrometry."""
        from app.api.minor_ephemeris import at_time, topocentric

        utc = to_utc(dt)
        self._load_minor_bodies()
        ephemeris = at_time(utc)
        if not ephemeris or not self._ensure_loaded():
            return []
        t = self._ts.from_datetime(utc)
        observer = _sf_wgs84.latlon(config.latitude, config.longitude)
        try:
            barycenter = (self._earth + observer).at(t)
        except ValueError:
            return []
        rows = []
        for body in self._MINOR_BODIES:
            entry = ephemeris.get(body.get("horizons"))
            if entry is None:
                continue
            vector, mag = entry
            position = topocentric(self, observer, t, vector, barycenter)
            ra, dec, distance = position.radec()
            alt, az, _ = position.apparent().altaz()
            rows.append({
                **body, "ra": ra.hours, "dec": dec.degrees, "altitude": alt.degrees,
                "azimuth": az.degrees, "distance_au": distance.au, "mag": mag,
                "ephemeris_source": "NASA/JPL Horizons · 逐日星历插值",
            })
        return sorted(rows, key=lambda r: r["mag"] if r["mag"] is not None else math.inf)

    SATELLITE_CATALOG = [
        # (norad, 名称, 颜色, 是否主要, 典型视星等) —— 星等用于观测设备过滤。
        # 54222/54223 曾被标成"星链-1000/1001"，实际分别是 FALCON HEAVY DEB
        # 与 COSMOS 2563（EKS 6）；这里换成 Celestrak visual 组中可核对的目标。
        (25544, "ISS (国际空间站)", "#FFFFFF", True, -1.8),
        (48274, "天宫空间站", "#FFD700", True, 1.5),
        (20580, "哈勃望远镜", "#6C8CFF", True, 3.0),
        (50463, "韦伯望远镜", "#B8860B", True, 25.0),   # L2 深空，地面不可见
        (25994, "Terra 地球观测卫星", "#4CAF50", False, 4.5),
        (27424, "Aqua 水卫星", "#38BDF8", False, 4.8),
    ]
    # L2 深空目标没有地面 TLE；不要每小时为它发一次注定失败的请求。
    _NO_TLE_IDS = {50463}

    _tle_cache = None
    _tle_cache_time = 0
    _tle_fetch_lock = threading.Lock()
    _tle_file = Path.home() / ".startrail" / "tle_cache.json"

    def _save_tle_local(self, data, fetched_at=None):
        try:
            self._tle_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "fetched_at": float(fetched_at if fetched_at is not None else time.time()),
                "tles": {str(k): list(v) if isinstance(v, tuple) else v
                         for k, v in data.items()},
            }
            tmp = self._tle_file.with_name(self._tle_file.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(self._tle_file))
        except Exception:
            pass

    def _load_tle_local(self):
        """返回 (TLE 字典, fetched_at)；兼容旧版无时间戳的裸字典。"""
        try:
            if self._tle_file.exists():
                raw = json.loads(self._tle_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("tles"), dict):
                    data, fetched_at = raw["tles"], float(raw.get("fetched_at", 0) or 0)
                else:
                    data, fetched_at = raw, 0.0
                return ({int(k): tuple(v) if isinstance(v, list) else v
                         for k, v in data.items()}, fetched_at)
        except Exception:
            pass
        return {}, 0.0

    def _fetch_tle(self):
        # 单飞：两个后台网络任务同时拉 TLE 时，第二个直接复用第一个的结果。
        with self._tle_fetch_lock:
            return self._fetch_tle_impl()

    def _fetch_tle_impl(self):
        now = time.time()
        if self._tle_cache and (now - self._tle_cache_time) < 3600:
            return self._tle_cache

        local, local_ts = self._load_tle_local()
        if local and not self._tle_cache:
            self._tle_cache = local
            self._tle_cache_time = local_ts
            if local_ts and (now - local_ts) < 3600:
                return local

        # Celestrak 的 CATNR **不支持**逗号分隔多值（会返回 "Invalid query"），
        # 因此改用 GROUP=visual 一次拉取最亮卫星目录，再按 NORAD 过滤。
        # 旧代码的 CATNR=a,b,c 实际每轮都失败并退化成逐颗请求。
        wanted = {s[0] for s in self.SATELLITE_CATALOG
                  if s[0] not in self._NO_TLE_IDS}
        url = "https://celestrak.org/NORAD/elements/gp.php?GROUP=visual&FORMAT=TLE"
        tle_dict = {}
        if is_shutting_down():
            return self._tle_cache or {}
        try:
            resp = get_with_fallback(url, session=get_session(), timeout=15)
            # 400/404 may apply only to this group query.
            if resp.status_code not in (200, 400, 404):
                return self._tle_cache or {}
            if resp.status_code == 200:
                blocks = resp.text.strip().splitlines()
                # 3 行一组：name / line1 / line2
                for i in range(0, max(0, len(blocks) - 2), 3):
                    try:
                        nm = blocks[i].strip()
                        l1 = blocks[i + 1].strip()
                        l2 = blocks[i + 2].strip()
                        if (l1.startswith("1 ") and l2.startswith("2 ")):
                            # NORAD id 在第 2 行第 3-7 列（固定格式）
                            norad = int(l1[2:7])
                            if norad in wanted:
                                tle_dict[norad] = (nm, l1, l2)
                    except (ValueError, IndexError):
                        continue
        except Exception:
            # 单颗查询使用同一主机，断网时回退到本地缓存。
            return self._tle_cache or {}

        # 只对 GROUP=visual 里缺失的目标逐颗重试（例如深空/暗弱目标）。
        missing = wanted - set(tle_dict)
        for norad_id in missing:
            if is_shutting_down():
                return self._tle_cache or {}
            try:
                r = get_with_fallback(
                    f"https://celestrak.org/NORAD/elements/gp.php?CATNR={norad_id}&FORMAT=TLE",
                    session=get_session(), timeout=10)
                if r.status_code not in (200, 400, 404):
                    break
                if r.status_code == 200:
                    lines = r.text.strip().splitlines()
                    if (len(lines) >= 3 and lines[1].strip().startswith("1 ")
                            and lines[2].strip().startswith("2 ")):
                        tle_dict[norad_id] = (lines[0].strip(), lines[1].strip(), lines[2].strip())
            except Exception:
                break
        else:
            if tle_dict and not is_shutting_down():
                self._tle_cache = tle_dict
                self._tle_cache_time = now
                self._save_tle_local(tle_dict, now)
        # A host outage midway through a refresh must not expire older satellites
        # or mark the partial response as a fresh complete cache.
        return {**(self._tle_cache or {}), **tle_dict}

    def get_satellite_positions(self, dt: Optional[datetime] = None):
        return compute_satellites_bg(self.get_satellite_positions_bg(dt))

    def predict_satellite_passes(self, norad_id, dt: Optional[datetime] = None, duration_hours=24):
        """未来完整经过高度阈值 10° 的过境，按开始时刻排序。"""
        start = to_utc(dt)
        duration = timedelta(hours=duration_hours)
        if duration <= timedelta(0) or not _SF_AVAILABLE:
            return []
        end = start + duration
        location = (config.latitude, config.longitude)
        display_tz = site_tz()
        tle = self._fetch_tle().get(norad_id)
        if not tle:
            return []
        unix_epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        bucket = int((start - unix_epoch).total_seconds() // 300)
        key = (norad_id, tuple(tle), location, duration, bucket)
        with self._pass_lock:
            passes = self._pass_cache.get(key)
        if passes is None:
            try:
                ts = _sf_load.timescale()
                name, line1, line2 = tle
                sat = _sf_EarthSatellite(line1, line2, name, ts)
                observer = _sf_wgs84.latlon(*location)
                # 算完整缓存区间。命中同一时间桶时，再按本次实际起止筛选。
                begin = unix_epoch + timedelta(seconds=bucket * 300)
                stop = begin + timedelta(minutes=5) + duration
                epoch = sat.epoch.utc_datetime()
                begin = max(begin, epoch - timedelta(days=14))
                stop = min(stop, epoch + timedelta(days=14))
                if begin >= stop:
                    return []
                times, codes = sat.find_events(observer, ts.from_datetime(begin),
                                               ts.from_datetime(stop), altitude_degrees=10.0)
                passes = []
                rise = peak = None
                peak_alt = -90.0
                for event_time, code in zip(times, codes):
                    if code == 0:
                        rise = event_time.utc_datetime()
                        peak = None
                        peak_alt = -90.0
                    elif code == 1 and rise is not None:
                        altitude = (sat - observer).at(event_time).altaz()[0].degrees
                        if altitude > peak_alt:
                            peak_alt = altitude
                            peak = event_time.utc_datetime()
                    elif code == 2 and rise is not None and peak is not None:
                        setting = event_time.utc_datetime()
                        visible = None
                        if self._ensure_loaded():
                            try:
                                pieces = max(1, math.ceil((setting - rise).total_seconds() / 30))
                                sample = ts.from_datetimes([rise + (setting - rise) * (i / pieces)
                                                           for i in range(pieces + 1)])
                                sun = (self._earth + observer).at(sample).observe(self._eph["sun"])
                                solar_altitude = sun.apparent().altaz()[0].degrees
                                visible = bool((sat.at(sample).is_sunlit(self._eph) & (solar_altitude < -6)).any())
                            except (ValueError, KeyError, ArithmeticError):
                                pass
                        passes.append((rise, peak, setting, peak_alt, visible))
                        rise = peak = None
            except (ValueError, TypeError, ArithmeticError):
                return []
            with self._pass_lock:
                self._pass_cache[key] = passes
                if len(self._pass_cache) > 32:
                    del self._pass_cache[next(iter(self._pass_cache))]

        events = []
        for rise, peak, setting, altitude, visible in passes:
            if rise < start or setting > end:
                continue
            local_rise = rise.astimezone(display_tz)
            events.append({
                "start": local_rise.strftime("%H:%M"),
                "peak": peak.astimezone(display_tz).strftime("%H:%M"),
                "end": setting.astimezone(display_tz).strftime("%H:%M"),
                "date": local_rise.strftime("%Y-%m-%d"),
                "max_alt": round(float(altitude), 1),
                "optical_candidate": visible,
                "duration_min": round((setting - rise).total_seconds() / 60.0, 1),
            })
        return events

    def get_constellation_lines(self, dt: Optional[datetime] = None):
        raw = get_constellation_lines()
        if dt is None:
            return raw
        out = {}
        cache = {}
        for cn, segs in raw.items():
            converted = []
            for ra1, dec1, ra2, dec2 in segs:
                key1 = (ra1, dec1)
                key2 = (ra2, dec2)
                if key1 not in cache:
                    cache[key1] = precess_j2000(ra1, dec1, dt)
                if key2 not in cache:
                    cache[key2] = precess_j2000(ra2, dec2, dt)
                p1 = cache[key1]
                p2 = cache[key2]
                converted.append((p1[0], p1[1], p2[0], p2[1]))
            if converted:
                out[cn] = converted
        return out

    def get_dso_list(self):
        _load_dso()
        return DSO_CATALOG

    def get_current_constellations(self):
        month = site_now().month
        if 1 <= month <= 3:
            return ["猎户座", "金牛座", "双子座", "大熊座"]
        elif 4 <= month <= 6:
            return ["狮子座", "室女座", "大熊座", "小熊座"]
        elif 7 <= month <= 9:
            return ["天鹅座", "天琴座", "天蝎座", "人马座"]
        else:
            return ["仙后座", "宝瓶座", "双鱼座", "白羊座"]

    def get_satellite_positions_bg(self, dt=None):
        """Return (tle_dict, lat, lon, dt_tuple) for background computation.

        ``dt_tuple`` is a UTC (y,m,d,h,m,s) tuple so the background worker builds
        the correct skyfield time — using local wall-clock components here would
        shift every satellite position by the local UTC offset.
        """
        if dt is None:
            dt = site_now()
        return (self._fetch_tle(), config.latitude, config.longitude,
                self._utc_tuple(dt))


def compute_satellites_bg(data):
    """Run in background thread: compute satellite positions from TLE.

    `data` is (tle_dict, lat, lon, dt_tuple) as returned by get_satellite_positions_bg.
    Returns list of satellite dicts.
    """
    tle_dict, lat, lon, dt_tuple = data
    results = []
    try:
        if not _SF_AVAILABLE:
            return results
        ts = _sf_load.timescale()
        # 卫星传播不需要行星历表；加载 de421 只会白白拖延首次刷新。
        y, mo, d, h, mi, s = dt_tuple
        t = ts.utc(y, mo, d, h, mi, s)
        # 卫星是地心天体：用 wgs84.latlon 的地心向量，不能加 earth（SSB 中心）。
        obs_geo = _sf_wgs84.latlon(lat, lon)
        dt_utc = datetime(y, mo, d, h, mi, int(s), tzinfo=timezone.utc)

        for norad_id, sname, color, is_primary, smag in SkyCalculator.SATELLITE_CATALOG:
            tle = tle_dict.get(norad_id)
            if tle:
                try:
                    name, line1, line2 = tle
                    sat = _sf_EarthSatellite(line1, line2, name)
                    if abs(float(t - sat.epoch)) > 14:
                        continue
                    diff = sat - obs_geo
                    topo = diff.at(t)
                    alt, az, dist = topo.altaz()
                    if not all(math.isfinite(v) for v in (alt.degrees, az.degrees, dist.km)):
                        continue
                    ra, dec, _ = topo.radec()
                    traj = []
                    for minute in range(0, 31, 2):
                        ft = dt_utc + timedelta(minutes=minute)
                        tf = ts.utc(ft.year, ft.month, ft.day, ft.hour, ft.minute, ft.second)
                        fd = sat - obs_geo
                        ftopo = fd.at(tf)
                        fa, faz, _ = ftopo.altaz()
                        traj.append({"alt": fa.degrees, "az": faz.degrees})
                    results.append({
                        "norad": norad_id, "name": sname, "color": color,
                        "is_primary": is_primary, "mag": smag,
                        "altitude": alt.degrees,
                        "azimuth": az.degrees, "ra": ra.hours, "dec": dec.degrees,
                        "distance_km": round(dist.km, 0), "trajectory": traj,
                    })
                    continue
                except Exception:
                    pass
            # TLE 缺失时的占位轨迹：必须显式标记 synthetic，
            # 否则 UI 会把随机位置当成真实卫星显示。
            # 用 CRC32 而非内置 hash：后者跨进程不稳定。
            h = zlib.crc32(f"{norad_id}-{dt_tuple[4] // 5}".encode("utf-8"))
            alt = (h % 60) - 15
            results.append({
                "norad": norad_id, "name": sname, "color": color,
                "is_primary": is_primary, "mag": smag,
                "altitude": alt,
                "azimuth": h % 360, "ra": 0, "dec": 0,
                "distance_km": 500,
                "trajectory": [{"alt": alt + i * 0.5, "az": (h + i * 3) % 360} for i in range(31)],
                "synthetic": True,
            })
    except Exception:
        pass
    return results

def get_tonight_guide(dt=None):
    dt = tonight_reference(dt) if dt is not None else tonight_reference()

    def direction(azimuth):
        names = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
        return names[int(((azimuth + 22.5) % 360) // 45)]

    candidates = []

    moon = sky.get_moon_phase(dt)
    moon_pos = sky.get_moon_position(dt)
    if moon_pos and moon_pos["altitude"] > 0:
        moon_phase_names = {"新月": "一弯新月如钩", "蛾眉月": "蛾眉月挂天边",
                           "上弦月": "上弦月明如镜", "盈凸月": "月渐圆满",
                           "满月": "明月当空照", "亏凸月": "月华渐褪",
                           "下弦月": "下弦月静悬", "残月": "残月如弓"}
        mpn = moon.get("name", "月亮")
        desc = moon_phase_names.get(mpn, f"今晚是{mpn}")
        candidates.append({
            "name": f"🌙 月亮 ({mpn})", "type": "moon", "priority": 0,
            "altitude": moon_pos["altitude"], "azimuth": moon_pos["azimuth"],
            "brightness": 12.7, "description": desc,
            "detail": f"照明度 {moon['illumination']}，{mpn}是夜空中最明亮的天体。"
        })

    planets = sky.get_planet_positions(dt)
    planet_myths = {"金星":"维纳斯的化身","火星":"战神的象征","木星":"众神之王",
                    "土星":"时光之神","水星":"信使之神","天王星":"天空之神","海王星":"海洋之神"}
    planet_colors = {"金星":"洁白耀眼","火星":"微微发红","木星":"温暖金黄",
                     "土星":"淡黄柔和","水星":"银灰闪烁","天王星":"青绿幽光","海王星":"深蓝神秘"}
    for p in planets:
        if p.get("synthetic"):
            continue
        if p["altitude"] > 10:
            name = p["name"]
            myth = planet_myths.get(name, "神秘天体")
            col = planet_colors.get(name, "闪烁")
            candidates.append({
                "name": f"🪐 {name}", "body_name": name, "type": "planet", "priority": 1,
                "altitude": p["altitude"], "azimuth": p["azimuth"],
                "brightness": -p.get("magnitude", 5),
                "description": f"今晚{name}在{direction(p['azimuth'])}方天空{col}，它是{myth}。",
                "detail": f"星等约 {p.get('magnitude', 0):.1f}，适合小型望远镜观测。"
            })

    stars_visible = sky.get_bright_stars_altaz(dt, mag_limit=2.0)
    star_poems = {
        "天狼星":"大犬座的主星，冬季最亮的恒星",
        "织女星":"织女与牛郎隔河相望",
        "牛郎星":"牵牛星与织女星遥遥相对",
        "大角星":"牧夫座的璀璨明珠",
        "五车二":"御夫座中最明亮的恒星",
        "参宿四":"猎户座的红超巨星",
        "参宿七":"猎户座的蓝白巨星",
        "天津四":"天鹅座的尾部明星",
        "北河三":"双子座中较亮的一颗",
    }
    for s in stars_visible[:6]:
        name = s["name"]
        poem = star_poems.get(name, f"夜空中的璀璨之星")
        candidates.append({
            "name": f"⭐ {name}", "body_name": name, "type": "star", "priority": 2,
            "altitude": s["altitude"], "azimuth": s["azimuth"],
            "brightness": -s.get("mag", 5),
            "description": f"今晚{name}在{direction(s['azimuth'])}方天空闪耀，{poem}。",
            "detail": f"星等 {s.get('mag', 0):.1f}，{'即使在城市中也能看到' if s.get('mag',0) < 2 else '需要到暗空下观测'}。"
        })

    candidates.sort(key=lambda x: (-x["brightness"], x["priority"]))
    top3 = candidates[:3]

    score = None
    conditions = {}
    from app.api.atmosphere_api import estimate_atmosphere
    from app.api.stargazing_forecast import forecast_at, get_hourly_forecast, hourly_weather
    from app.api.weather_api import calc_stargazing_index, cloud_cover
    lat, lon = config.latitude, config.longitude
    rows = get_hourly_forecast(lat, lon, hours=24, timeout=5)
    row = forecast_at(rows, dt)
    weather = hourly_weather(row) if row else None
    cloud_pct = cloud_cover(weather)
    if row is not None and cloud_pct is not None:
        sun_alt = approximate_sun_altitude(lat, lon, dt)
        score = calc_stargazing_index(
            weather, moon, sun_altitude=sun_alt,
            moon_altitude=moon_pos.get("altitude") if moon_pos else None,
            pop=row["pop"] / 100 if row.get("pop") is not None else None,
        )[0]
        cd = "少云" if cloud_pct <= 20 else ("多云" if cloud_pct <= 60 else "阴天")
        conditions["cloud"] = {"value": f"{cloud_pct:g}%", "detail": cd}
        cur = estimate_atmosphere(weather, sun_alt)
        if cur:
            conditions["seeing"] = {"value": f'{cur["seeing"]}″', "detail": cur["rating_label"] + "（估算）"}
            e = cur["extinction"]
            td = "极佳" if e < 0.3 else ("良好" if e < 0.5 else ("一般" if e < 0.8 else "较差"))
            conditions["transparency"] = {"value": f"{e:.1f}", "detail": td + "（估算）"}

    if score is None:
        stars_rating = 0
        score_text = "该时段缺少云量预报"
        score_advice = "无法评估观星条件；以下目标仅按天体位置推荐。"
    elif score >= 80:
        stars_rating = 5
        score_text = "✨✨✨✨✨ 绝佳观测夜！"
        score_advice = "带上你的望远镜，今晚星空璀璨。"
    elif score >= 60:
        stars_rating = 4
        score_text = "✨✨✨✨ 适宜观测"
        score_advice = "条件不错，出门看看星星吧。"
    elif score >= 40:
        stars_rating = 3
        score_text = "✨✨✨ 可以一试"
        score_advice = "云量较多，但亮星仍可见。"
    elif score >= 20:
        stars_rating = 2
        score_text = "✨✨ 条件一般"
        score_advice = "月光较强或云层较厚，建议关注亮星。"
    else:
        stars_rating = 1
        score_text = "✨ 不太理想"
        score_advice = "天气不佳，建议改日再观测。"

    return {
        "targets": top3, "reference_time": dt.strftime("%m/%d %H:%M"),
        "weather_source": "Open-Meteo 逐小时预报" if score is not None else "",
        "rating": stars_rating,
        "rating_text": score_text,
        "advice": score_advice,
        "stargazing_index": 0 if score is None else score,
        "score_known": score is not None,
        "conditions": conditions,
    }

sky = SkyCalculator()
