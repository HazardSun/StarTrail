import math
from datetime import timedelta, timezone

from app.config import config
from app.core.time_utils import site_now, to_site
from app.api.weather_api import cloud_cover, get_weather


def compute_seeing(ws_10m, humidity, cloud_pct, temp_c, is_night):
    """Estimate seeing (arcsec) from surface weather data.

    Simple empirical model based on:
      - wind speed at 10m (m/s) — higher wind = worse seeing
      - relative humidity (%) — higher = worse extinction/seeing
      - cloud cover (%) — higher = worse
      - day/night — daytime solar heating degrades seeing
    """
    base = 0.6
    wind_factor = 0.06 * min(ws_10m, 25.0)
    humidity_factor = 0.008 * max(0, humidity - 30)
    cloud_factor = 0.005 * cloud_pct
    diurnal_factor = 0.3 if not is_night else 0.0
    seeing = base + wind_factor + humidity_factor + cloud_factor + diurnal_factor
    return round(max(0.3, min(seeing, 5.0)), 2)


def compute_extinction(humidity, cloud_pct):
    """Estimate atmospheric extinction (magnitudes per airmass)."""
    base = 0.12
    humidity_factor = 0.002 * max(0, humidity - 30)
    cloud_factor = 0.004 * cloud_pct
    extinction = base + humidity_factor + cloud_factor
    return round(max(0.08, min(extinction, 2.0)), 3)


def get_seeing_rating(seeing):
    """Return (label, color, icon) for a seeing value in arcsec."""
    if seeing <= 0.8:
        return "极佳", "success", "🌟🌟"
    elif seeing <= 1.2:
        return "优秀", "success", "⭐"
    elif seeing <= 1.8:
        return "良好", "warning", "👍"
    elif seeing <= 2.5:
        return "一般", "warning", "👌"
    else:
        return "较差", "danger", "⚠️"


def get_seeing_advice(seeing, extinction, cloud_pct, is_night):
    """Generate human-readable observation advice."""
    parts = []
    if not is_night:
        parts.append("☀️ 白天不建议天文观测")
        return parts
    if cloud_pct > 80:
        parts.append("☁️ 云量过大，不适合观测")
        return parts
    if seeing <= 1.2:
        parts.append("🔭 适合高倍行星摄影")
        if extinction < 0.2:
            parts.append("🌌 大气通透，适合深空摄影")
        else:
            parts.append("🌫️ 大气略浑浊，深空摄影效果一般")
    elif seeing <= 2.0:
        parts.append("🔭 适合低倍目视观测")
        if extinction > 0.5:
            parts.append("🌫️ 消光较大，适合观测亮星/行星")
        else:
            parts.append("🌌 可尝试双筒巡天")
    else:
        parts.append("👁️ 仅适合目视亮星/行星")
    return parts


def estimate_atmosphere(weather, sun_altitude):
    """从同一时刻的云量、湿度与地面风速估算视宁度和消光。"""
    if not isinstance(weather, dict):
        return None
    main, wind = weather.get("main"), weather.get("wind")
    if not isinstance(main, dict) or not isinstance(wind, dict):
        return None
    cloud_pct = cloud_cover(weather)
    humidity, ws, temp = main.get("humidity"), wind.get("speed"), main.get("temp")
    if (cloud_pct is None or type(humidity) not in (float, int) or not 0 <= humidity <= 100
            or type(ws) not in (float, int) or not math.isfinite(ws) or ws < 0):
        return None
    is_night = sun_altitude < -6
    seeing = compute_seeing(ws, humidity, cloud_pct, temp, is_night)
    extinction = compute_extinction(humidity, cloud_pct)
    label, color, icon = get_seeing_rating(seeing)
    return {
        "seeing": seeing, "extinction": extinction, "rating_label": label,
        "rating_color": color, "rating_icon": icon, "is_night": is_night,
        "advice": get_seeing_advice(seeing, extinction, cloud_pct, is_night),
        "temp": round(temp, 1) if type(temp) in (int, float) and math.isfinite(temp) else "--",
        "humidity": humidity, "wind_speed": round(ws, 1), "cloud_pct": cloud_pct,
    }


def get_atmosphere_forecast():
    from app.api.astronomy_api import approximate_sun_altitude
    from app.api.stargazing_forecast import get_hourly_forecast, hourly_weather, forecast_at

    lat, lon = config.latitude, config.longitude
    key = config.api_keys.get("openweather")
    now = site_now()
    rows = get_hourly_forecast(lat, lon, hours=6, timeout=8)
    sun_altitude = approximate_sun_altitude(lat, lon, now)
    current = None
    if key:
        weather = get_weather(lat=lat, lon=lon, api_key=key, timeout=8)
        current = estimate_atmosphere(weather, sun_altitude)
        if current:
            current["source"] = "OpenWeather 当前天气"
    if current is None:
        row = forecast_at(rows, now)
        if row:
            current = estimate_atmosphere(hourly_weather(row), sun_altitude)
            if current:
                current["source"] = f"Open-Meteo {to_site(row['time']):%H:%M} 预报"

    hourly = []
    start = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    for i in range(6):
        at = start + timedelta(hours=i)
        row = forecast_at(rows, at)
        estimate = None
        if row:
            estimate = estimate_atmosphere(
                hourly_weather(row), approximate_sun_altitude(lat, lon, row["time"]))
        hourly.append({
            "hour": to_site(at).strftime("%H:%M"),
            "seeing": estimate["seeing"] if estimate else None,
            "color": estimate["rating_color"] if estimate else "",
        })
    if not any(item["seeing"] is not None for item in hourly):
        hourly = []
    return {"current": current, "hourly": hourly}
