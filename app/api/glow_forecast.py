"""日出、日落火烧云观赏机会。分档规则用于筛选拍摄机会，尚未经实况校准。"""
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.api.client import cached_get
from app.api.cloud_map import EARTH_RADIUS_KM
from app.api.stargazing_forecast import OPEN_METEO_URL


_DISTANCES_KM = (0, 30, 60, 120)
_UNITS = {"cloud_cover_low": "%", "cloud_cover_mid": "%", "cloud_cover_high": "%",
          "visibility": "m", "precipitation_probability": "%"}


@dataclass(frozen=True)
class GlowForecast:
    level: str
    reason: str
    details: str = ""


def _sample_points(lat, lon, azimuth):
    if not all(type(v) in (int, float) and math.isfinite(v) for v in (lat, lon, azimuth)):
        raise ValueError("采样需要有效的坐标和太阳方位角")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("观测点经纬度超出范围")
    phi, lam, bearing = map(math.radians, (lat, lon, azimuth % 360))
    # 局部北/东向量旋转到大圆初始航向，在极点也不需除以 cos(phi)。
    cp, sp = math.cos(phi), math.sin(phi)
    north, east = math.cos(bearing), math.sin(bearing)
    points = [(lat, lon)]
    for distance in _DISTANCES_KM[1:]:
        arc = distance / EARTH_RADIUS_KM
        forward = math.sin(arc)
        x = math.cos(arc) * cp - forward * north * sp
        y = forward * east
        z = math.cos(arc) * sp + forward * north * cp
        latitude = math.degrees(math.atan2(z, math.hypot(x, y)))
        longitude = (math.degrees(lam + math.atan2(y, x)) + 180) % 360 - 180
        points.append((latitude, longitude))
    return points


def _sample_at(row, start_stamp, fraction):
    """瞬时量取两侧整点线性估计；小时降水概率的时标在区间末端。"""
    hourly = row.get("hourly")
    units = row.get("hourly_units")
    if not isinstance(hourly, dict) or not isinstance(units, dict):
        return {}
    times = hourly.get("time")
    if not isinstance(times, list):
        return {}
    indices = {}
    for i, stamp in enumerate(times):
        if type(stamp) is int and stamp in (start_stamp, start_stamp + 3600):
            if stamp in indices:
                raise ValueError("火烧云数据含重复的有效时刻")
            indices[stamp] = i

    def at(field, stamp):
        values = hourly.get(field)
        i = indices.get(stamp)
        if i is None or not isinstance(values, list) or i >= len(values):
            return None
        value = values[i]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            return None
        if units.get(field) != _UNITS[field] or (_UNITS[field] == "%" and value > 100):
            return None
        return value

    result = {"cloud_changing": False}
    for field in _UNITS:
        if field == "precipitation_probability":
            result[field] = at(field, start_stamp + 3600)
        else:
            first = at(field, start_stamp)
            if fraction == 0:
                result[field] = first
            else:
                second = at(field, start_stamp + 3600)
                result[field] = (first + fraction * (second - first)
                                 if first is not None and second is not None else None)
                if (field.startswith("cloud_cover_") and first is not None and
                        second is not None and abs(first - second) >= 50):
                    result["cloud_changing"] = True
    return result


