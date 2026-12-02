import math
import threading
from dataclasses import dataclass

from app.config import config
from app.api.client import get_session

CITIES = [
    ("北京", 39.9042, 116.4074), ("上海", 31.2304, 121.4737),
    ("广州", 23.1291, 113.2644), ("深圳", 22.5431, 114.0579),
    ("杭州", 30.2741, 120.1551), ("成都", 30.5728, 104.0668),
    ("武汉", 30.5928, 114.3055), ("南京", 32.0603, 118.7969),
    ("重庆", 29.4316, 106.9123), ("西安", 34.3416, 108.9398),
    ("天津", 39.1252, 117.1908), ("苏州", 31.2990, 120.5853),
    ("长沙", 28.2282, 112.9388), ("郑州", 34.7466, 113.6253),
    ("东莞", 23.0208, 113.7518), ("青岛", 36.0671, 120.3826),
    ("沈阳", 41.8057, 123.4315), ("昆明", 25.0389, 102.7183),
    ("大连", 38.9140, 121.6147), ("厦门", 24.4798, 118.0894),
    ("哈尔滨", 45.8038, 126.5350), ("济南", 36.6512, 116.9972),
    ("福州", 26.0745, 119.2965), ("合肥", 31.8206, 117.2272),
    ("长春", 43.8171, 125.3235), ("贵阳", 26.4670, 106.6300),
    ("南宁", 22.8170, 108.3665), ("太原", 37.8706, 112.5509),
    ("南昌", 28.6829, 115.8580), ("石家庄", 38.0428, 114.5149),
    ("呼和浩特", 40.8422, 111.7498), ("乌鲁木齐", 43.8256, 87.6168),
    ("拉萨", 29.6500, 91.1000), ("兰州", 36.0611, 103.8343),
    ("西宁", 36.6232, 101.7801), ("银川", 38.4872, 106.2309),
    ("海口", 20.0440, 110.3493), ("台北", 25.0330, 121.5654),
    ("香港", 22.3193, 114.1694), ("澳门", 22.1987, 113.5439),
]


class LocationUnavailable(Exception):
    """A location request produced no usable observation site."""


@dataclass(frozen=True)
class LocationFix:
    city: str
    latitude: float
    longitude: float
    source: str
    utc_offset_minutes: int | None = None
    accuracy_m: float | None = None
    address: str = ""

    def description(self):
        if self.accuracy_m is None:
            return self.source
        return f"{self.source} · 系统估计精度 {self.accuracy_m:,.0f} 米"


def validate_coords(lat, lon):
    def valid(value, limit):
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and -limit <= value <= limit)

    if not valid(lat, 90) or not valid(lon, 180):
        raise LocationUnavailable("定位服务返回的经纬度无效")
    return float(lat), float(lon)


def ip_estimate(city, latitude, longitude, vpn_safe=True):
    """Return only a candidate. Never send observer coordinates or change preferences."""
    try:
        # Keep the configured network route. Retrying a failed proxy directly
        # would locate a different egress and disclose its address.
        response = get_session().get("https://ipwho.is/", params={
            "fields": "success,country_code,region,city,latitude,longitude,timezone",
        }, timeout=(4, 6), allow_redirects=False)
        response.raise_for_status()
        data = response.json()
    except (OSError, ValueError) as exc:
        raise LocationUnavailable("IP 估算服务不可用，请检查网络或手动输入坐标") from exc
    if not isinstance(data, dict) or data.get("success") is not True:
        raise LocationUnavailable("IP 估算服务未返回位置")
    lat, lon = validate_coords(data.get("latitude"), data.get("longitude"))
    cc = data.get("country_code")
    if not isinstance(cc, str) or len(cc) != 2 or not cc.isalpha():
        raise LocationUnavailable("IP 估算服务未返回有效的国家或地区")
    if vpn_safe and cc.upper() not in ("CN", "HK", "MO", "TW"):
        if city in get_city_names() or 18 <= latitude <= 54 and 73 <= longitude <= 135:
            raise LocationUnavailable("网络出口位于境外，可能正在使用 VPN 或代理，请核对并手动输入坐标")
    region, ip_city = (v.strip()[:120] if isinstance(v, str) else ""
                       for v in (data.get("region"), data.get("city")))
    timezone = data.get("timezone")
    seconds = timezone.get("offset") if isinstance(timezone, dict) else None
    offset = (seconds // 60 if type(seconds) is int and -50400 <= seconds <= 50400
              and seconds % 60 == 0 else None)
    return LocationFix(_find_nearest_city(lat, lon) or ip_city or "IP 估算地点",
                       lat, lon, "IP 出口估算", offset,
                       address=" · ".join(dict.fromkeys(v for v in (region, ip_city) if v)))


