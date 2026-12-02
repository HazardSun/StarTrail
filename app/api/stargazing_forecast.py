"""观星指数进阶：逐小时预报（Open-Meteo，免密钥）+ VIIRS 光污染采样（E8 / E9）。

设计要点
========
1. **免密钥数据源**：Open-Meteo 无需 API key，直接提供逐小时云量 / 湿度 / 风速 /
   能见度，填补 OWM forecast 只有 3 小时粒度和无小时能见度的缺口。
2. **同一套评分模型**：逐小时评分复用 :func:`weather_api.calc_stargazing_index`
   的九个因子口径（云量/能见度/湿度/月相/风速/光污染/太阳高度/降水/露点），
   只是把天气数据换成逐小时快照，再由调用方补太阳/月亮高度。
3. **光污染数据化**：按坐标查 NASA VIIRS 夜间灯光栅格 → Bortle 1-9 + SQM 估计值。
   原来只有"城市/乡村"4 档文字，同一"城市"档无法区分北京与上海的天空亮度。
"""

import math
import time
from concurrent.futures import Future, TimeoutError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

# ── Open-Meteo（免密钥，Cache-Control 支持）────────────────────────────
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

# 天气页、今晚指南和视宁度共用当前小时起的同一份序列。
_HOURLY_CACHE: dict = {}
_HOURLY_PENDING: dict = {}
_HOURLY_LOCK = Lock()
_HOURLY_TTL = 600

HOURLY_FIELDS = [
    "cloud_cover", "cloud_cover_low", "cloud_cover_mid", "cloud_cover_high",
    "relative_humidity_2m", "temperature_2m", "dew_point_2m",
    "precipitation_probability", "visibility",
    "wind_speed_10m", "wind_gusts_10m",
]


