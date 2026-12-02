"""观测点周边 100 × 100 km 的 Open-Meteo 总云量模型采样。"""
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

from app.api.client import get_session, get_with_fallback
from app.api.stargazing_forecast import OPEN_METEO_URL


SIDE = 5
STEP_KM = 25
HOURS = 7
EARTH_RADIUS_KM = 6371.0


@dataclass(frozen=True)
class CloudMap:
    points: tuple                   # 从西北向东南，按行排列的 (lat, lon)
    times: tuple                    # UTC 整点
    frames: tuple                   # 每个时刻 25 个百分比；None 表示缺测


def _check_coordinates(lat, lon):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("观测点经纬度超出范围")


def sample_points(lat, lon):
    """在以观测点为原点的局部东西/南北平面采样，再球面反投影。"""
    _check_coordinates(lat, lon)
    phi, lam = math.radians(lat), math.radians(lon)
    sp, cp, sl, cl = math.sin(phi), math.cos(phi), math.sin(lam), math.cos(lam)
    points = []
    for row in range(SIDE):
        north = (SIDE // 2 - row) * STEP_KM
        for col in range(SIDE):
            east = (col - SIDE // 2) * STEP_KM
            radius = math.hypot(north, east)
            if radius == 0:
                points.append((lat, lon))
                continue
            arc = radius / EARTH_RADIUS_KM
            a = math.cos(arc)
            b = math.sin(arc) / radius
            # 直接使用极点也有定义的局部正交基，避免除以 cos(latitude)。
            x = a * cp * cl + b * (-east * sl - north * sp * cl)
            y = a * cp * sl + b * (east * cl - north * sp * sl)
            z = a * sp + b * north * cp
            points.append((math.degrees(math.atan2(z, math.hypot(x, y))),
                           math.degrees(math.atan2(y, x))))
    return tuple(points)


def fetch_cloud_map(lat, lon, start):
    """一次请求所有位置，按 location_id 和 UTC 有效时刻对齐各格。"""
    points = sample_points(lat, lon)
    if start.tzinfo is None:
        raise ValueError("云图起始时刻需要时区")
    start = start.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    times = tuple(start + timedelta(hours=i) for i in range(HOURS))
    params = {
        "latitude": ",".join(f"{a:.4f}" for a, b in points),
        "longitude": ",".join(f"{b:.4f}" for a, b in points),
        "hourly": "cloud_cover", "timeformat": "unixtime",
        "timezone": "GMT", "cell_selection": "nearest",
        "start_hour": start.strftime("%Y-%m-%dT%H:00"),
        "end_hour": times[-1].strftime("%Y-%m-%dT%H:00"),
    }
    response = get_with_fallback(OPEN_METEO_URL, session=get_session(), params=params, timeout=(5, 12))
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, list):
        raise ValueError("云量服务未返回多点预报")
    frames = [[None] * len(points) for _ in times]
    by_time = {int(t.timestamp()): i for i, t in enumerate(times)}
    seen = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        idx = row.get("location_id", 0)  # Open-Meteo 省略第一个位置的 id=0
        if type(idx) is not int or not 0 <= idx < len(points) or idx in seen:
            raise ValueError("云量服务的位置编号无效")
        seen.add(idx)
        hourly = row.get("hourly")
        units = row.get("hourly_units")
        if not isinstance(hourly, dict) or not isinstance(units, dict) or units.get("cloud_cover") != "%":
            continue
        timestamps, values = hourly.get("time"), hourly.get("cloud_cover")
        if not isinstance(timestamps, list) or not isinstance(values, list):
            continue
        for stamp, value in zip(timestamps, values):
            if type(stamp) is int and stamp in by_time and type(value) in (int, float) and 0 <= value <= 100:
                frames[by_time[stamp]][idx] = round(value)
    if not any(any(v is not None for v in frame) for frame in frames):
        raise ValueError("所选时段无有效云量数据")
    return CloudMap(points, times, tuple(tuple(values) for values in frames))


def worldview_url(lat, lon, utc_day: date):
    """NASA Worldview geographic v=西,南,东,北；当日卫星过境影像。"""
    _check_coordinates(lat, lon)
    # 在边界内平移视区，保持观测点落入非零且有序的合法地理范围。
    half_width = min(12, 1 / max(0.02, math.cos(math.radians(lat))))
    west = min(180 - 2 * half_width, max(-180, lon - half_width))
    south = min(88, max(-90, lat - 1))
    extent = f"{west:.4f},{south:.4f},{west + 2 * half_width:.4f},{south + 2:.4f}"
    return "https://worldview.earthdata.nasa.gov/?" + urlencode({
        "p": "geographic", "v": extent, "t": utc_day.isoformat() + "-T00:00:00Z",
        "l": "Coastlines_15m,VIIRS_NOAA20_CorrectedReflectance_TrueColor",
    })
