import math
import json
import os
import time
import threading
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# 保护星历文件拷贝的并发（避免两线程同时写坏半截文件）
_BSP_COPY_LOCK = threading.Lock()

from app.config import config
from app.api.client import get_session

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

BRIGHT_STARS = [
    ("天狼星", 101.287, -16.716, -1.46, "#A8C8FF"),
    ("老人星", 95.988, -52.696, -0.72, "#FFD700"),
    ("大角星", 213.915, 19.182, -0.05, "#FFB347"),
    ("织女星", 279.235, 38.784, 0.03, "#A8C8FF"),
    ("五车二", 73.952, 45.998, 0.08, "#FFD700"),
    ("参宿七", 78.634, -8.202, 0.13, "#A8C8FF"),
    ("南河三", 114.825, 5.225, 0.34, "#FFD700"),
    ("参宿四", 88.793, 7.407, 0.45, "#FF6B6B"),
    ("水委一", 24.428, -57.237, 0.46, "#A8C8FF"),
    ("牛郎星", 297.696, 8.868, 0.76, "#FFD700"),
    ("毕宿五", 68.980, 16.509, 0.87, "#FF6B6B"),
    ("角宿一", 201.298, -11.161, 0.98, "#A8C8FF"),
    ("心宿二", 247.352, -26.432, 1.06, "#FF6B6B"),
    ("北河三", 116.329, 28.026, 1.16, "#FFB347"),
    ("北落师门", 344.412, -29.622, 1.17, "#FFD700"),
    ("天津四", 310.358, 45.290, 1.25, "#A8C8FF"),
    ("轩辕十四", 152.093, 11.967, 1.36, "#A8C8FF"),
    ("土司空", 9.888, -17.987, 1.36, "#FFD700"),
    ("马腹一", 210.956, -60.373, 1.33, "#A8C8FF"),
    ("十字架二", 187.791, -63.099, 1.25, "#FFD700"),
    ("尾宿八", 264.330, -42.998, 1.50, "#FF6B6B"),
    ("候", 319.645, 62.585, 2.05, "#FFB347"),
    ("北斗一", 165.932, 61.751, 1.76, "#FFD700"),
    ("北斗二", 165.458, 56.382, 2.37, "#FFD700"),
    ("北斗三", 178.458, 53.695, 2.45, "#FFD700"),
    ("北斗四", 183.857, 57.033, 3.32, "#FFD700"),
    ("北斗五", 193.507, 55.960, 1.79, "#FFB347"),
    ("北斗六", 200.981, 54.925, 2.27, "#FFB347"),
    ("北斗七", 206.885, 49.314, 1.86, "#FFB347"),
    ("辇道增七", 304.268, 27.957, 3.05, "#FFD700"),
    ("渐台二", 283.816, 36.804, 3.52, "#A8C8FF"),
    ("天大将军", 46.535, 29.341, 4.20, "#FFD700"),
    ("阁道三", 347.987, 59.011, 2.95, "#A8C8FF"),
    ("天枢增", 180.0, 60.0, 6.20, "#A8C8FF"),
    ("玉衡次", 195.0, 55.0, 6.50, "#FFB347"),
    ("开阳伴", 200.0, 58.0, 6.80, "#FFD700"),
    ("北极增一", 30.0, 88.0, 7.10, "#A8C8FF"),
    ("织女伴", 282.0, 39.0, 7.50, "#A8C8FF"),
    ("天琴增一", 285.0, 37.0, 8.00, "#A8C8FF"),
    ("天鹅增一", 312.0, 42.0, 8.20, "#FFB347"),
    ("天鹅增二", 308.0, 44.0, 8.80, "#FFD700"),
    ("天鹰增一", 299.0, 6.0, 9.00, "#FFD700"),
    ("天鹰增二", 295.0, 10.0, 9.50, "#A8C8FF"),
    ("宝瓶增一", 330.0, -10.0, 10.00, "#A8C8FF"),
    ("宝瓶增二", 335.0, -8.0, 10.50, "#FFB347"),
    ("双鱼增一", 350.0, 5.0, 11.00, "#A8C8FF"),
    ("双鱼增二", 355.0, 8.0, 11.50, "#FFD700"),
    ("仙女增一", 15.0, 35.0, 12.00, "#A8C8FF"),
]

DEVICE_CONFIGS = [
    {"name": "肉眼", "icon": "👁", "mag_limit": 5.5, "desc": "裸眼观测"},
    {"name": "双筒望远镜", "icon": "🔭", "mag_limit": 9.0, "desc": "7×50 标准双筒"},
    {"name": "小型望远镜", "icon": "🔬", "mag_limit": 12.0, "desc": "口径 80mm 折射"},
    {"name": "大型望远镜", "icon": "🛸", "mag_limit": 99.0, "desc": "口径 200mm 以上"},
    {"name": "相机", "icon": "📷", "mag_limit": 99.0, "desc": "摄影器材模拟", "is_camera": True},
]

DATA_DIR = Path(__file__).parent.parent.parent / "data"
ROOT_DIR = Path(__file__).parent.parent.parent
DSO_CATALOG = []

def _load_dso():
    global DSO_CATALOG
    if DSO_CATALOG:
        return
    path = DATA_DIR / "dso_catalog.json"
    if path.exists():
        try:
            DSO_CATALOG = json.loads(path.read_text(encoding="utf-8"))
            return
        except Exception:
            pass

def dso_magnitude(obj):
    return obj.get("mag", 99)

def dso_bortle_visible(obj, user_bortle):
    req = obj.get("bortle", 9)
    if user_bortle <= req:
        return "✅ 可见", "#4CAF50"
    elif user_bortle <= req + 2:
        return "⚠️ 勉强", "#FFA726"
    else:
        return "❌ 不可见", "#EF5350"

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
        dt = datetime.now()
    results = []
    for obj in DSO_CATALOG:
        mag = obj.get("mag", 99)
        if mag > mag_limit:
            continue
        ra = obj.get("ra", 0)
        dec = obj.get("dec", 0)
        lst = sky._approx_lst(dt)
        ha = lst - ra / 15.0
        ha = ha % 24
        if ha > 12: ha -= 24
        ha_deg = ha * 15
        lat_r = math.radians(config.latitude)
        dec_r = math.radians(dec)
        ha_r = math.radians(ha_deg)
        alt = math.asin(math.sin(lat_r) * math.sin(dec_r) + math.cos(lat_r) * math.cos(dec_r) * math.cos(ha_r))
        alt_deg = math.degrees(alt)
        if alt_deg < min_alt:
            continue
        bortle_req = obj.get("bortle", 9)
        visible = user_bortle <= bortle_req
        results.append({
            "id": obj.get("id", ""),
            "name": obj.get("name", "未知天体"),
            "type": obj.get("type", ""),
            "mag": mag,
            "altitude": round(alt_deg, 1),
            "visible": visible,
            "size": obj.get("size", 0),
            "dist_ly": obj.get("dist_ly", 0),
        })
    return sorted(results, key=lambda x: (-x["visible"], x["mag"]))

