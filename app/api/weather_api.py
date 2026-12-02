"""OpenWeatherMap 天气数据访问层。

所有网络请求统一走 :mod:`app.api.client`，复用连接池、带缓存与超时控制，
显著提升响应速度并避免 UI 卡顿。天气数据按 5 分钟 TTL 缓存。
"""

import math
from datetime import datetime
from app.config import config
from app.api.client import cached_get

WEATHER_URL = "https://api.openweathermap.org/data/2.5/weather"
FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"
AIR_POLLUTION_URL = "https://api.openweathermap.org/data/2.5/air_pollution"
WEATHER_TTL = 300  # 5 分钟
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"


def _model_condition(code):
    groups = {
        (0,): ("Clear", "晴"), (1,): ("Clear", "大致晴朗"),
        (2,): ("Clouds", "局部多云"), (3,): ("Clouds", "阴"),
        (45, 48): ("Fog", "雾"), (51, 53, 55): ("Drizzle", "毛毛雨"),
        (56, 57, 66, 67): ("Rain", "冻雨"), (61, 63, 65): ("Rain", "雨"),
        (71, 73, 75, 77): ("Snow", "雪"), (80, 81, 82): ("Rain", "阵雨"),
        (85, 86): ("Snow", "阵雪"), (95, 96, 99): ("Thunderstorm", "雷暴"),
    }
    for codes, (category, description) in groups.items():
        if code in codes:
            return {"main": category, "description": description}
    return {}


def get_open_meteo_weather(lat, lon, timeout=15):
    """Return model-based current conditions and hourly precipitation in one request."""
    params = {
        "latitude": lat, "longitude": lon, "timezone": "GMT", "timeformat": "unixtime",
        "forecast_hours": 26, "wind_speed_unit": "ms",
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,"
                   "precipitation,weather_code,cloud_cover,pressure_msl,wind_speed_10m,"
                   "wind_direction_10m,wind_gusts_10m,visibility",
        "hourly": "precipitation_probability,precipitation,weather_code",
    }
    data = cached_get(OPEN_METEO_URL, params, timeout=timeout, ttl=WEATHER_TTL)
    error = {"error": "parse_error"}
    if not isinstance(data, dict) or data.get("error"):
        reason = data.get("error") if isinstance(data, dict) else None
        failure = data if isinstance(reason, str) else error
        return failure, failure

    current = data.get("current")
    weather = error
    if isinstance(current, dict) and current:
        condition = _model_condition(current.get("weather_code"))
        condition["icon"] = "01n" if current.get("is_day") == 0 else "01d"
        weather = {
            "source": "Open-Meteo 模型", "dt": current.get("time"),
            "weather": [condition], "clouds": {"all": current.get("cloud_cover")},
            "visibility": current.get("visibility"), "precipitation_mm": current.get("precipitation"),
            "main": {"temp": current.get("temperature_2m"), "feels_like": current.get("apparent_temperature"),
                     "humidity": current.get("relative_humidity_2m"), "pressure": current.get("pressure_msl")},
            "wind": {"speed": current.get("wind_speed_10m"), "deg": current.get("wind_direction_10m"),
                     "gust": current.get("wind_gusts_10m")},
        }
    hourly = data.get("hourly")
    if not isinstance(hourly, dict) or not isinstance(hourly.get("time"), list):
        return weather, error

    def value_at(field, i):
        values = hourly.get(field)
        return values[i] if isinstance(values, list) and i < len(values) else None

    entries = []
    for i, timestamp in enumerate(hourly["time"]):
        prob = weather_number(value_at("precipitation_probability", i))
        condition = _model_condition(value_at("weather_code", i))
        entries.append({"dt": timestamp, "pop": prob / 100 if prob is not None else None,
                        "precipitation_mm": value_at("precipitation", i),
                        "weather": [condition] if condition else []})
    return weather, {"source": "Open-Meteo 逐小时模型", "interval_hours": 1, "list": entries}


def get_weather(timeout: int = 20, lat=None, lon=None, api_key=None):
    """获取当前天气。无密钥或网络失败均返回错误字典。"""
    key = api_key if api_key is not None else config.api_keys.get("openweather")
    if not key:
        return {"error": "no_key"}
    params = {
        "lat": config.latitude if lat is None else lat,
        "lon": config.longitude if lon is None else lon,
        "appid": key, "units": "metric", "lang": "zh_cn",
    }
    return cached_get(WEATHER_URL, params, timeout=timeout, ttl=WEATHER_TTL)