def saved_location_detail():
    info = config.pro_settings.get("observation_location")
    if (isinstance(info, dict) and info.get("city") == config.city_name
            and info.get("latitude") == config.latitude and info.get("longitude") == config.longitude):
        return {key: value for key in ("description", "address")
                if isinstance(value := info.get(key), str)}
    return {}


def get_full_address():
    """Only show an address returned for the observation site the user accepted."""
    return saved_location_detail().get("address") or None


# Compatibility for scripts using the legacy tuple API. Keep status per caller.
_legacy = threading.local()


def get_location_warning():
    return getattr(_legacy, "warning", "")


def last_location_succeeded():
    return getattr(_legacy, "ok", False)


def auto_detect_location(vpn_safe=True):
    try:
        fix = ip_estimate(config.city_name, config.latitude, config.longitude, vpn_safe)
    except LocationUnavailable as exc:
        _legacy.ok, _legacy.warning = False, str(exc)
        return None, config.latitude, config.longitude
    _legacy.ok, _legacy.warning = True, ""
    return fix.city, fix.latitude, fix.longitude


def _find_nearest_city(lat, lon):
    best = None
    best_dist_km = 500.0
    for name, clat, clon in CITIES:
        lat1, lon1 = math.radians(lat), math.radians(lon)
        lat2, lon2 = math.radians(clat), math.radians(clon)
        dlat, dlon = lat2 - lat1, lon2 - lon1
        a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
        c = 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))
        dist_km = 6371 * c
        if dist_km < best_dist_km:
            best = name
            best_dist_km = dist_km
    return best if best_dist_km < 50.0 else None


def get_city_names():
    return [c[0] for c in CITIES]


def get_coords(city_name):
    for name, lat, lon in CITIES:
        if name == city_name:
            return lat, lon
    return config.latitude, config.longitude