PLANET_DATA = [
    ("水星", "#B5B5B5"), ("金星", "#FFD700"), ("火星", "#FF6B6B"),
    ("木星", "#D4A574"), ("土星", "#E8D5A3"), ("天王星", "#7EC8E3"),
    ("海王星", "#4A90D9"),
]

MOON_PHASES = [
    (0.0,   0.125, "🌑", "新月"),
    (0.125, 0.25,  "🌒", "蛾眉月"),
    (0.25,  0.375, "🌓", "上弦月"),
    (0.375, 0.5,   "🌔", "盈凸月"),
    (0.5,   0.625, "🌕", "满月"),
    (0.625, 0.75,  "🌖", "亏凸月"),
    (0.75,  0.875, "🌗", "下弦月"),
    (0.875, 1.0,   "🌘", "残月"),
]

EVENTS_2026 = [
    ("2026-01-03", "象限仪座流星雨极大", "流星雨"),
    ("2026-03-20", "春分", "节气"),
    ("2026-04-22", "天琴座流星雨极大", "流星雨"),
    ("2026-05-06", "宝瓶座η流星雨极大", "流星雨"),
    ("2026-06-21", "夏至", "节气"),
    ("2026-07-28", "宝瓶座δ流星雨极大", "流星雨"),
    ("2026-08-12", "英仙座流星雨极大", "流星雨"),
    ("2026-09-07", "土星冲日", "行星动态"),
    ("2026-09-23", "秋分", "节气"),
    ("2026-10-08", "天龙座流星雨极大", "流星雨"),
    ("2026-10-21", "猎户座流星雨极大", "流星雨"),
    ("2026-11-17", "狮子座流星雨极大", "流星雨"),
    ("2026-12-14", "双子座流星雨极大", "流星雨"),
    ("2026-12-22", "冬至", "节气"),
]

CONSTELLATION_LINES = {
    "猎户座": [
        (88.793, 7.407, 78.634, -8.202),
        (88.793, 7.407, 83.822, -5.391),
        (78.634, -8.202, 83.822, -5.391),
        (83.822, -5.391, 86.939, -9.670),
        (83.822, -5.391, 85.190, -1.943),
    ],
    "大熊座": [
        (165.932, 61.751, 165.458, 56.382),
        (165.458, 56.382, 178.458, 53.695),
        (178.458, 53.695, 183.857, 57.033),
        (183.857, 57.033, 193.507, 55.960),
        (193.507, 55.960, 200.981, 54.925),
        (200.981, 54.925, 206.885, 49.314),
        (206.885, 49.314, 165.932, 61.751),
    ],
    "天鹅座": [
        (310.358, 45.290, 313.192, 40.934),
        (313.192, 40.934, 305.557, 40.257),
        (305.557, 40.257, 295.302, 45.592),
        (295.302, 45.592, 310.358, 45.290),
    ],
    "天琴座": [
        (279.235, 38.784, 281.414, 39.642),
        (281.414, 39.642, 283.816, 36.804),
        (283.816, 36.804, 277.848, 36.014),
        (277.848, 36.014, 279.235, 38.784),
    ],
    "天蝎座": [
        (247.352, -26.432, 244.979, -26.468),
        (244.979, -26.468, 240.357, -22.622),
        (240.357, -22.622, 238.786, -26.621),
        (238.786, -26.621, 242.005, -23.281),
    ],
    "狮子座": [
        (152.093, 11.967, 153.670, 11.454),
        (153.670, 11.454, 154.993, 15.427),
        (154.993, 15.427, 151.375, 15.590),
        (151.375, 15.590, 152.093, 11.967),
    ],
}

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