def get_forecast(timeout: int = 20, lat=None, lon=None, api_key=None):
    """获取 5 天 / 3 小时间隔预报。"""
    key = api_key if api_key is not None else config.api_keys.get("openweather")
    if not key:
        return {"error": "no_key"}
    params = {
        "lat": config.latitude if lat is None else lat,
        "lon": config.longitude if lon is None else lon,
        "appid": key, "units": "metric", "lang": "zh_cn",
    }
    return cached_get(FORECAST_URL, params, timeout=timeout, ttl=WEATHER_TTL)


def get_air_pollution(timeout: int = 20, lat=None, lon=None, api_key=None):
    """获取当前大气污染物浓度（PM2.5 / PM10）。

    用于观星指数中的大气透明度量化。无密钥、网络失败或解析失败均返回错误字典。

    Returns:
        dict: 成功时 ``{"pm2_5": float, "pm10": float}``；失败时 ``{"error": str}``。
    """
    key = api_key if api_key is not None else config.api_keys.get("openweather")
    if not key:
        return {"error": "no_key"}
    params = {
        "lat": config.latitude if lat is None else lat,
        "lon": config.longitude if lon is None else lon,
        "appid": key,
    }
    data = cached_get(AIR_POLLUTION_URL, params, timeout=timeout, ttl=WEATHER_TTL)
    if isinstance(data, dict) and "error" in data:
        return data
    try:
        comp = data["list"][0]["components"]
        if not isinstance(comp, dict):
            return {"error": "parse_error"}
        values = {}
        for key in ("pm2_5", "pm10"):
            concentration = weather_number(comp.get(key))
            if concentration is not None and concentration >= 0:
                values[key] = concentration
        return values or {"error": "parse_error"}
    except (KeyError, IndexError, TypeError):
        return {"error": "parse_error"}


_KEY_ERR_MESSAGES = {
    "invalid_key": "API 密钥无效 (401)",
    "timeout": "连接超时（OpenWeatherMap 在中国大陆可能需要 VPN 访问）",
    "connection_error": "无法连接 OpenWeatherMap（可能需要 VPN 访问）",
    "ssl_error": "SSL 连接失败（请检查网络/VPN）",
    "no_key": "请填写密钥",
    "invalid_json": "服务返回了无法解析的内容",
    "unknown": "请求失败，请稍后重试",
}


def test_key(api_key: str):
    """验证 OpenWeatherMap 密钥是否可用。

    只有**确实拿到合法天气响应**时才判定成功；任何错误码（含未来新增的未知
    错误码）与空响应都判定失败，避免网络故障时误报「密钥有效」。
    """
    if not api_key or not str(api_key).strip():
        return False, "请填写密钥"
    result = cached_get(
        WEATHER_URL,
        {"lat": 39.9, "lon": 116.4, "appid": api_key, "units": "metric"},
        timeout=15, ttl=0,
    )
    if not isinstance(result, dict):
        return False, "服务响应异常，请稍后重试"
    err = result.get("error")
    if err:
        if err == "http_error":
            return False, f"服务返回错误 ({result.get('code', '?')})"
        return False, _KEY_ERR_MESSAGES.get(err, f"请求失败（{err}）")
    main = result.get("main")
    if isinstance(main, dict) and weather_number(main.get("temp")) is not None:
        return True, None
    return False, "服务响应异常，请稍后重试"