OBSERVATION_SITES = {
    "北京": [("雾灵山天文台", 120, "暗空区", "🐉"), ("延庆华海天文农庄", 90, "乡村", "🌾"), ("国家天文台兴隆站", 150, "暗空区", "🔭")],
    "上海": [("崇明东滩", 60, "乡村", "🌿"), ("南汇嘴", 70, "郊区", "🌊"), ("天荒坪", 230, "暗空区", "⛰️")],
    "广州": [("从化阿婆六", 100, "乡村", "🌄"), ("佛山高明茶山", 80, "乡村", "🍵"), ("肇庆鼎湖山", 110, "乡村", "🌲")],
    "深圳": [("大鹏半岛", 60, "乡村", "🏝️"), ("西涌天文台", 65, "乡村", "🔭"), ("南澳", 55, "郊区", "🌅")],
    "杭州": [("天荒坪", 80, "暗空区", "⛰️"), ("大明山", 100, "乡村", "🌄"), ("莫干山", 90, "乡村", "🏔️")],
    "成都": [("龙泉山", 40, "郊区", "🌄"), ("四姑娘山", 200, "暗空区", "🏔️"), ("峨眉山", 150, "乡村", "⛰️")],
    "武汉": [("木兰山", 60, "乡村", "🌲"), ("九宫山", 200, "暗空区", "⛰️"), ("大别山", 180, "乡村", "🏔️")],
    "南京": [("紫金山天文台", 15, "郊区", "🔭"), ("盱眙天文台", 120, "乡村", "🌾"), ("老山", 30, "郊区", "🌲")],
    "重庆": [("南山", 15, "郊区", "🌄"), ("仙女山", 200, "乡村", "🏔️"), ("金佛山", 180, "暗空区", "⛰️")],
    "西安": [("翠华山", 40, "乡村", "🌲"), ("太白山", 120, "暗空区", "🏔️"), ("骊山", 30, "郊区", "🌅")],
    "天津": [("盘山", 110, "乡村", "⛰️"), ("蓟州九山顶", 130, "乡村", "🌲"), ("北大港湿地", 60, "乡村", "🌾")],
    "苏州": [("西山", 40, "郊区", "🏝️"), ("东山", 45, "郊区", "🌾"), ("太湖", 35, "郊区", "🌊")],
    "长沙": [("岳麓山", 10, "郊区", "🍁"), ("大围山", 150, "暗空区", "⛰️"), ("黑麋峰", 35, "郊区", "🌄")],
    "郑州": [("嵩山", 70, "乡村", "⛰️"), ("云台山", 90, "乡村", "🏔️"), ("黄河湿地", 40, "郊区", "🌾")],
    "东莞": [("银瓶山", 50, "乡村", "🌲"), ("大岭山", 30, "郊区", "🌳"), ("松山湖", 25, "郊区", "🌊")],
    "青岛": [("崂山", 30, "乡村", "⛰️"), ("即墨田横岛", 80, "乡村", "🏝️"), ("灵山岛", 60, "暗空区", "🏝️")],
    "沈阳": [("棋盘山", 30, "郊区", "♟️"), ("本溪大石湖", 120, "乡村", "🌲"), ("鞍山千山", 90, "乡村", "⛰️")],
    "昆明": [("云南天文台", 12, "郊区", "🔭"), ("抚仙湖", 80, "暗空区", "🌊"), ("丽江高美古", 500, "暗空区", "🔭")],
    "大连": [("大黑山", 35, "乡村", "⛰️"), ("旅顺老铁山", 50, "乡村", "🌅"), ("金石滩", 55, "郊区", "🏝️")],
    "厦门": [("鼓浪屿", 5, "郊区", "🏝️"), ("漳州镇海角", 80, "乡村", "🌊"), ("武夷山", 350, "暗空区", "⛰️")],
    "哈尔滨": [("太阳岛", 15, "郊区", "☀️"), ("帽儿山", 90, "乡村", "⛰️"), ("五大连池", 350, "暗空区", "🌋")],
    "济南": [("千佛山", 8, "郊区", "⛰️"), ("泰山", 70, "乡村", "🏔️"), ("红叶谷", 40, "郊区", "🍁")],
    "福州": [("鼓岭", 20, "郊区", "🌲"), ("平潭岛", 120, "乡村", "🏝️"), ("武夷山", 280, "暗空区", "⛰️")],
    "合肥": [("紫蓬山", 25, "郊区", "🌲"), ("巢湖姥山", 50, "乡村", "🌊"), ("黄山", 280, "暗空区", "🏔️")],
    "长春": [("净月潭", 20, "郊区", "🌲"), ("长白山", 380, "暗空区", "🏔️"), ("莲花山", 35, "郊区", "🌄")],
    "贵阳": [("黔灵山", 10, "郊区", "🌲"), ("花溪", 20, "郊区", "🌊"), ("荔波茂兰", 280, "暗空区", "🌳")],
    "南宁": [("青秀山", 10, "郊区", "🌴"), ("大明山", 100, "暗空区", "⛰️"), ("德天瀑布", 200, "乡村", "🌊")],
    "太原": [("天龙山", 30, "乡村", "🐉"), ("晋祠", 25, "郊区", "🏛️"), ("五台山", 200, "暗空区", "⛰️")],
    "南昌": [("梅岭", 15, "郊区", "🌲"), ("庐山", 120, "暗空区", "⛰️"), ("三清山", 280, "暗空区", "🏔️")],
    "石家庄": [("苍岩山", 60, "乡村", "⛰️"), ("嶂石岩", 90, "乡村", "🗻"), ("西柏坡", 70, "乡村", "🌄")],
    "呼和浩特": [("大青山", 25, "乡村", "⛰️"), ("希拉穆仁草原", 120, "暗空区", "🌾"), ("响沙湾", 200, "暗空区", "🏜️")],
    "乌鲁木齐": [("南山牧场", 60, "暗空区", "🐑"), ("天山天池", 110, "暗空区", "🏔️"), ("达坂城", 90, "暗空区", "🌄")],
    "拉萨": [("色拉寺后山", 8, "暗空区", "🏔️"), ("纳木错", 200, "暗空区", "🌊"), ("羊八井", 90, "暗空区", "♨️")],
    "兰州": [("白塔山", 5, "郊区", "🏯"), ("兴隆山", 45, "乡村", "⛰️"), ("刘家峡", 80, "乡村", "🌊")],
    "西宁": [("湟中塔尔寺", 25, "乡村", "🏛️"), ("青海湖", 150, "暗空区", "🌊"), ("祁连山", 280, "暗空区", "🏔️")],
    "银川": [("贺兰山", 40, "暗空区", "⛰️"), ("沙湖", 50, "乡村", "🌊"), ("西夏王陵", 30, "乡村", "🏛️")],
    "海口": [("火山口公园", 15, "郊区", "🌋"), ("文昌航天城", 70, "乡村", "🚀"), ("五指山", 220, "暗空区", "⛰️")],
    "台北": [("阳明山", 15, "郊区", "🌋"), ("合欢山", 300, "暗空区", "🏔️"), ("玉山", 350, "暗空区", "⛰️")],
    "香港": [("麦理浩径", 30, "乡村", "🥾"), ("大屿山", 30, "乡村", "🏝️"), ("西贡", 25, "郊区", "🌊")],
    "澳门": [("路环", 10, "郊区", "🏝️"), ("氹仔", 8, "郊区", "🎰"), ("黑沙海滩", 12, "郊区", "🏖️")],
}


def get_nearby_sites(city_name=None):
    """Return nearby observation sites for a city, or all if city not found."""
    if city_name is None:
        city_name = config.city_name
    return OBSERVATION_SITES.get(city_name, [])[:4]