def get_hourly_forecast(lat: float, lon: float, hours: int = 48,
                        timeout: int = 20) -> list:
    """拉取未来 N 小时逐小时气象要素（Open-Meteo，免密钥）。

    Returns:
        list[dict]，每项含 time(带时区的有效时刻)、cloud/cloud_low/cloud_mid/cloud_high(%),
        humidity(%)、temp_c、dew_c、pop(%)、visibility_m、wind_ms、gust_ms。
        失败返回 []（调用方降级到 OWM / 仅当前时刻评分）。
    """
    if not 1 <= hours <= 384:
        return []
    fetch_hours = max(36, hours)
    cache_key = (round(float(lat), 4), round(float(lon), 4), fetch_hours,
                 int(time.time() // _HOURLY_TTL))
    with _HOURLY_LOCK:
        hit = _HOURLY_CACHE.get(cache_key)
        if hit is not None:
            return [row.copy() for row in hit[:hours]]
        pending = _HOURLY_PENDING.get(cache_key)
        owner = pending is None
        if owner:
            pending = _HOURLY_PENDING[cache_key] = Future()

    if not owner:
        try:
            rows = pending.result(timeout=timeout)
        except TimeoutError:
            return []
        return [row.copy() for row in rows[:hours]]

    try:
        rows = _fetch_hourly_rows(lat, lon, fetch_hours, timeout)
        with _HOURLY_LOCK:
            if rows:
                _HOURLY_CACHE[cache_key] = rows
                if len(_HOURLY_CACHE) > 32:
                    _HOURLY_CACHE.pop(min(_HOURLY_CACHE, key=lambda k: k[3]))
        pending.set_result(rows)
        return [row.copy() for row in rows[:hours]]
    except Exception as exc:
        pending.set_exception(exc)
        raise
    finally:
        with _HOURLY_LOCK:
            del _HOURLY_PENDING[cache_key]


def _fetch_hourly_rows(lat, lon, fetch_hours, timeout):
    from app.api.client import cached_get
    params = {
        "latitude": f"{lat:.4f}",
        "longitude": f"{lon:.4f}",
        "hourly": ",".join(HOURLY_FIELDS),
        "wind_speed_unit": "ms",
        "timezone": "GMT",
        "timeformat": "unixtime",
        # Precipitation probability and gust maxima are stamped at the end
        # of their hour; the final requested interval needs one more sample.
        "forecast_hours": min(384, fetch_hours + 1),
    }
    data = cached_get(OPEN_METEO_URL, params, timeout=timeout, use_cache=False)
    h = data.get("hourly") if isinstance(data, dict) else None
    if not isinstance(h, dict) or not isinstance(h.get("time"), list):
        return []

    # 新响应以绝对时刻传输，也兼容带有 utc_offset_seconds 的 ISO 样本。
    offset = data.get("utc_offset_seconds")
    try:
        local_tz = timezone(timedelta(seconds=int(offset)))
    except (TypeError, ValueError, OverflowError):
        local_tz = timezone.utc

    times = h.get("time", [])
    out = []
    indices = {}

    def _at(key, i):
        arr = h.get(key)
        if i is None or not isinstance(arr, list) or i >= len(arr):
            return None
        v = arr[i]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        if key.startswith("cloud_cover") or key in ("relative_humidity_2m", "precipitation_probability"):
            return v if 0 <= v <= 100 else None
        if key in ("visibility", "wind_speed_10m", "wind_gusts_10m") and v < 0:
            return None
        return v

    for i, ts in enumerate(times):
        try:
            if isinstance(ts, str):
                t = datetime.fromisoformat(ts)
                if t.tzinfo is None:
                    t = t.replace(tzinfo=local_tz)
            elif type(ts) in (int, float):
                t = datetime.fromtimestamp(ts, timezone.utc)
            else:
                continue
        except (ValueError, OverflowError, OSError):
            continue
        indices[t.astimezone(timezone.utc)] = i
    for t, i in sorted(indices.items())[:fetch_hours]:
        # Rows returned to all consumers cover [t, t+1h). Missing or
        # non-contiguous endpoints do not borrow the next available value.
        next_index = indices.get(t + timedelta(hours=1))
        out.append({
            "time": t,
            "cloud": _at("cloud_cover", i),
            "cloud_low": _at("cloud_cover_low", i),
            "cloud_mid": _at("cloud_cover_mid", i),
            "cloud_high": _at("cloud_cover_high", i),
            "humidity": _at("relative_humidity_2m", i),
            "temp_c": _at("temperature_2m", i),
            "dew_c": _at("dew_point_2m", i),
            "pop": _at("precipitation_probability", next_index),
            "visibility_m": _at("visibility", i),
            "wind_ms": _at("wind_speed_10m", i),
            "gust_ms": _at("wind_gusts_10m", next_index),
        })
    return out


def forecast_at(rows, moment):
    """匹配有效区间 [整点, 下一整点)，超出覆盖范围时返回 None。"""
    return next((row for row in rows if
                 0 <= moment.timestamp() - row["time"].timestamp() < 3600), None)


def hourly_weather(row):
    """将一个有效时刻的预报转换为评分与视宁度共用的天气字段。"""
    return {
        "clouds": {"all": row.get("cloud")},
        "visibility": row.get("visibility_m"),
        "main": {"humidity": row.get("humidity"), "temp": row.get("temp_c"),
                 "dew_point": row.get("dew_c")},
        "wind": {"speed": row.get("wind_ms"), "gust": row.get("gust_ms")},
        "cloud_low": row.get("cloud_low"), "cloud_mid": row.get("cloud_mid"),
        "cloud_high": row.get("cloud_high"),
    }


# ── 逐小时观星指数 ─────────────────────────────────────────────────────

def _hourly_ephemeris(lat, lon, moments):
    """Calculate all forecast samples in one topocentric Skyfield observation."""
    from app.api.astronomy_api import sky

    if sky._ensure_loaded():
        from skyfield.api import wgs84
        try:
            times = sky._ts.from_datetimes(moments)
            observer = (sky._earth + wgs84.latlon(lat, lon)).at(times)
            sun = observer.observe(sky._planets["sun"]).apparent().altaz()[0].degrees
            moon = observer.observe(sky._planets["moon"]).apparent().altaz()[0].degrees
            return [(float(s), float(m), sky.get_moon_phase(t))
                    for s, m, t in zip(sun, moon, moments)]
        except ValueError:
            # A time outside the bundled ephemeris still has a scalar approximation.
            pass
    values = []
    for moment in moments:
        phase = sky.get_moon_phase(moment)
        sun = sky._approx_ecliptic_position(moment, 0, (lat, lon))
        moon = sky._approx_ecliptic_position(moment, phase["phase"] * 360, (lat, lon))
        values.append((sun["altitude"], moon["altitude"], phase))
    return values


def build_hourly_index(lat: float, lon: float, hours: int = 24,
                       bortle: int | None = None, sun_moon=None, *, use_ephemeris=False) -> list:
    """生成未来 N 小时的观星指数序列。

    Args:
        lat, lon: 观测点坐标（度）。
        hours: 生成多少个小时的点。
        bortle: 夜光栅格推算的等级 1-9，缺省时使用设置里的光污染档位。
        sun_moon: 可选 callback(datetime) -> (sun_alt, moon_alt, moon_phase)
            由调用方（ astronomy_api.SkyCalculator）注入太阳/月亮高度；
            为 None 时太阳高度用近似公式、月亮项跳过。
        use_ephemeris: 无自定义 callback 时，批量计算这些有效时刻的本地日月高度及月相。

    Returns:
        list[dict]: [{"time": datetime, "score": int, "cloud": ..., "best": bool}]
        按时间升序，缺云时 score 为 None。best 标记达到门槛的并列最高分夜间小时。
    """
    from app.api.weather_api import calc_stargazing_index, has_cloud_observation
    from app.api.astronomy_api import approximate_sun_altitude
    from app.core.time_utils import to_site

    hourly = get_hourly_forecast(lat, lon, hours)
    if not hourly:
        return []

    samples = None
    if use_ephemeris and sun_moon is None:
        samples = _hourly_ephemeris(lat, lon, [h["time"] for h in hourly])
    out = []
    for i, h in enumerate(hourly):
        wd = hourly_weather(h)

        sun_alt = moon_alt = None
        moon_phase = None
        if samples is not None:
            sun_alt, moon_alt, moon_phase = samples[i]
        elif sun_moon is not None:
            try:
                sun_alt, moon_alt, moon_phase = sun_moon(h["time"])
            except Exception:
                pass
        if sun_alt is None:
            sun_alt = approximate_sun_altitude(lat, lon, h["time"])

        light_deduct = {1: 0, 2: 0, 3: 2, 4: 5, 5: 8, 6: 12, 7: 20, 8: 28, 9: 35}.get(bortle)
        score = None
        if has_cloud_observation(wd):
            score = calc_stargazing_index(
                wd, moon_phase=moon_phase, sun_altitude=sun_alt, moon_altitude=moon_alt,
                pop=h["pop"] / 100.0 if h["pop"] is not None else None,
                dew_point=h["dew_c"], light_pollution=light_deduct,
            )[0]
        out.append({
            "time": to_site(h["time"]),
            "score": score,
            "cloud": h["cloud"],
            "cloud_low": h["cloud_low"],
            "cloud_mid": h["cloud_mid"],
            "cloud_high": h["cloud_high"],
            "humidity": h["humidity"],
            "wind_ms": h["wind_ms"],
            "pop": h["pop"],
            "is_night": sun_alt < -6.0,
        })

    # "best" 只在最高分达到可观测阈值(≥20)时标注，否则整晚都不可观测却
    # 标一个"最佳"会误导用户；并列最高分取全部（同样好的时段都应标出）。
    # 只在夜间时段中评选——白天分数被"天文夜封顶"压到 15，不应被标为最佳。
    night = [o for o in out if o["is_night"] and o["score"] is not None]
    if night:
        best_score = max(o["score"] for o in night)
        mark = best_score >= 20
        for o in night:
            o["best"] = mark and o["score"] == best_score
    for o in out:
        o.setdefault("best", False)
    return out


# ── 光污染数据化（E9）──────────────────────────────────────────────────
# NASA / NOAA VNP46A1(VIIRS 夜光) 与 World Atlas 2015 的 Bortle/SQM 换算表。
# 用法：给定坐标 → 采样夜间灯光亮度 → Bortle + SQM(mag/arcsec²)。
#
# 采样实现见 LightPollutionSampler。无栅格时采用用户设置的光污染档位。

# SQM(mag/arcsec²) / Bortle / 光害系数映射（参考 Unihedron FAQ 与 lightpollutionmap.info）
BORTLE_SQM_TABLE = [
    (1, 21.9, "极佳暗空", 0.98),
    (2, 21.8, "真正暗空", 0.97),
    (3, 21.7, "乡村天空", 0.95),
    (4, 21.5, "乡村/郊区过渡", 0.90),
    (5, 21.3, "郊区天空", 0.82),
    (6, 20.9, "明亮郊区", 0.70),
    (7, 20.0, "郊区/城市过渡", 0.50),
    (8, 19.0, "城市天空", 0.32),
    (9, 18.0, "市中心天空", 0.20),
]


def sqm_to_bortle(sqm: float) -> tuple:
    """SQM(mag/arcsec²) → (bortle 1-9, 中文描述, 光害系数 0-1)。"""
    if sqm is None or sqm != sqm:
        return 9, "未知", 0.2
    best = 9
    for b, s, desc, k in BORTLE_SQM_TABLE:
        if sqm >= s:
            best = b
            break
    row = next(r for r in BORTLE_SQM_TABLE if r[0] == best)
    return row[0], row[2], row[3]


class LightPollutionSampler:
    """按坐标采样 VIIRS 夜间灯光 → Bortle / SQM。

    栅格数据（可选，适用本机离线）:
      ``~/.startrail/viirs_grid.bin``  —— 未经压缩的 180°×360° float32 亮度栅格
      （纬度 -90..90 步长 0.5°，经度 -180..180 步长 0.5°，行主序，单位为
       nW·cm⁻²·sr⁻¹）。缺少栅格时沿用用户设置的光污染等级。
    """

    GRID_PATH = Path.home() / ".startrail" / "viirs_grid.bin"
    LAT_N, LON_N = 360, 720          # 0.5° 分辨率
    _cache = None

    @classmethod
    def sample(cls, lat: float, lon: float) -> dict:
        data = cls._load()
        if data is not None:
            i = min(cls.LAT_N - 1, max(0, math.floor((lat + 90) / 0.5)))
            j = math.floor((lon + 180) / 0.5) % cls.LON_N
            bright = data[i * cls.LON_N + j]
            if math.isfinite(bright) and bright >= 0:
                sqm = max(17.5, min(22.0, 22.0 - math.log10(bright + 1.0) * 1.4))
                bortle, label, _ = sqm_to_bortle(sqm)
                return {"bortle": bortle, "sqm": round(sqm, 2),
                        "label": label, "approximate": False}
        from app.config import config
        return {"bortle": None, "sqm": None, "label": config.light_pollution,
                "approximate": True}

    @classmethod
    def _load(cls):
        if cls._cache is not None:
            return cls._cache
        import array
        try:
            with cls.GRID_PATH.open("rb") as f:
                nbytes = cls.LAT_N * cls.LON_N * 4
                raw = f.read(nbytes + 1)
                if len(raw) != nbytes:
                    return None
                arr = array.array("f")
                arr.frombytes(raw)
            cls._cache = arr
            return arr
        except OSError:
            return None


# ── Bortle → 观星指数扣分 / 可见星等修正 ─────────────────────────────

def bortle_mag_penalty(bortle: int) -> float:
    """Bortle 等级 → 星等上限衰减（等）。

    Bortle 1-2 暗空肉眼可见 7 等以上；Bortle 8-9 市中心只剩 4 等左右。
    用于把"设备星等上限"折算成"实际可见星等"。
    """
    table = {1: 7.6, 2: 7.3, 3: 6.9, 4: 6.4, 5: 5.9,
             6: 5.2, 7: 4.5, 8: 4.0, 9: 3.5}
    return table.get(bortle, 5.5)