def weather_number(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def cloud_cover(weather):
    clouds = weather.get("clouds") if isinstance(weather, dict) else None
    value = weather_number(clouds.get("all")) if isinstance(clouds, dict) else None
    return value if value is not None and 0 <= value <= 100 else None


def has_cloud_observation(weather):
    return cloud_cover(weather) is not None


def current_precipitation_probability(forecast, timestamp):
    """PoP for the provider interval containing the current observation."""
    if not isinstance(forecast, dict) or not isinstance(forecast.get("list"), list):
        return None
    duration = 3600 if forecast.get("interval_hours") == 1 else 10800
    matches = []
    for entry in forecast["list"]:
        if isinstance(entry, dict):
            end = weather_number(entry.get("dt"))
            pop = weather_number(entry.get("pop"))
            if (end is not None and end - duration <= timestamp < end
                    and pop is not None and 0 <= pop <= 1):
                matches.append((end, pop))
    return min(matches)[1] if matches else None


def check_precipitation(forecast_data, hours=24):
    if not forecast_data or not isinstance(forecast_data, dict):
        return {"has_precip": False, "prob": None, "desc": "数据不足"}

    if "error" in forecast_data:
        return {"has_precip": False, "prob": None, "desc": "数据不可用"}

    now = datetime.now().timestamp()
    end = now + hours * 3600
    duration = 3600 if forecast_data.get("interval_hours") == 1 else 10800
    entries = forecast_data.get("list", [])
    if not isinstance(entries, list):
        return {"has_precip": False, "prob": None, "desc": "暂无预报"}

    probabilities = []
    has_rain = False
    has_snow = False
    wet = False
    total_volume = 0
    usable = False
    covered = []
    partial_interval = False

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        timestamp = weather_number(entry.get("dt"))
        if timestamp is None or timestamp <= now or timestamp - duration >= end:
            continue
        # Provider accumulations describe complete bins. A partial overlap can
        # still carry risk, but its total cannot be assigned to the shorter window.
        partial_interval |= timestamp - duration < now or timestamp > end
        has_interval_value = False
        pop = weather_number(entry.get("pop"))
        if pop is not None and 0 <= pop <= 1:
            probabilities.append(pop)
            has_interval_value = True
        model_volume = weather_number(entry.get("precipitation_mm"))
        if model_volume is not None and model_volume >= 0:
            has_interval_value = True
            wet |= model_volume > 0
            total_volume += model_volume
        for kind in ("rain", "snow"):
            amount = entry.get(kind)
            if isinstance(amount, dict):
                mm = weather_number(amount.get("3h"))
                if mm is None or mm < 0:
                    continue
                has_interval_value = True
                total_volume += mm
                has_rain |= mm > 0 and kind == "rain"
                has_snow |= mm > 0 and kind == "snow"
        if has_interval_value:
            usable = True
            covered.append((max(now, timestamp - duration), min(end, timestamp)))
        weather = entry.get("weather")
        if timestamp <= end and isinstance(weather, list):
            for condition in weather:
                if isinstance(condition, dict) and isinstance(condition.get("main"), str):
                    usable = True
                    has_rain |= condition.get("main") in ("Rain", "Drizzle", "Thunderstorm")
                    has_snow |= condition.get("main") == "Snow"

    if not usable:
        return {"has_precip": False, "prob": None, "desc": "暂无预报"}

    prob = round(max(probabilities) * 100) if probabilities else None
    has_precip = wet or has_rain or has_snow or (prob is not None and prob >= 30)

    if has_precip:
        if has_rain and has_snow:
            desc = "雨雪混合"
        elif has_rain:
            desc = "有降雨"
        elif has_snow:
            desc = "有降雪"
        elif wet:
            desc = "有降水"
        else:
            desc = "可能有降水"
        vol_str = f"{total_volume:.1f}mm" if total_volume > 0 else ""
        parts = [f"{desc} ({prob}%)" if prob is not None else desc]
        if vol_str:
            parts.append(vol_str)
        if partial_interval:
            parts.append("（按相交的完整预报时段）")
        return {"has_precip": True, "prob": prob, "desc": " ".join(parts)}
    # An isolated dry hour or a clear-sky icon does not cover the entire horizon.
    through = now
    for start, finish in sorted(covered):
        if start > through:
            break
        through = max(through, finish)
    if through < end:
        return {"has_precip": False, "prob": prob, "partial": True,
                "desc": "预报覆盖不足，整段降水情况待确认"}
    desc = f"降水概率 {prob}%" if prob else "无降水"
    return {"has_precip": False, "prob": prob, "desc": desc}


WIND_DIRECTIONS = [
    ("北风", 0), ("东北风", 45), ("东风", 90), ("东南风", 135),
    ("南风", 180), ("西南风", 225), ("西风", 270), ("西北风", 315),
]


def wind_direction(deg):
    deg = weather_number(deg)
    if deg is None:
        return "北风"
    deg = deg % 360.0
    best = "北风"
    best_diff = 360
    for name, d in WIND_DIRECTIONS:
        diff = abs(deg - d)
        if diff > 180:
            diff = 360 - diff
        if diff < best_diff:
            best = name
            best_diff = diff
    return best


LIGHT_POLUTION_PENALTIES = {
    "暗空区": 0,
    "乡村": 5,
    "郊区": 15,
    "城市": 25,
}


def calc_dew_point(temp_c, humidity_pct):
    """用 Magnus-Tetens 公式由气温和相对湿度计算露点温度。

    OpenWeatherMap Current Weather API 不返回 dew_point（仅 One Call 3.0 提供），
    因此本地反推。系数采用 WMO 推荐值 a=17.62, b=243.12℃，
    在 -45~60℃ 区间精度约 ±0.35℃。

    Args:
        temp_c: 气温（摄氏度）。
        humidity_pct: 相对湿度（百分比，0-100）。

    Returns:
        露点温度（摄氏度，float）；输入无效时返回 None。
    """
    t = weather_number(temp_c)
    rh = weather_number(humidity_pct)
    if t is None or rh is None or t <= -243.12:
        return None
    # 湿度夹紧到合理区间，湿度为 0 会导致 math.log(0) 抛 ValueError，必须防住。
    rh = min(100.0, max(1.0, rh))
    a, b = 17.62, 243.12
    alpha = math.log(rh / 100.0) + a * (t / (b + t))
    denom = a - alpha
    if abs(denom) < 1e-9:
        return None
    dew = (b * alpha) / denom
    return round(dew, 1)


def calc_stargazing_index(weather_data, moon_phase=None, sun_altitude=None,
                          moon_altitude=None, aqi_pm25=None, pop=None, dew_point=None,
                          *, light_pollution=None):
    """计算观星指数（0-100，越高越适合观星）。

    逐项从 100 分起扣分，最终截断到 0-100 并按阈值返回 (score, desc, color, breakpoints)。

    Args:
        weather_data: OWM 实况天气 dict（clouds/visibility/main.humidity/wind/rain/snow 等）。
        moon_phase: 月相 dict（含 phase/name），为 None 时跳过该项。
        sun_altitude: 太阳高度角（度）。非 None 时量化天文夜/暮光；> -6° 触发封顶。
        moon_altitude: 月亮高度角（度）。< 0 时月亮在地平线下，月光不扣分。
        aqi_pm25: PM2.5 浓度（μg/m³）。非 None 时量化大气透明度；None 时标记未获取。
        pop: 降水概率（0-1）。仅在无实况降水时作为概率分支；None 跳过。
        dew_point: 露点温度（℃）。优先于 weather_data.main.dew_point 用于露点差计算。

    Returns:
        tuple: (score: int, desc: str, color: str, breakpoints: list[tuple])
            breakpoints 每项固定为 (中文因子名, 值文本, 扣分文本)，由 UI 自动渲染。
    """
    if not weather_data or not isinstance(weather_data, dict):
        return 0, "数据不足，暂无评分", "#555A78", []
    if isinstance(weather_data, dict) and "error" in weather_data:
        return 0, "天气数据不可用", "#EF5350", []

    # OpenWeatherMap 在部分站点会把 clouds / main / wind 显式返回 null，
    # 此时 dict.get(key, {}) 得到的是 None 而非默认 {}，后续 .get() 会抛
    # AttributeError 直接掐断整条评分链路（表现为预报页永远停在"加载中"）。
    def _sub(key):
        v = weather_data.get(key)
        return v if isinstance(v, dict) else {}

    def _tidy(f):
        """整数值不显示小数尾巴（避免 "20%" 变成 "20.0%"）。"""
        return int(f) if float(f).is_integer() else round(f, 1)

    observed_cloud = cloud_cover(weather_data)
    clouds = observed_cloud if observed_cloud is not None else 0
    visibility = weather_number(weather_data.get("visibility"))
    humidity = weather_number(_sub("main").get("humidity"))
    wind_speed = weather_number(_sub("wind").get("speed"))
    sun_altitude = weather_number(sun_altitude)
    aqi_pm25 = weather_number(aqi_pm25)
    pop = weather_number(pop)
    if pop is not None:
        pop = min(1.0, max(0.0, pop))
    # 低/中/高云分层（Open-Meteo 提供；OWM 实况没有时为 None）。
    # 低云最挡光，高云多半透光——分层后评分比单一总云量更准。
    cloud_low = weather_number(weather_data.get("cloud_low"), None)
    cloud_mid = weather_number(weather_data.get("cloud_mid"), None)
    cloud_high = weather_number(weather_data.get("cloud_high"), None)

    breakpoints = []
    score = 100

    # 1. 云量 → 非线性扣分（云量是观星的决定性因素，权重最高）
    layers = (cloud_low, cloud_mid, cloud_high)
    complete_layers = all(v is not None and 0 <= v <= 100 for v in layers)
    if complete_layers and observed_cloud is not None:
        # The same part of the sky can contain multiple layers. The effective
        # obscured fraction cannot exceed the provider's total cloud cover.
        clouds = min(observed_cloud, cloud_low + 0.7 * cloud_mid + 0.2 * cloud_high)
    if clouds <= 30:
        cloud_deduct = 0
    elif clouds <= 60:
        factor = (clouds - 30) / 30
        cloud_deduct = factor * 25
    elif clouds < 90:
        factor = (clouds - 60) / 30
        cloud_deduct = 25 + factor * 30
    else:
        factor = min(1.0, (clouds - 90) / 10)
        cloud_deduct = 55 + factor * 15
    cloud_deduct = round(cloud_deduct)
    score -= cloud_deduct
    cloud_txt = f"{_tidy(observed_cloud)}%" if observed_cloud is not None else "未获取"
    if observed_cloud is not None and complete_layers:
        cloud_txt += f"（低{_tidy(cloud_low)}/中{_tidy(cloud_mid)}/高{_tidy(cloud_high)}，估算遮光{_tidy(clouds)}%）"
    breakpoints.append(("云量", cloud_txt,
                        f"{cloud_deduct:.0f}" if observed_cloud is not None else "0"))

    # 2. 能见度
    if visibility is None or visibility < 0:
        vis_deduct, vis_label = 0, "未获取"
    elif visibility < 1000:
        vis_deduct = 30
        vis_label = "< 1km"
    elif visibility < 5000:
        vis_deduct = 15
        vis_label = "1-5km"
    elif visibility < 10000:
        vis_deduct = 5
        vis_label = "5-10km"
    else:
        vis_deduct = 0
        vis_label = "≥ 10km"
    score -= vis_deduct
    breakpoints.append(("能见度", vis_label, str(vis_deduct)))

    # 3. 湿度
    if humidity is None or not 0 <= humidity <= 100:
        breakpoints.append(("湿度", "未获取", "0"))
    elif humidity > 80:
        humid_deduct = 10
        score -= humid_deduct
        breakpoints.append(("湿度", f"{_tidy(humidity)}%", str(humid_deduct)))
    else:
        breakpoints.append(("湿度", f"{_tidy(humidity)}%", "0"))

    # 4. 月相
    if isinstance(moon_phase, dict):
        mp = min(1.0, max(0.0, weather_number(moon_phase.get("phase"), 0.0)))
        moon_factor = abs(mp - 0.5) * 2
        moon_penalty = int((1 - moon_factor) * 15)
        # 月亮在地平线下时不产生光污染，月光不挡光
        if isinstance(moon_altitude, (int, float)) and not isinstance(moon_altitude, bool) \
                and moon_altitude < 0:
            moon_penalty = 0
        score -= moon_penalty
        breakpoints.append(("月相", moon_phase.get("name", "?"), str(moon_penalty)))

    # 5. 风速
    if wind_speed is None or wind_speed < 0:
        wind_deduct, wind_label = 0, "未获取"
    elif wind_speed > 15:
        wind_deduct = 15
        wind_label = "> 15m/s"
    elif wind_speed > 10:
        wind_deduct = 5
        wind_label = "10-15m/s"
    else:
        wind_deduct = 0
        wind_label = f"{_tidy(wind_speed)} m/s"
    score -= wind_deduct
    breakpoints.append(("风速", wind_label, str(wind_deduct)))

    # 6. 光污染
    from app.config import config
    light_level = config.light_pollution
    light_deduct = LIGHT_POLUTION_PENALTIES.get(light_level, 15)
    if light_pollution is not None:
        light_level = "观测点估算"
        light_deduct = min(100, max(0, int(light_pollution)))
    score -= light_deduct
    breakpoints.append(("光污染", light_level, str(light_deduct)))

    # 7. 太阳高度 / 天文夜（最关键的观星前提）
    if sun_altitude is not None:
        if sun_altitude < -18:
            sun_deduct, sun_label = 0, "天文夜(全黑)"
        elif sun_altitude < -12:
            sun_deduct, sun_label = 10, "航海暮光"
        elif sun_altitude < -6:
            sun_deduct, sun_label = 25, "暮光"
        else:
            sun_deduct, sun_label = 45, "白昼/民用暮光"
        score -= sun_deduct
        breakpoints.append(("太阳高度", sun_label, str(sun_deduct)))

    # 8. 降水（实况优先，pop 为可选概率）
    rain_1h = weather_number(_sub("rain").get("1h"), 0)
    snow_1h = weather_number(_sub("snow").get("1h"), 0)
    if rain_1h > 0 or snow_1h > 0 or weather_number(weather_data.get("precipitation_mm"), 0) > 0:
        precip_deduct, precip_label = 45, "正在降水"
    elif pop is not None:
        if pop >= 0.6:
            precip_deduct, precip_label = 30, f"{int(pop*100)}%"
        elif pop >= 0.3:
            precip_deduct, precip_label = 15, f"{int(pop*100)}%"
        else:
            precip_deduct, precip_label = 0, f"{int(pop*100)}%"
    else:
        precip_deduct, precip_label = 0, "无"
    score -= precip_deduct
    breakpoints.append(("降水", precip_label, str(precip_deduct)))

    # 9. 露点差（防结露，temp 与 dew_point 都可用才扣分）
    temp = weather_number(_sub("main").get("temp"))
    dp = weather_number(dew_point)
    if dp is None:
        dp = weather_number(_sub("main").get("dew_point"))
    if dp is None:
        hum = weather_number(_sub("main").get("humidity"))
        if hum is not None and 0 <= hum <= 100:
            dp = calc_dew_point(temp, hum)
    if temp is not None and dp is not None:
        spread = temp - dp
        if spread < 2:
            dew_deduct = 10
        elif spread < 4:
            dew_deduct = 5
        else:
            dew_deduct = 0
        score -= dew_deduct
        breakpoints.append(("露点差", f"{spread:.1f}℃", str(dew_deduct)))
    else:
        breakpoints.append(("露点差", "--", "0"))

    # 10. 大气透明度 / AQI（aqi_pm25 由调用方经 get_air_pollution 获取）
    if aqi_pm25 is not None:
        if aqi_pm25 > 150:
            aqi_deduct, aqi_label = 20, "重度污染"
        elif aqi_pm25 > 75:
            aqi_deduct, aqi_label = 12, "中度污染"
        elif aqi_pm25 > 35:
            aqi_deduct, aqi_label = 5, "轻度污染"
        else:
            aqi_deduct, aqi_label = 0, "优"
        score -= aqi_deduct
        breakpoints.append(("大气透明度", aqi_label, str(aqi_deduct)))
    else:
        breakpoints.append(("大气透明度", "未获取", "0"))

    score = max(0, min(100, int(score)))

    # 云量硬封顶：乌云密布（≥90%）时，无论其他条件多好都不可观星
    if clouds >= 90 and score > 15:
        score = 15
        breakpoints.append(("云量封顶", "≥90% 阴天", "不建议"))

    # 天文夜硬封顶：天空未全黑（太阳高度高于 -6°）时，无论其他条件多好都不建议观星
    if sun_altitude is not None and sun_altitude >= -6 and score > 15:
        score = 15
        breakpoints.append(("天文夜封顶", "天空未全黑", "不建议"))

    if observed_cloud is None:
        return 0, "云量缺测，暂无评分", "#555A78", breakpoints
    if score >= 80:
        return score, "🌟 绝佳！今晚超适合观星", "#FFD700", breakpoints
    elif score >= 60:
        return score, "👍 适宜观星", "#4CAF50", breakpoints
    elif score >= 40:
        return score, "🌤 一般，可以试试", "#FFA726", breakpoints
    elif score >= 20:
        return score, "☁️ 云量较多，不太推荐", "#EF5350", breakpoints
    else:
        return score, "🌧 天气不佳，不建议观星", "#EF5350", breakpoints