def _sample_details(samples):
    def percent(value):
        return "—" if value is None else f"{value:.0f}%"

    lines = ["沿太阳来向采样的分层云量（低 / 中 / 高）"]
    for distance, row in zip(_DISTANCES_KM, samples):
        place = "0 km（观测点）" if distance == 0 else f"{distance} km"
        layers = " / ".join(percent(row.get(key)) for key in
                            ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"))
        lines.append(f"{place}　{layers}")
    visibility = samples[0].get("visibility")
    visible_km = "—" if visibility is None else f"{visibility / 1000:.1f} km"
    rain = percent(samples[0].get("precipitation_probability"))
    lines.append(f"本地能见度 {visible_km} · 小时降水概率 {rain}")
    return "\n".join(lines)


def _assess(samples):
    local, near = samples[:2]
    # 将近处可能着色的云与太阳来向的低云分开；总云量无法区分这两者。
    layers = [point.get(field) for point in (local, near)
              for field in ("cloud_cover_mid", "cloud_cover_high")]
    low = [point.get("cloud_cover_low") for point in samples]
    if any(v is None for v in layers + low):
        return "资料不足", "观测点或太阳来向的分层云量缺测。"
    visibility, rain = local.get("visibility"), local.get("precipitation_probability")
    if visibility is not None and visibility < 4000:
        return "低", "本地预计能见度不足 4 公里，远处的霞色可能难以看清。"
    if rain is not None and rain >= 75:
        return "低", "本地该小时降水可能性高，云霞观赏条件较差。"
    if low[0] >= 85 or sum(cover >= 75 for cover in low[1:]) >= 2:
        return "低", "本地或太阳来向有大片低云，视野或斜射阳光可能受阻。"
    canvas = max(layers)
    if canvas < 10:
        if max(low[:2]) > 65:
            return "低", "近处低云覆盖较多，中高云少，斜射光的照明条件较差。"
        if any(15 <= cover <= 65 for cover in low[:2]):
            return "中", "近处有低云可能被斜阳照亮，预计中高云较少。"
        return "低", "近处可被照亮的云较少，仍可能看到晴空霞色。"
    if visibility is None or rain is None:
        return "中", "近处有可着色的云，当地能见度或降水资料缺测。"
    reasons = []
    distant_mid = [sample.get("cloud_cover_mid") for sample in samples[2:]]
    if None in distant_mid:
        reasons.append("远处中云资料不全")
    elif min(distant_mid) >= 85:
        reasons.append("太阳来向的远处中云密集，可能影响斜射阳光")
    if any(sample.get("cloud_changing") for sample in samples):
        reasons.append("相邻整点云量变化大，着色时机不确定")
    if max(low) > 35:
        reasons.append("本地或太阳来向的低云可能遮挡")
    if visibility < 10000:
        reasons.append("本地能见度有限")
    if rain > 30:
        reasons.append("该小时可能有降水")
    if canvas < 20 or canvas > 80:
        reasons.append("近处中高云较密" if canvas > 80 else "近处中高云较少")
    if reasons:
        return "中", "有云可能着色，" + "，".join(reasons) + "。"
    return "高", "近处有适量中高云，太阳来向低云较少，本地能见度良好。"


def forecast_glow(lat, lon, event_time, azimuth):
    """沿太阳来向一次拉取四个格点，返回未校准的机会等级与依据。"""
    if not isinstance(event_time, datetime) or event_time.utcoffset() is None:
        raise ValueError("日出或日落时刻需要时区")
    points = _sample_points(lat, lon, azimuth)
    moment = event_time.astimezone(timezone.utc)
    start = moment.replace(minute=0, second=0, microsecond=0)
    end = start + timedelta(hours=1)
    params = {
        "latitude": ",".join(f"{a:.4f}" for a, _ in points),
        "longitude": ",".join(f"{b:.4f}" for _, b in points),
        "hourly": ",".join(_UNITS), "timeformat": "unixtime", "timezone": "GMT",
        "cell_selection": "nearest",
        "start_hour": start.strftime("%Y-%m-%dT%H:00"),
        "end_hour": end.strftime("%Y-%m-%dT%H:00"),
    }
    data = cached_get(OPEN_METEO_URL, params, ttl=600, timeout=(5, 12))
    if not isinstance(data, list):
        raise ValueError("Open-Meteo 分层天气预报暂不可用")
    samples = [{} for _ in points]
    seen = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        index = row.get("location_id", 0)  # 首点常省略默认的 0。
        if type(index) is not int or not 0 <= index < len(points) or index in seen:
            raise ValueError("火烧云数据的位置编号无效")
        seen.add(index)
        samples[index] = _sample_at(row, int(start.timestamp()),
                                    (moment - start).total_seconds() / 3600)
    level, reason = _assess(samples)
    return GlowForecast(level, reason, _sample_details(samples))
