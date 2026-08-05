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


def get_weather(timeout: int = 20):
    """获取当前天气。无密钥或网络失败均返回错误字典。"""
    key = config.api_keys.get("openweather")
    if not key:
        return {"error": "no_key"}
    params = {
        "lat": config.latitude, "lon": config.longitude,
        "appid": key, "units": "metric", "lang": "zh_cn",
    }
    return cached_get(WEATHER_URL, params, timeout=timeout, ttl=WEATHER_TTL)


def get_forecast(timeout: int = 20):
    """获取 5 天 / 3 小时间隔预报。"""
    key = config.api_keys.get("openweather")
    if not key:
        return {"error": "no_key"}
    params = {
        "lat": config.latitude, "lon": config.longitude,
        "appid": key, "units": "metric", "lang": "zh_cn", "cnt": 16,
    }
    return cached_get(FORECAST_URL, params, timeout=timeout, ttl=WEATHER_TTL)


def get_air_pollution(timeout: int = 20):
    """获取当前大气污染物浓度（PM2.5 / PM10）。

    用于观星指数中的大气透明度量化。无密钥、网络失败或解析失败均返回错误字典。

    Returns:
        dict: 成功时 ``{"pm2_5": float, "pm10": float}``；失败时 ``{"error": str}``。
    """
    key = config.api_keys.get("openweather")
    if not key:
        return {"error": "no_key"}
    params = {"lat": config.latitude, "lon": config.longitude, "appid": key}
    data = cached_get(AIR_POLLUTION_URL, params, timeout=timeout, ttl=WEATHER_TTL)
    if isinstance(data, dict) and "error" in data:
        return data
    try:
        comp = data["list"][0]["components"]
        return {"pm2_5": comp.get("pm2_5", 0), "pm10": comp.get("pm10", 0)}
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
    if "main" in result or str(result.get("cod", "")) == "200":
        return True, None
    return False, "服务响应异常，请稍后重试"


def check_precipitation(forecast_data, hours=24):
    if not forecast_data or not isinstance(forecast_data, dict):
        return {"has_precip": False, "prob": 0, "desc": "数据不足"}

    if "error" in forecast_data:
        return {"has_precip": False, "prob": 0, "desc": "数据不可用"}

    now = datetime.now().timestamp()
    end = now + hours * 3600
    entries = forecast_data.get("list", [])

    max_pop = 0
    has_rain = False
    has_snow = False
    precip_desc = ""
    total_volume = 0

    for entry in entries:
        if entry.get("dt", 0) > end:
            break

        pop = entry.get("pop") or 0
        max_pop = max(max_pop, pop)

        rain = entry.get("rain", {})
        snow = entry.get("snow", {})
        vol = rain.get("3h", 0) + snow.get("3h", 0)
        total_volume += vol

        weather_list = entry.get("weather", [])
        for w in weather_list:
            main = w.get("main", "")
            if main == "Rain":
                has_rain = True
            elif main == "Snow":
                has_snow = True
                if not precip_desc:
                    precip_desc = w.get("description", "")
            if not precip_desc:
                precip_desc = w.get("description", "")

    has_precip = has_rain or has_snow or max_pop > 0.3

    if has_precip:
        if has_rain and has_snow:
            desc = "雨雪混合"
        elif has_rain:
            desc = "有降雨"
        elif has_snow:
            desc = "有降雪"
        else:
            desc = "可能有降水"
        prob = int(max_pop * 100)
        vol_str = f"{total_volume:.1f}mm" if total_volume > 0 else ""
        parts = [f"{desc} ({prob}%)"]
        if vol_str:
            parts.append(vol_str)
        return {"has_precip": True, "prob": prob, "desc": " ".join(parts)}
    else:
        return {"has_precip": False, "prob": 0, "desc": "无降水"}


WIND_DIRECTIONS = [
    ("北风", 0), ("东北风", 45), ("东风", 90), ("东南风", 135),
    ("南风", 180), ("西南风", 225), ("西风", 270), ("西北风", 315),
]