class SkyCalculator:
    def __init__(self):
        self._ts = None
        self._eph = None
        self._planets = {}
        self._earth = None
        self._observer = None
        self._loaded = False
        self._tried_load = False

    def _ensure_loaded(self):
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
        """Return a local de421.bsp path, copying a bundled copy if needed (offline-safe)."""
        skyfield_dir = Path.home() / ".startrail" / "skyfield"
        skyfield_dir.mkdir(parents=True, exist_ok=True)
        bsp_path = skyfield_dir / "de421.bsp"
        if not bsp_path.exists():
            with _BSP_COPY_LOCK:
                if not bsp_path.exists():  # 双检：持锁后再确认，避免两线程并发拷贝
                    for cand in (ROOT_DIR / "de421.bsp", DATA_DIR / "de421.bsp"):
                        if cand.exists():
                            try:
                                import shutil
                                tmp = bsp_path.parent / f"{bsp_path.stem}.bsp.tmp.{os.getpid()}"
                                shutil.copyfile(str(cand), str(tmp))
                                os.replace(str(tmp), str(bsp_path))  # 原子改名，避免写坏半截文件
                            except Exception as e:
                                logger.warning("星历拷贝失败，回退到包内文件: %s", e)
                                bsp_path = cand
                            break
        return str(bsp_path)

    def _to_utc(self, dt):
        """Convert a datetime (naive local OR timezone-aware) to an aware UTC datetime.

        A naive ``datetime`` is interpreted by ``datetime.timestamp()`` as being in
        the *system local* timezone, which already yields the correct POSIX instant.
        Do NOT add the UTC offset a second time, or every skyfield position ends up
        shifted by the local offset (e.g. +8h in China) — a silent, global error.
        """
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc)
        return datetime.fromtimestamp(dt.timestamp(), tz=timezone.utc)

    def _utc_tuple(self, dt):
        """Convert datetime to a UTC (y,m,d,h,m,s) tuple for skyfield."""
        utc = self._to_utc(dt)
        return utc.year, utc.month, utc.day, utc.hour, utc.minute, utc.second + utc.microsecond / 1e6

    def get_planet_positions(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        results = []
        if self._ensure_loaded():
            utc_args = self._utc_tuple(dt)
            t = self._ts.utc(*utc_args)
            obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
            for idx, (name, color) in enumerate(PLANET_DATA):
                key = name
                try:
                    astro = obs.at(t).observe(self._planets[key])
                    app = astro.apparent()
                    alt, az, _ = app.altaz()
                    ra, dec, _ = app.radec()
                    dist = app.distance().au
                    if alt.degrees > -5:
                        results.append({
                            "name": name, "color": color, "altitude": alt.degrees,
                            "azimuth": az.degrees, "ra": ra.hours, "dec": dec.degrees,
                            "distance_au": dist, "magnitude": self._calc_mag(name)
                        })
                except Exception:
                    continue
        else:
            for name, color in PLANET_DATA:
                h = hash((name, dt.year, dt.month, dt.day))
                alt = (h % 60) + 10 if h % 3 != 0 else -10
                if alt > -5:
                    results.append({
                        "name": name, "color": color, "altitude": alt,
                        "azimuth": (h % 360), "ra": (h % 24),
                        "dec": (h % 90) - 45,                         "distance_au": 1.0,
                        "magnitude": self._calc_mag(name),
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
            dt = datetime.now()
        dt_utc = self._to_utc(dt)
        diff = (dt_utc - self._KNOWN_NEW).total_seconds() / 86400.0
        lunation = diff / self._SYNODIC
        phase = lunation % 1.0
        for lo, hi, icon, name in MOON_PHASES:
            if lo <= phase < hi:
                illumination = (1 - math.cos(2 * math.pi * phase)) / 2
                return {"phase": phase, "name": name, "icon": icon, "illumination": f"{illumination:.0%}"}
        return {"phase": 0, "name": "新月", "icon": "🌑", "illumination": "0%"}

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

    def get_sun_position(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        pos = self._altaz_for("sun", dt)
        if pos:
            return pos
        lst = self._approx_lst(dt)
        days_since_equinox = dt.timetuple().tm_yday - 81
        sun_lon = days_since_equinox * 0.9856
        eps_r = math.radians(23.44)
        ra_sun = math.degrees(math.atan2(math.sin(math.radians(sun_lon)) * math.cos(eps_r), math.cos(math.radians(sun_lon)))) + 180
        ha = lst - ra_sun / 15.0
        ha = ha % 24
        if ha > 12:
            ha -= 24
        ha_deg = ha * 15
        dec_sun = 23.44 * math.sin(math.radians(360 / 365 * (dt.timetuple().tm_yday - 81)))
        lat_r = math.radians(config.latitude)
        dec_r = math.radians(dec_sun)
        ha_r = math.radians(ha_deg)
        alt = math.asin(math.sin(lat_r) * math.sin(dec_r) + math.cos(lat_r) * math.cos(dec_r) * math.cos(ha_r))
        az = math.atan2(-math.sin(ha_r), math.tan(dec_r) * math.cos(lat_r) - math.sin(lat_r) * math.cos(ha_r))
        return {"altitude": math.degrees(alt), "azimuth": math.degrees(az), "ra": ra_sun / 15, "dec": dec_sun}

    def get_moon_position(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        pos = self._altaz_for("moon", dt)
        if pos:
            pos["phase"] = self.get_moon_phase(dt)
            return pos
        phase_data = self.get_moon_phase(dt)
        p = phase_data["phase"]
        days_since_equinox = dt.timetuple().tm_yday - 81
        sun_lon = days_since_equinox * 0.9856
        moon_lon = (sun_lon + p * 360.0) % 360.0
        eps_r = math.radians(23.44)
        ra_moon_h = (math.degrees(math.atan2(
            math.sin(math.radians(moon_lon)) * math.cos(eps_r),
            math.cos(math.radians(moon_lon)))) % 360) / 15.0
        lst = self._approx_lst(dt)
        ha = lst - ra_moon_h
        ha = ha % 24
        if ha > 12:
            ha -= 24
        ha_deg = ha * 15
        dec_moon = 23.44 * math.sin(math.radians(moon_lon))
        lat_r = math.radians(config.latitude)
        dec_r = math.radians(dec_moon)
        ha_r = math.radians(ha_deg)
        alt = math.asin(math.sin(lat_r) * math.sin(dec_r) + math.cos(lat_r) * math.cos(dec_r) * math.cos(ha_r))
        az = math.atan2(-math.sin(ha_r), math.tan(dec_r) * math.cos(lat_r) - math.sin(lat_r) * math.cos(ha_r))
        return {"altitude": math.degrees(alt), "azimuth": math.degrees(az), "ra": ra_moon_h, "dec": dec_moon, "phase": phase_data}

    def get_upcoming_events(self, days=30):
        today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        end = today + timedelta(days=days)
        events = []
        for e in self.get_all_events():
            try:
                d = datetime.strptime(e["date"], "%Y-%m-%d")
            except ValueError:
                continue
            if today <= d <= end:
                events.append(e)
        return sorted(events, key=lambda x: x["date"])

    _SYNODIC = 29.530588853  # 朔望月（天）
    _KNOWN_NEW = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)  # 已知新月参考点（UTC 时刻）

    def get_moon_phase_events(self, year):
        """指定年份的满月/新月事件（轻量算术，主线程可算，按年缓存）。"""
        if not hasattr(self, "_moon_event_cache"):
            self._moon_event_cache = {}
        if year in self._moon_event_cache:
            return self._moon_event_cache[year]
        events = []
        try:
            start = self._to_utc(datetime(year, 1, 1))
            end = self._to_utc(datetime(year + 1, 1, 1))
            # 从参考新月推进到该年之前最近的一次新月
            n = math.floor((start - self._KNOWN_NEW).total_seconds()
                           / 86400.0 / self._SYNODIC)
            t = self._KNOWN_NEW + timedelta(days=n * self._SYNODIC)
            while t < end + timedelta(days=self._SYNODIC):
                new_moon = t
                full_moon = t + timedelta(days=self._SYNODIC / 2)
                if start <= new_moon < end:
                    events.append({
                        "date": new_moon.strftime("%Y-%m-%d"),
                        "title": "🌑 新月", "type": "月相",
                        "detail": f"朔 {new_moon.strftime('%H:%M')} 前后 · 无月光干扰，"
                                  f"深空天体与银河观测最佳窗口",
                    })
                if start <= full_moon < end:
                    events.append({
                        "date": full_moon.strftime("%Y-%m-%d"),
                        "title": "🌕 满月", "type": "月相",
                        "detail": f"望 {full_moon.strftime('%H:%M')} 前后 · 整夜可见，"
                                  f"适合观月摄月；月光强不宜深空观测",
                    })
                t += timedelta(days=self._SYNODIC)
        except Exception:
            events = []
        self._moon_event_cache[year] = events
        return events

    def get_all_events(self):
        events = [{"date": d, "title": t, "type": e,
                   "detail": _enrich_static_event(t, e, d)} for d, t, e in EVENTS_2026]
        events.extend(self.get_cached_eclipses())
        y = datetime.now().year
        events.extend(self.get_moon_phase_events(y))
        events.extend(self.get_moon_phase_events(y + 1))
        # 去重（静态表将来若含食事件，动态计算优先）
        seen = set()
        out = []
        for e in sorted(events, key=lambda x: x["date"]):
            key = (e["date"], e["type"])
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
        return out

    # ── 日/月食预报（专业功能C） ──
    _R_SUN_KM = 696000.0
    _R_MOON_KM = 1737.4
    _R_EARTH_KM = 6371.0
    _R_EARTH_EQ_KM = 6378.137

    def get_cached_eclipses(self):
        """仅返回已计算完成的食事件（主线程安全，不触发重计算）。"""
        out = []
        for evs in getattr(self, "_eclipse_cache", {}).values():
            out.extend(evs)
        return out

    def compute_eclipses(self, year):
        """计算指定年份的日/月食（重计算，务必在后台线程调用）。结果缓存。"""
        if not hasattr(self, "_eclipse_cache"):
            self._eclipse_cache = {}
        if year in self._eclipse_cache:
            return self._eclipse_cache[year]
        events = []
        try:
            if self._ensure_loaded() and _np is not None:
                events = self._compute_lunar_eclipses(year) + self._compute_solar_eclipses(year)
        except Exception:
            events = []
        self._eclipse_cache[year] = events
        return events

    def _compute_lunar_eclipses(self, year):
        from skyfield import eclipselib
        t0 = self._ts.utc(year, 1, 1)
        t1 = self._ts.utc(year + 1, 1, 1)
        times, kinds, details = eclipselib.lunar_eclipses(t0, t1, self._eph)
        kind_cn = {0: "半影月食", 1: "月偏食", 2: "月全食"}
        events = []
        for i, (ti, ki) in enumerate(zip(times, kinds)):
            local_dt = ti.utc_datetime().astimezone()
            # 本影食分：(本影半径 + 月半径 - 最近距离) / 月直径
            mag = None
            try:
                u_r = details["umbra_radius_radians"][i]
                m_r = details["moon_radius_radians"][i]
                closest = details["closest_approach_radians"][i]
                mag = round(float((u_r + m_r - closest) / (2 * m_r)), 2)
            except Exception:
                pass
            # 本地可见性：食甚时月球是否在地平线上
            visible = False
            try:
                obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
                alt, _, _ = obs.at(ti).observe(self._planets["moon"]).apparent().altaz()
                visible = alt.degrees > 0
            except Exception:
                pass
            title = kind_cn.get(int(ki), "月食")
            detail = f"食甚 {local_dt.strftime('%H:%M')} 本地时"
            if mag is not None and int(ki) != 0:
                detail += f" · 食分 {mag}"
            detail += " · " + ("本地可见 🌕" if visible else "本地不可见")
            events.append({
                "date": local_dt.strftime("%Y-%m-%d"),
                "title": title,
                "type": "月食",
                "detail": detail,
                "visible_local": visible,
                "path": None,
            })
        return events

    def _compute_solar_eclipses(self, year):
        """日食：日月地心角距极小值 + 影轴几何（gamma 判据），中心食附路径。"""
        from skyfield.searchlib import find_minima
        t0 = self._ts.utc(year, 1, 1)
        t1 = self._ts.utc(year + 1, 1, 1)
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
            if gamma < 0.9972:
                kind = "日全食" if l_umbra >= (d_me - self._R_EARTH_KM) else "日环食"
            elif gamma < 1.55:
                kind = "日偏食"
            if kind is None:
                continue
            local_dt = ti.utc_datetime().astimezone()
            path = self._solar_path(ti) if kind in ("日全食", "日环食") else None
            visible, local_mag = self._solar_local_visibility(ti)
            detail = f"食甚 {local_dt.strftime('%H:%M')} 本地时 · γ={float(gamma):.2f}"
            if visible:
                detail += f" · 本地可见偏食(食分{local_mag:.2f}) 🌗"
            else:
                detail += " · 本地不可见"
            if path:
                p0, pm, p1 = path[0], path[len(path) // 2], path[-1]
                detail += f" · 中心线 {self._fmt_latlon(p0)}→{self._fmt_latlon(pm)}→{self._fmt_latlon(p1)}"
            events.append({
                "date": local_dt.strftime("%Y-%m-%d"),
                "title": kind,
                "type": "日食",
                "detail": detail,
                "visible_local": visible,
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

    def _solar_local_visibility(self, t_max):
        """观测点本地日食可见性：±3h 内日月视距离是否小于视半径之和。"""
        try:
            obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
            best_mag = 0.0
            visible = False
            for dt_min in range(-180, 181, 10):
                tt = self._ts.tt_jd(t_max.tt + dt_min / 1440.0)
                a = obs.at(tt)
                s = a.observe(self._planets["sun"]).apparent()
                m = a.observe(self._planets["moon"]).apparent()
                alt_s, _, dist_s = s.altaz()
                if alt_s.degrees <= 0:
                    continue
                sep = s.separation_from(m).radians
                _, _, dist_m = m.altaz()
                rs = self._R_SUN_KM / (dist_s.km or 1)
                rm = self._R_MOON_KM / (dist_m.km or 1)
                if sep < rs + rm:
                    visible = True
                    mag = (rs + rm - sep) / (2 * rs)
                    best_mag = max(best_mag, float(mag))
            return visible, best_mag
        except Exception:
            return False, 0.0

    @staticmethod
    def _fmt_latlon(p):
        lat, lon = p
        return f"{abs(lat):.0f}°{'N' if lat >= 0 else 'S'},{abs(lon):.0f}°{'E' if lon >= 0 else 'W'}"

    def get_bright_stars_altaz(self, dt: Optional[datetime] = None, mag_limit: float = 99.0):
        if dt is None:
            dt = datetime.now()
        results = []
        stars_to_show = [s for s in BRIGHT_STARS if s[3] <= mag_limit]
        if self._ensure_loaded():
            t = self._ts.utc(*self._utc_tuple(dt))
            obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
            for name, ra, dec, mag, color in stars_to_show:
                try:
                    star = _sf_Star(ra_hours=ra / 15.0, dec_degrees=dec)
                    astro = obs.at(t).observe(star)
                    app = astro.apparent()
                    alt, az, _ = app.altaz()
                    if alt.degrees > 0:
                        results.append({
                            "name": name, "ra": ra, "dec": dec, "mag": mag,
                            "color": color, "altitude": alt.degrees, "azimuth": az.degrees
                        })
                except Exception:
                    continue
        else:
            for name, ra_deg, dec, mag, color in stars_to_show:
                lst_hours = self._approx_lst(dt)
                ra_hours = ra_deg / 15.0
                ha = lst_hours - ra_hours
                ha = ha % 24
                if ha > 12:
                    ha -= 24
                ha_deg = ha * 15
                dec_rad = math.radians(dec)
                lat_rad = math.radians(config.latitude)
                ha_rad = math.radians(ha_deg)
                alt = math.asin(
                    math.sin(lat_rad) * math.sin(dec_rad) +
                    math.cos(lat_rad) * math.cos(dec_rad) * math.cos(ha_rad)
                )
                alt_deg = math.degrees(alt)
                if alt_deg > 0:
                    az = math.atan2(
                        -math.sin(ha_rad),
                        math.tan(dec_rad) * math.cos(lat_rad) - math.sin(lat_rad) * math.cos(ha_rad)
                    )
                    results.append({
                        "name": name, "ra": ra_deg, "dec": dec, "mag": mag,
                        "color": color, "altitude": alt_deg, "azimuth": math.degrees(az)
                    })
        return sorted(results, key=lambda x: x.get("mag", 99))[:60]

    def _approx_lst(self, dt):
        from app.config import config
        jd = self._julian_day(dt)
        gst = 280.46061837 + 360.98564736629 * (jd - 2451545.0)
        gst = gst % 360
        lst = gst + config.longitude
        return (lst / 15) % 24

    def _local_day_window(self, dt):
        """Return skyfield times spanning the *local* calendar day [00:00, 24:00).

        Using the UTC date components of ``dt`` is wrong near local midnight
        (the UTC date can differ by a day, dropping the day's sunrise/sunset
        from the search window). Convert the local midnight to UTC instead.
        """
        local_midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        start_utc = self._to_utc(local_midnight)
        t0 = self._ts.from_datetime(start_utc)
        t1 = self._ts.from_datetime(start_utc + timedelta(days=1))
        return t0, t1

    @staticmethod
    def _julian_day(dt):
        if dt.tzinfo is not None:
            utc = dt.astimezone(timezone.utc)
        else:
            utc = datetime.fromtimestamp(dt.timestamp(), tz=timezone.utc)
        y, m, d = utc.year, utc.month, utc.day
        if m <= 2:
            y -= 1; m += 12
        a = y // 100
        b = 2 - a + a // 4
        jd = int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + d + b - 1524.5
        h = utc.hour + utc.minute / 60 + utc.second / 3600 + utc.microsecond / 3600000000
        return jd + h / 24

    def get_sun_times(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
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
                    dt_local = t.astimezone()
                    h = dt_local.hour + dt_local.minute / 60
                    if e == 1:
                        sunrise = h
                    else:
                        sunset = h
                if sunrise is not None and sunset is not None:
                    sr_h, sr_m = int(sunrise), int((sunrise % 1) * 60)
                    ss_h, ss_m = int(sunset), int((sunset % 1) * 60)
                    return {
                        "sunrise": f"{sr_h:02d}:{sr_m:02d}",
                        "sunset": f"{ss_h:02d}:{ss_m:02d}",
                    }
                else:
                    # 极区（极昼/极夜）无日出日落事件：返回折叠窗口，
                    # 避免向下落到解析公式谎报 06:00/18:00，也方便 get_best_window 判为"差"。
                    return {"sunrise": "12:00", "sunset": "12:00"}
            except Exception:
                pass

        lat_rad = math.radians(lat)
        decl = 23.44 * math.sin(math.radians(360 / 365 * (dt.timetuple().tm_yday - 81)))
        decl_rad = math.radians(decl)
        cos_ha = -math.tan(lat_rad) * math.tan(decl_rad)
        if -1 <= cos_ha <= 1:
            ha = math.degrees(math.acos(cos_ha))
            day_len = ha / 15 * 2
            noon = 12.0
            sunrise_h = noon - day_len / 2
            sunset_h = noon + day_len / 2
        else:
            # 极区：太阳全天在地平线上（极昼）或下（极夜），无真实的日出/日落时刻。
            # 返回折叠窗口（与 skyfield 分支一致），绝不谎报 06:00/18:00。
            return {"sunrise": "12:00", "sunset": "12:00"}

        sr_h, sr_m = int(sunrise_h), int((sunrise_h % 1) * 60)
        ss_h, ss_m = int(sunset_h), int((sunset_h % 1) * 60)
        return {"sunrise": f"{sr_h:02d}:{sr_m:02d}", "sunset": f"{ss_h:02d}:{ss_m:02d}"}

    def get_moon_times(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        lat, lon = config.latitude, config.longitude
        moon = self.get_moon_phase(dt)

        if self._ensure_loaded():
            try:
                from skyfield import almanac
                location = _sf_wgs84.latlon(lat, lon)
                t0, t1 = self._local_day_window(dt)
                f = almanac.risings_and_settings(self._eph, self._planets["moon"], location)
                times, events = almanac.find_discrete(t0, t1, f)
                moonrise = moonset = None
                for t, e in zip(times, events):
                    dt_local = t.astimezone()
                    h = dt_local.hour + dt_local.minute / 60
                    if e == 1:
                        moonrise = h
                    else:
                        moonset = h
                if moonrise is not None and moonset is not None:
                    mr_h, mr_m = int(moonrise), int((moonrise % 1) * 60)
                    ms_h, ms_m = int(moonset), int((moonset % 1) * 60)
                    return {
                        "moonrise": f"{mr_h:02d}:{mr_m:02d}",
                        "moonset": f"{ms_h:02d}:{ms_m:02d}",
                        "moon_phase": moon,
                    }
            except Exception:
                pass

        phase = moon["phase"]
        mr_h = 6 + phase * 24
        ms_h = (mr_h + 12) % 24
        mr_hh, mr_mm = int(mr_h), int((mr_h % 1) * 60)
        ms_hh, ms_mm = int(ms_h), int((ms_h % 1) * 60)
        return {
            "moonrise": f"{mr_hh:02d}:{mr_mm:02d}",
            "moonset": f"{ms_hh:02d}:{ms_mm:02d}",
            "moon_phase": moon,
        }

    @staticmethod
    def get_jd(dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        return round(SkyCalculator._julian_day(dt), 5)

    @staticmethod
    def get_mjd(dt: Optional[datetime] = None):
        return round(SkyCalculator.get_jd(dt) - 2400000.5, 5)

    @staticmethod
    def airmass(altitude_deg):
        if altitude_deg <= 0:
            return None
        alt_rad = math.radians(altitude_deg)
        return round(1.0 / math.sin(alt_rad), 2)

    def get_best_window(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        sun = self.get_sun_times(dt)
        moon = self.get_moon_times(dt)
        moon_phase = self.get_moon_phase(dt)

        # 日落 / 日出时刻（字符串如 "17:19" / "06:40"），含分钟
        sh, sm = map(int, sun.get("sunset", "0:0").split(":"))    # 日落 时:分
        rh, rm = map(int, sun.get("sunrise", "6:0").split(":"))   # 日出 时:分

        # 以"从当日 0 点起的小时数"表示，日落用完整分钟，避免窗口漂移
        sunset_abs = sh + sm / 60.0
        sunrise_abs = rh + rm / 60.0

        # 观测窗口从日落后约 1.5h（天文昏影结束）开始
        window_start = sunset_abs + 1.5

        # 窗口结束钳到次日日出前约 1.5h（天文晨光开始前）；日出取"下一个"出现时刻
        sunrise_next = sunrise_abs if sunrise_abs > sunset_abs else sunrise_abs + 24
        window_end = sunrise_next - 1.5

        mp = moon_phase.get("phase", 0)
        # moon_darkness: 0=满月(最亮) 1=新月(最暗)
        moon_darkness = abs(mp - 0.5) * 2

        # 防止窗口倒挂（如高纬度夏季极昼），避免崩溃
        if window_start >= window_end:
            window_start = window_end
            duration = 0.0
            quality = "差"
        else:
            duration = window_end - window_start
            quality = "优" if duration > 5 else "良" if duration > 2 else "差"

        def _fmt(t):
            # 时刻恒在 0-24 内（次日日出经 +24 后再回绕），保证不出现 "28:30" 这类非法值
            t %= 24
            hh = int(t)
            mm = int(round((t - hh) * 60)) % 60
            return f"{hh:02d}:{mm:02d}"

        start_str = _fmt(window_start)
        end_str = _fmt(window_end)

        return {
            "start": start_str,
            "end": end_str,
            "duration_hours": round(duration, 1),
            "quality": quality,
            "moon_factor": round(moon_darkness, 2),
        }

    def get_dso_visibility(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        results = []
        _load_dso()
        for obj in DSO_CATALOG:
            ra = obj.get("ra", 0)
            dec = obj.get("dec", 0)
            lst = self._approx_lst(dt)
            ha = lst - ra / 15.0
            ha = ha % 24
            if ha > 12: ha -= 24
            ha_deg = ha * 15
            lat_r = math.radians(config.latitude)
            dec_r = math.radians(dec)
            ha_r = math.radians(ha_deg)
            alt = math.asin(math.sin(lat_r) * math.sin(dec_r) + math.cos(lat_r) * math.cos(dec_r) * math.cos(ha_r))
            alt_deg = math.degrees(alt)
            midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
            lst_mid = self._approx_lst(midnight)
            transit_h = (ra / 15.0 - lst_mid) % 24
            # 标准天文方位角（自正北起算，向东为正）。atan2 形式给出的结果是
            # "自南起算"（子午圈天体为 0°），需 +180 转为与太阳/行星/月亮一致的自北方位，
            # 否则全部 DSO 在星图上的方位会偏 180°（已用 skyfield 真值比对确认）。
            az_deg = (math.degrees(
                math.atan2(math.sin(ha_r),
                           math.cos(ha_r) * math.sin(lat_r) - math.tan(dec_r) * math.cos(lat_r))
            ) + 180.0) % 360.0
            results.append({
                "id": obj.get("id", ""),
                "name": obj.get("name", ""),
                "type": obj.get("type", ""),
                "mag": obj.get("mag", 99),
                "size": obj.get("size", 0),
                "dist_ly": obj.get("dist_ly", 0),
                "bortle": obj.get("bortle", 9),
                "visible": alt_deg > 0,
                "altitude": round(alt_deg, 1),
                "azimuth": round(az_deg, 1),
                "transit_hour": round(transit_h, 1),
            })
        return sorted(results, key=lambda x: -x["altitude"])

    # =========================================================================
    # 小行星 / 彗星星历（开普勒传播，离线计算地平坐标）
    # =========================================================================
    _MINOR_BODIES = []
    _MINOR_LOADED = False
    GM_SUN = 0.0002959122082855911  # 太阳引力常数 AU^3 / day^2

    def _load_minor_bodies(self):
        if self._MINOR_LOADED:
            return
        self._MINOR_LOADED = True
        path = DATA_DIR / "minor_bodies.json"
        if path.exists():
            try:
                self._MINOR_BODIES = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                self._MINOR_BODIES = []

    @staticmethod
    def _kepler_solve(M, e):
        M = M % (2 * math.pi)
        if M < 0:
            M += 2 * math.pi
        E = M if e < 0.8 else math.pi
        for _ in range(60):
            f = E - e * math.sin(E) - M
            fp = 1 - e * math.cos(E)
            dE = f / fp
            E -= dE
            if abs(dE) < 1e-9:
                break
        return E

    def _minor_body_helio(self, a, e, inc, om, w, M):
        """返回小行星日心黄道直角坐标（AU，J2000 黄道）。"""
        E = self._kepler_solve(M, e)
        nu = 2 * math.atan2(math.sqrt(1 + e) * math.sin(E / 2),
                           math.sqrt(1 - e) * math.cos(E / 2))
        r = a * (1 - e * math.cos(E))
        xp = r * math.cos(nu)
        yp = r * math.sin(nu)
        i_r, om_r, w_r = math.radians(inc), math.radians(om), math.radians(w)
        coso, sino = math.cos(om_r), math.sin(om_r)
        cosi, sini = math.cos(i_r), math.sin(i_r)
        cosw, sinw = math.cos(w_r), math.sin(w_r)
        x = (cosw * coso - sinw * sino * cosi) * xp + (-sinw * coso - cosw * sino * cosi) * yp
        y = (cosw * sino + sinw * coso * cosi) * xp + (-sinw * sino + cosw * coso * cosi) * yp
        z = (sinw * sini) * xp + (cosw * sini) * yp
        return x, y, z

    def get_minor_bodies(self, dt: Optional[datetime] = None):
        """计算小行星 / 彗星当前地平坐标（与恒星一致的 alt/az 公式）。

        采用开普勒二体传播：由轨道根数算日心黄道坐标，减去地球日心坐标得地心坐标，
        旋转到赤道系后求赤经赤纬，再用与 get_bright_stars_altaz 相同的 alt/az 公式。
        位置为几何值（含量略低于 Skyfield 视位置，对星图绘制精度足够）。
        """
        if dt is None:
            dt = datetime.now()
        self._load_minor_bodies()
        if not self._MINOR_BODIES:
            return []
        results = []
        earth_helio_eq = None
        if self._ensure_loaded():
            try:
                t = self._ts.utc(*self._utc_tuple(dt))
                ep = self._eph["earth"].at(t).position.au
                sp = self._eph["sun"].at(t).position.au
                earth_helio_eq = ep - sp
            except Exception:
                earth_helio_eq = None
        eps = math.radians(23.4392911)
        ce, se = math.cos(eps), math.sin(eps)
        lat = math.radians(config.latitude)
        lst = self._approx_lst(dt)
        tjd = self._julian_day(dt)
        for b in self._MINOR_BODIES:
            try:
                # 核心轨道根数缺失时跳过该天体（避免 KeyError 崩溃），仅记日志
                a = b.get("a"); e = b.get("e"); inc = b.get("i")
                if a is None or e is None or inc is None:
                    logging.getLogger(__name__).warning(
                        "minor body %s 缺少轨道根数 a/e/i，已跳过", b.get("name", "?"))
                    continue
                a = float(a); e = float(e); inc = float(inc)
                om = float(b.get("om", 0.0)); w = float(b.get("w", 0.0))
                m0 = float(b.get("m0", 0.0)); epoch = float(b.get("epoch_jd", tjd))
                n = math.sqrt(self.GM_SUN / (a ** 3))  # rad/day
                M = math.radians(m0) + n * (tjd - epoch)
                x, y, z = self._minor_body_helio(a, e, inc, om, w, M)
                # 黄道 -> 赤道
                xq = x
                yq = y * ce - z * se
                zq = y * se + z * ce
                if earth_helio_eq is not None:
                    gx = xq - earth_helio_eq[0]
                    gy = yq - earth_helio_eq[1]
                    gz = zq - earth_helio_eq[2]
                else:
                    gx, gy, gz = xq, yq, zq
                ra = math.atan2(gy, gx)
                dec = math.atan2(gz, math.hypot(gx, gy))
                ra_h = ra * 12.0 / math.pi
                dec_d = math.degrees(dec)
                ha = lst - ra_h
                ha = (ha + 12) % 24 - 12
                ha_d = ha * 15
                ha_r = math.radians(ha_d)
                dec_r = math.radians(dec_d)
                alt = math.degrees(math.asin(
                    math.sin(lat) * math.sin(dec_r) +
                    math.cos(lat) * math.cos(dec_r) * math.cos(ha_r)))
                az = math.degrees(math.atan2(
                    -math.sin(ha_r),
                    math.tan(dec_r) * math.cos(lat) - math.sin(lat) * math.cos(ha_r)))
                results.append({
                    "name": b["name"], "type": b["type"],
                    "altitude": round(alt, 2), "azimuth": round((az + 360) % 360, 2),
                    "ra": round(ra_h, 4), "dec": round(dec_d, 4),
                    "mag": float(b.get("mag", 9.0)),
                    "color": b.get("color", "#C9A66B"),
                    "distance_au": round(math.sqrt(gx * gx + gy * gy + gz * gz), 3),
                    # 轨道根数：供详情面板展示本地轨道数据（维基缺失时仍有实质内容）
                    "a": round(a, 4), "e": round(e, 4), "i": round(inc, 3),
                    "om": round(om, 2), "w": round(w, 2),
                })
            except Exception:
                continue
        return sorted(results, key=lambda x: x.get("mag", 99))

    SATELLITE_CATALOG = [
        # (norad, 名称, 颜色, 是否主要, 典型视星等) —— 星等用于观测设备过滤
        (25544, "ISS (国际空间站)", "#FFFFFF", True, -1.8),
        (48274, "天宫空间站", "#FFD700", True, 1.5),
        (20580, "哈勃望远镜", "#6C8CFF", True, 3.0),
        (50463, "韦伯望远镜", "#B8860B", True, 25.0),   # L2 深空，地面不可见
        (44713, "哨兵6号", "#4CAF50", False, 6.5),
        (54222, "星链-1000", "#A8C8FF", False, 7.5),
        (54223, "星链-1001", "#A8C8FF", False, 7.5),
    ]

    _tle_cache = None
    _tle_cache_time = 0
    _tle_file = Path.home() / ".startrail" / "tle_cache.json"

    def _save_tle_local(self, data):
        try:
            self._tle_file.parent.mkdir(parents=True, exist_ok=True)
            self._tle_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _load_tle_local(self):
        try:
            if self._tle_file.exists():
                data = json.loads(self._tle_file.read_text(encoding="utf-8"))
                return {int(k): tuple(v) if isinstance(v, list) else v for k, v in data.items()}
        except Exception:
            pass
        return {}

    def _fetch_tle(self):
        now = datetime.now().timestamp()
        if self._tle_cache and (now - self._tle_cache_time) < 3600:
            return self._tle_cache

        local = self._load_tle_local()
        if local and not self._tle_cache:
            self._tle_cache = local
            self._tle_cache_time = now

        # Celestrak gp.php 的 CATNR 参数不支持逗号分隔多值，
        # 逐颗请求后合并（共 7 颗，开销可接受）
        tle_dict = {}
        for norad_id, _sname, _scolor, _spri, _smag in self.SATELLITE_CATALOG:
            url = f"https://celestrak.org/NORAD/elements/gp.php?CATNR={norad_id}&FORMAT=TLE"
            try:
                resp = get_session().get(url, timeout=10)
                if resp.status_code == 200:
                    lines = resp.text.strip().splitlines()
                    if (len(lines) >= 3
                            and lines[1].strip().startswith("1 ")
                            and lines[2].strip().startswith("2 ")):
                        name = lines[0].strip()
                        line1 = lines[1].strip()
                        line2 = lines[2].strip()
                        tle_dict[norad_id] = (name, line1, line2)
            except Exception:
                pass  # 单颗失败不影响其余卫星

        # 仅在确实拿到数据时才覆盖缓存和写盘，防止空结果污染好缓存
        if tle_dict:
            self._tle_cache = tle_dict
            self._tle_cache_time = now
            self._save_tle_local(tle_dict)
            return tle_dict

        return self._tle_cache or {}

    def get_satellite_positions(self, dt: Optional[datetime] = None):
        if dt is None:
            dt = datetime.now()
        self._ensure_loaded()  # 必须先初始化 skyfield（_ts/_earth），否则 _altaz 计算抛异常退回 synthetic
        tle_dict = self._fetch_tle()
        results = []

        lat_r = math.radians(config.latitude)
        lon_r = math.radians(config.longitude)

        for norad_id, sname, color, is_primary, smag in self.SATELLITE_CATALOG:
            tle = tle_dict.get(norad_id)
            if tle:
                try:
                    name, line1, line2 = tle
                    sat = _sf_EarthSatellite(line1, line2, name)
                    t = self._ts.utc(*self._utc_tuple(dt))
                    obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
                    diff = sat - obs
                    topo = diff.at(t)
                    alt, az, dist = topo.altaz()
                    ra, dec, _ = topo.radec()

                    traj = []
                    u = self._utc_tuple(dt)
                    dt_utc = datetime(u[0], u[1], u[2], u[3], u[4], int(u[5]), tzinfo=timezone.utc)
                    for minute in range(0, 31, 2):
                        ft = dt_utc + timedelta(minutes=minute)
                        t_future = self._ts.utc(ft.year, ft.month, ft.day, ft.hour, ft.minute, ft.second)
                        f_diff = sat - obs
                        f_topo = f_diff.at(t_future)
                        f_alt, f_az, _ = f_topo.altaz()
                        traj.append({"alt": f_alt.degrees, "az": f_az.degrees})

                    results.append({
                        "norad": norad_id,
                        "name": sname,
                        "color": color,
                        "is_primary": is_primary,
                        "mag": smag,
                        "altitude": alt.degrees,
                        "azimuth": az.degrees,
                        "ra": ra.hours,
                        "dec": dec.degrees,
                        "distance_km": round(dist.km, 0),
                        "trajectory": traj,
                    })
                    continue
                except Exception:
                    pass

            h = hash((norad_id, dt.minute // 5))
            alt = (h % 60) - 15
            results.append({
                "norad": norad_id,
                "name": sname,
                "color": color,
                "is_primary": is_primary,
                "mag": smag,
                "altitude": alt,
                "azimuth": h % 360,
                "ra": 0, "dec": 0,
                "distance_km": 500,
                "synthetic": True,
                "trajectory": [{"alt": alt + i * 0.5, "az": (h + i * 3) % 360} for i in range(31)],
            })

        return results

    def predict_satellite_passes(self, norad_id, dt: Optional[datetime] = None, duration_hours=24):
        if dt is None:
            dt = datetime.now()
        self._ensure_loaded()  # 同 get_satellite_positions：未初始化 skyfield 会抛异常退回失败
        tle_dict = self._fetch_tle()
        tle = tle_dict.get(norad_id)
        if not tle:
            return []

        try:
            name, line1, line2 = tle
            sat = _sf_EarthSatellite(line1, line2, name)
            obs = self._earth + _sf_wgs84.latlon(config.latitude, config.longitude)
            passes = []
            u = self._utc_tuple(dt)
            dt_utc = datetime(u[0], u[1], u[2], u[3], u[4], int(u[5]), tzinfo=timezone.utc)
            step = 2
            for minute_offset in range(0, duration_hours * 60, step):
                ft = dt_utc + timedelta(minutes=minute_offset)
                t_check = self._ts.utc(ft.year, ft.month, ft.day, ft.hour, ft.minute, ft.second)
                diff = sat - obs
                topo = diff.at(t_check)
                alt, _, _ = topo.altaz()
                passes.append((minute_offset, alt.degrees))

            events = []
            i = 1
            while i < len(passes) - 1:
                if passes[i - 1][1] < 10 and passes[i][1] >= 10:
                    start_min = passes[i][0]
                    peak_alt = -90
                    peak_min = start_min
                    for j in range(i, len(passes)):
                        if passes[j][1] > peak_alt:
                            peak_alt = passes[j][1]
                            peak_min = passes[j][0]
                        if passes[j][1] < 10 and j > i + 2:
                            end_min = passes[j][0]
                            dt_start = dt + timedelta(minutes=start_min)
                            dt_peak = dt + timedelta(minutes=peak_min)
                            dt_end = dt + timedelta(minutes=end_min)
                            events.append({
                                "start": dt_start.strftime("%H:%M"),
                                "peak": dt_peak.strftime("%H:%M"),
                                "end": dt_end.strftime("%H:%M"),
                                "max_alt": round(peak_alt, 1),
                                "duration_min": end_min - start_min,
                            })
                            i = j
                            break
                i += 1
            return sorted(events, key=lambda x: -x["max_alt"])[:5]
        except Exception:
            return []

    def get_constellation_lines(self):
        return CONSTELLATION_LINES

    def get_dso_list(self):
        _load_dso()
        return DSO_CATALOG

    def get_current_constellations(self):
        month = datetime.now().month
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
            dt = datetime.now()
        return (self._fetch_tle(), config.latitude, config.longitude,
                self._utc_tuple(dt))


_SATELLITE_CATALOG = [
    # (norad, 名称, 颜色, 是否主要, 典型视星等) —— 星等用于观测设备过滤
    (25544, "ISS (国际空间站)", "#FFFFFF", True, -1.8),
    (48274, "天宫空间站", "#FFD700", True, 1.5),
    (20580, "哈勃望远镜", "#6C8CFF", True, 3.0),
    (50463, "韦伯望远镜", "#B8860B", True, 25.0),   # L2 深空，地面不可见
    (44713, "哨兵6号", "#4CAF50", False, 6.5),
    (54222, "星链-1000", "#A8C8FF", False, 7.5),
    (54223, "星链-1001", "#A8C8FF", False, 7.5),
]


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
        bsp_path = SkyCalculator._locate_eph_path()
        eph = _sf_load(bsp_path)
        earth = eph["earth"]
        y, mo, d, h, mi, s = dt_tuple
        t = ts.utc(y, mo, d, h, mi, s)
        obs = earth + _sf_wgs84.latlon(lat, lon)
        dt_utc = datetime(y, mo, d, h, mi, int(s), tzinfo=timezone.utc)

        for norad_id, sname, color, is_primary, smag in _SATELLITE_CATALOG:
            tle = tle_dict.get(norad_id)
            if tle:
                try:
                    name, line1, line2 = tle
                    sat = _sf_EarthSatellite(line1, line2, name)
                    diff = sat - obs
                    topo = diff.at(t)
                    alt, az, dist = topo.altaz()
                    ra, dec, _ = topo.radec()
                    traj = []
                    for minute in range(0, 31, 2):
                        ft = dt_utc + timedelta(minutes=minute)
                        tf = ts.utc(ft.year, ft.month, ft.day, ft.hour, ft.minute, ft.second)
                        fd = sat - obs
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
            h = hash((norad_id, dt_tuple[4] // 5))
            alt = (h % 60) - 15
            results.append({
                "norad": norad_id, "name": sname, "color": color,
                "is_primary": is_primary, "mag": smag,
                "altitude": alt,
                "azimuth": h % 360, "ra": 0, "dec": 0,
                "distance_km": 500,
                "trajectory": [{"alt": alt + i * 0.5, "az": (h + i * 3) % 360} for i in range(31)],
            })
    except Exception:
        pass
    return results

def get_tonight_guide(dt=None):
    if dt is None:
        dt = datetime.now()
    lat, lon = config.latitude, config.longitude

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
            "brightness": -12.7, "description": desc,
            "detail": f"照明度 {moon['illumination']}，{mpn}是夜空中最明亮的天体。"
        })

    planets = sky.get_planet_positions(dt)
    planet_myths = {"金星":"维纳斯的化身","火星":"战神的象征","木星":"众神之王",
                    "土星":"时光之神","水星":"信使之神","天王星":"天空之神","海王星":"海洋之神"}
    planet_colors = {"金星":"洁白耀眼","火星":"微微发红","木星":"温暖金黄",
                     "土星":"淡黄柔和","水星":"银灰闪烁","天王星":"青绿幽光","海王星":"深蓝神秘"}
    for p in planets:
        if p["altitude"] > 10:
            name = p["name"]
            myth = planet_myths.get(name, "神秘天体")
            col = planet_colors.get(name, "闪烁")
            candidates.append({
                "name": f"🪐 {name}", "type": "planet", "priority": 1,
                "altitude": p["altitude"], "azimuth": p["azimuth"],
                "brightness": -p.get("magnitude", 5),
                "description": f"今晚{name}在{'北东南西'[int(p.get('azimuth', 0)/90)%4]}方天空{col}，它是{myth}。",
                "detail": f"星等 {p.get('magnitude', 0):.1f}，适合小型望远镜观测。"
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
            "name": f"⭐ {name}", "type": "star", "priority": 2,
            "altitude": s["altitude"], "azimuth": s["azimuth"],
            "brightness": -s.get("mag", 5),
            "description": f"今晚{name}在{'北东南西'[int(s.get('azimuth', 0)/90)%4]}方高空闪耀，{poem}。",
            "detail": f"星等 {s.get('mag', 0):.1f}，{'即使在城市中也能看到' if s.get('mag',0) < 2 else '需要到暗空下观测'}。"
        })

    candidates.sort(key=lambda x: (-x["brightness"], x["priority"]))
    top3 = candidates[:3]

    score = 50
    conditions = {}
    try:
        from app.api.weather_api import get_weather, calc_stargazing_index
        weather = get_weather(timeout=5)
        if isinstance(weather, dict) and "error" not in weather:
            sun_pos = sky.get_sun_position(dt)
            moon_alt = moon_pos.get("altitude") if moon_pos else None
            score, _, _, _ = calc_stargazing_index(
                weather, moon,
                sun_altitude=sun_pos.get("altitude") if sun_pos else None,
                moon_altitude=moon_alt)
            # ── 构造 conditions（云量/视宁度/透明度）供 GuidePanel 指标卡使用 ──
            cloud_pct = weather.get("clouds", {}).get("all", None)
            if cloud_pct is not None:
                cd = "少云" if cloud_pct <= 20 else ("多云" if cloud_pct <= 60 else "阴天")
                conditions["cloud"] = {"value": f"{cloud_pct}%", "detail": cd}
            try:
                from app.api.atmosphere_api import get_atmosphere_forecast
                atmos = get_atmosphere_forecast()
                cur = atmos.get("current") if isinstance(atmos, dict) else None
                if cur:
                    s = cur.get("seeing")
                    if s is not None:
                        conditions["seeing"] = {"value": f'{s}"', "detail": cur.get("rating_label", "")}
                    e = cur.get("extinction")
                    if e is not None:
                        td = "极佳" if e < 0.3 else ("良好" if e < 0.5 else ("一般" if e < 0.8 else "较差"))
                        conditions["transparency"] = {"value": f"{e:.1f}", "detail": td}
            except Exception:
                pass
    except Exception:
        pass

    if score >= 80:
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
        "targets": top3,
        "rating": stars_rating,
        "rating_text": score_text,
        "advice": score_advice,
        "stargazing_index": score,
        "conditions": conditions,
    }

sky = SkyCalculator()