def wind_direction(deg):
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
    if temp_c is None or humidity_pct is None:
        return None
    try:
        t = float(temp_c)
        rh = float(humidity_pct)
    except (TypeError, ValueError):
        return None
    # 湿度夹紧到合理区间，湿度为 0 会导致 math.log(0) 抛 ValueError，必须防住。
    rh = min(100.0, max(1.0, rh))
    a, b = 17.62, 243.12
    alpha = math.log(rh / 100.0) + (a * t) / (b + t)
    denom = a - alpha
    if abs(denom) < 1e-9:
        return None
    dew = (b * alpha) / denom
    return round(dew, 1)


def calc_stargazing_index(weather_data, moon_phase=None, sun_altitude=None,
                          moon_altitude=None, aqi_pm25=None, pop=None, dew_point=None):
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
    if not weather_data:
        return 50, "数据不足", "#555A78", []
    if isinstance(weather_data, dict) and "error" in weather_data:
        return 0, "天气数据不可用", "#EF5350", []

    # OpenWeatherMap 在部分站点会把 clouds / main / wind 显式返回 null，
    # 此时 dict.get(key, {}) 得到的是 None 而非默认 {}，后续 .get() 会抛
    # AttributeError 直接掐断整条评分链路（表现为预报页永远停在"加载中"）。
    def _sub(key):
        v = weather_data.get(key)
        return v if isinstance(v, dict) else {}

    def _f(v, default):
        if v is None or isinstance(v, bool):
            return default
        try:
            f = float(v)
        except (TypeError, ValueError):
            return default
        return f if f == f and abs(f) != float("inf") else default

    def _tidy(f):
        """整数值不显示小数尾巴（避免 "20%" 变成 "20.0%"）。"""
        return int(f) if float(f).is_integer() else round(f, 1)

    clouds = _f(_sub("clouds").get("all"), 50)
    visibility = _f(weather_data.get("visibility"), 10000)
    humidity = _f(_sub("main").get("humidity"), 50)
    wind_speed = _f(_sub("wind").get("speed"), 0)

    breakpoints = []
    score = 100

    # 1. 云量 → 非线性扣分（云量是观星的决定性因素，权重最高）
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
    breakpoints.append(("云量", f"{_tidy(clouds)}%", f"{cloud_deduct:.0f}"))

    # 2. 能见度
    if visibility < 1000:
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
        vis_label = "> 10km"
    score -= vis_deduct
    breakpoints.append(("能见度", vis_label, str(vis_deduct)))

    # 3. 湿度
    if humidity > 80:
        humid_deduct = 10
        score -= humid_deduct
        breakpoints.append(("湿度", f"{_tidy(humidity)}%", str(humid_deduct)))
    else:
        breakpoints.append(("湿度", f"{_tidy(humidity)}%", "0"))

    # 4. 月相
    if isinstance(moon_phase, dict):
        mp = _f(moon_phase.get("phase"), 0.0)
        moon_factor = abs(mp - 0.5) * 2
        moon_penalty = int((1 - moon_factor) * 15)
        # 月亮在地平线下时不产生光污染，月光不挡光
        if isinstance(moon_altitude, (int, float)) and not isinstance(moon_altitude, bool) \
                and moon_altitude < 0:
            moon_penalty = 0
        score -= moon_penalty
        breakpoints.append(("月相", moon_phase.get("name", "?"), str(moon_penalty)))

    # 5. 风速
    if wind_speed > 15:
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
    rain = weather_data.get("rain") or {}
    snow = weather_data.get("snow") or {}
    rain_1h = rain.get("1h", 0) if isinstance(rain, dict) else 0
    snow_1h = snow.get("1h", 0) if isinstance(snow, dict) else 0
    if rain_1h > 0 or snow_1h > 0:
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
    temp = _sub("main").get("temp")
    dp = dew_point
    if dp is None:
        dp = _sub("main").get("dew_point")
    if dp is None:
        dp = calc_dew_point(temp, _sub("main").get("humidity"))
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
    if sun_altitude is not None and sun_altitude > -6 and score > 15:
        score = 15
        breakpoints.append(("天文夜封顶", "天空未全黑", "不建议"))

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
