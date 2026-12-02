import math
import re
import threading
import time
from datetime import datetime
from typing import Optional

from app.config import config
from app.core.time_utils import site_now
from app.api.client import cached_get, get_wiki_session

A = 6378137.0
E2 = 0.00669437999
AIRCRAFT_CACHE = []
AIRCRAFT_CACHE_TIME = 0
AIRCRAFT_CACHE_KEY = None
AIRCRAFT_STATUS = "idle"   # idle / ok / empty / error
AIRCRAFT_REG_CACHE = {}
_CACHE_LOCK = threading.Lock()
OPENSKY_URL = "https://opensky-network.org/api/states/all"

# Code-only labels describe the designator family (FAA Order JO 7360.1K, Appendix A).
ICAO_TYPE_NAMES = {
    # Boeing
    "B732": "波音 737-200", "B733": "波音 737-300", "B734": "波音 737-400",
    "B735": "波音 737-500", "B736": "波音 737-600", "B737": "波音 737-700",
    "B738": "波音 737-800", "B739": "波音 737-900", "B37M": "波音 737 MAX 7",
    "B38M": "波音 737 MAX 8", "B39M": "波音 737 MAX 9", "B3XM": "波音 737 MAX 10",
    "B741": "波音 747-100", "B742": "波音 747-200", "B743": "波音 747-300",
    "B744": "波音 747-400", "B748": "波音 747-8",
    "B752": "波音 757-200", "B753": "波音 757-300",
    "B762": "波音 767-200", "B763": "波音 767-300", "B764": "波音 767-400",
    "B772": "波音 777-200", "B773": "波音 777-300", "B77L": "波音 777-200LR / 777F",
    "B77W": "波音 777-300ER", "B778": "波音 777-8", "B779": "波音 777-9",
    "B788": "波音 787-8", "B789": "波音 787-9",
    "B78X": "波音 787-10",
    "BCS1": "空客 A220-100", "BCS3": "空客 A220-300",
    "BE20": "比奇 King Air 200 系列",
    # Airbus
    "A318": "空客 A318", "A319": "空客 A319", "A320": "空客 A320",
    "A321": "空客 A321", "A20N": "空客 A320neo", "A21N": "空客 A321neo",
    "A19N": "空客 A319neo",
    "A332": "空客 A330-200", "A333": "空客 A330-300",
    "A337": "空客 A330-700", "A338": "空客 A330-800", "A339": "空客 A330-900",
    "A342": "空客 A340-200", "A343": "空客 A340-300", "A345": "空客 A340-500",
    "A346": "空客 A340-600",
    "A359": "空客 A350-900", "A35K": "空客 A350-1000",
    "A388": "空客 A380-800",
    # Embraer
    "E135": "巴西航空 ERJ 135", "E145": "巴西航空 ERJ 145",
    "E170": "巴西航空 E170", "E75L": "巴西航空 E175", "E75S": "巴西航空 E175",
    "E190": "巴西航空 E190", "E195": "巴西航空 E195",
    "E290": "巴西航空 E190-E2", "E295": "巴西航空 E195-E2",
    # Bombardier / Mitsubishi
    "CRJ2": "庞巴迪 CRJ-200", "CRJ7": "庞巴迪 CRJ-700",
    "CRJ9": "庞巴迪 CRJ-900", "CRJX": "庞巴迪 CRJ-1000",
    "DH8A": "庞巴迪 Dash 8 Q100", "DH8B": "庞巴迪 Dash 8 Q200",
    "DH8C": "庞巴迪 Dash 8 Q300", "DH8D": "庞巴迪 Dash 8 Q400",
    "CL60": "庞巴迪 挑战者 600 系列",
    "GLF4": "湾流 G-IV 系列", "GLF5": "湾流 G-V 系列",
    "GLF6": "湾流 G650",
    # COMAC
    "C919": "中国商飞 C919", "ARJ1": "中国商飞 ARJ21", "AJ27": "中国商飞 ARJ21",
    # ATR
    "AT43": "ATR 42-300", "AT45": "ATR 42-500",
    "AT72": "ATR 72-200", "AT73": "ATR 72-500", "AT75": "ATR 72-500", "AT76": "ATR 72-600",
    # Tupolev / Ilyushin / Antonov
    "T154": "图波列夫 Tu-154", "T204": "图波列夫 Tu-204",
    "IL76": "伊尔 Il-76", "IL96": "伊尔 Il-96",
    "AN12": "安东诺夫 An-12", "AN24": "安东诺夫 An-24",
    "AN26": "安东诺夫 An-26", "AN28": "安东诺夫 An-28",
    "AN72": "安东诺夫 An-72 / An-74 系列",
    "A140": "An-140 系列", "A148": "安东诺夫 An-148",
    "SU95": "苏霍伊 SSJ100/SSJ-95",
    "MC21": "伊尔库特 MC-21",
    # Others
    "F50": "福克 50", "F70": "福克 70", "F100": "福克 100",
    "C130": "洛克希德 C-130 大力神",
    "A124": "安东诺夫 An-124 鲁斯兰",
    "A225": "安东诺夫 An-225 梦幻",
    "E35L": "巴西航空 莱格赛 600/650",
    "E50P": "巴西航空 飞鸿 100", "E55P": "巴西航空 飞鸿 300",
    "PA24": "派珀 PA-24 科曼奇", "PA27": "PA-23 Aztec 系列",
    "C172": "塞斯纳 172", "C182": "塞斯纳 182",
    "C208": "塞斯纳 208 大篷车",
}

CALLSIGN_AIRLINE = {
    "CCA": ("中国国航", "A320/737系列"), "CES": ("中国东航", "A320/737系列"),
    "CSN": ("中国南航", "A320/737系列"), "CSC": ("四川航空", "A320系列"),
    "CSZ": ("深圳航空", "737系列"), "CHH": ("海南航空", "737/787系列"),
    "CXA": ("厦门航空", "737系列"), "DKH": ("吉祥航空", "A320系列"),
    "OKA": ("奥凯航空", "737系列"), "CUA": ("中国联航", "737系列"),
    "TBA": ("西藏航空", "A319"), "GCR": ("天津航空", "E190"),
    "KNA": ("昆明航空", "737系列"), "RLH": ("瑞丽航空", "737系列"),
    "UEA": ("成都航空", "A320/ARJ21"), "EPA": ("河北航空", "737系列"),
    "HXA": ("华夏航空", "A320/CRJ9"), "CQN": ("重庆航空", "A320系列"),
    "DAL": ("达美航空", "717/737系列"), "UAL": ("美联航", "737/777系列"),
    "AAL": ("美国航空", "737/787系列"), "SWA": ("西南航空", "737系列"),
    "BAW": ("英国航空", "A380/777系列"), "AFR": ("法国航空", "A320/A380"),
    "DLH": ("汉莎航空", "A320/A380"), "SIA": ("新加坡航空", "A350/A380"),
    "CPA": ("国泰航空", "A330/777系列"), "HDA": ("港龙航空", "A330系列"),
    "CAL": ("中华航空", "A350/777系列"), "EVA": ("长荣航空", "777/787系列"),
    "JAL": ("日本航空", "737/787系列"), "ANA": ("全日空", "737/787系列"),
    "KAL": ("大韩航空", "737/787系列"), "QFA": ("澳洲航空", "A330/787系列"),
    "THY": ("土耳其航空", "A320/777系列"), "KLM": ("荷兰皇家航空", "737/777系列"),
    "MAS": ("马来西亚航空", "737/A330"), "UAE": ("阿联酋航空", "A380/777系列"),
    "ETD": ("阿提哈德航空", "777/787系列"), "QTR": ("卡塔尔航空", "A350/777系列"),
    "HVN": ("越南航空", "A320/A350"), "FIN": ("芬兰航空", "A320/A350系列"),
    "SAS": ("北欧航空", "A320/A330"), "RYR": ("瑞安航空", "737-800"),
    "EZY": ("易捷航空", "A320系列"), "WJA": ("西捷航空", "737系列"),
    "ACA": ("加拿大航空", "A320/777系列"), "AVA": ("哥伦比亚航空", "A320系列"),
    "LAN": ("智利航空", "A320/787系列"), "TAM": ("巴西航空", "A320系列"),
    "AMX": ("墨西哥航空", "737/787系列"), "ETH": ("埃塞俄比亚航空", "737/787系列"),
    "KQA": ("肯尼亚航空", "737/787系列"), "UZB": ("乌兹别克航空", "A320/767系列"),
    "AAR": ("韩亚航空", "A320/777系列"), "ABW": ("阿拉伯航空", "A320系列"),
    "AFL": ("俄罗斯航空", "A320/777系列"), "AGN": ("爱尔兰航空", "A320/A330系列"),
    "AIQ": ("泰国亚航", "A320系列"), "AIC": ("印度航空", "A320/777系列"),
    "ALK": ("斯里兰卡航空", "A320/A330系列"),
    "AUA": ("奥地利航空", "A320/777系列"), "AZA": ("意大利航空", "A320/A330系列"),
    "BER": ("柏林航空", "A320系列"), "BMC": ("孟加拉航空", "737系列"),
    "BOX": ("北欧大西洋", "787系列"), "BRU": ("白俄罗斯航空", "737系列"),
    "BTK": ("巴泽航空", "A320系列"), "CAB": ("柬埔寨航空", "A320系列"),
    "CCD": ("中国货运航空", "777F系列"), "CDG": ("山东航空", "737系列"),
    "CFE": ("英国东方航空", "E195"),
    "CI": ("中华航空", "A350/777系列"),
    "CKK": ("中国货运邮政", "737F系列"), "CLH": ("汉莎城市航空", "CRJ/E190"),
    "CRA": ("香港快运航空", "A320系列"), "CRK": ("香港航空", "A320/A330系列"),
    "CSA": ("捷克航空", "A320系列"),
    "CTN": ("克罗地亚航空", "A320系列"),
    "CYC": ("中国邮政航空", "737F系列"),
    "DAH": ("阿尔及利亚航空", "A330/737系列"),
    "DNL": ("荷兰精神航空", "A320系列"),
    "DSM": ("哥伦比亚航空", "A320系列"), "DST": ("天西航空", "E175系列"),
    "EAI": ("爱尔兰航空", "A320系列"), "EAL": ("美国东方航空", "737/767系列"),
    "ELB": ("欧罗巴航空", "737/787系列"), "ELY": ("以色列航空", "737/777系列"),
    "EMI": ("阿联酋航空水运", "水上飞机"), "ENY": ("环境航空", "E175系列"),
    "EWG": ("欧翼航空", "A320/A330系列"),
    "EXS": ("捷特2航空", "737系列"),
    "FAB": ("日本亚洲航空", "A320系列"), "FFM": ("LATAM货运", "767F系列"),
    "FJI": ("斐济航空", "A330/737系列"),
    "FLI": ("大西洋航空", "737系列"), "FWI": ("加勒比航空", "A330/A350系列"),
    "GAL": ("波罗的海航空", "A220系列"), "GBA": ("大湾区航空", "737系列"),
    "GIA": ("印尼鹰航", "A330/777系列"),
    "GJT": ("捷星航空", "A320/787系列"), "GOJ": ("日本捷星航空", "A320系列"),
    "GOW": ("春秋航空", "A320系列"), "GRE": ("捷星太平洋", "A320系列"),
    "GWL": ("海湾航空", "A320/787系列"), "HAL": ("夏威夷航空", "A330/A321"),
    "HLN": ("海南航空", "737/787系列"),
    "HKE": ("香港快运", "A320系列"), "HKX": ("香港航空", "A320/A330系列"),
    "IAD": ("阿斯塔纳航空", "A320/787系列"), "IBE": ("伊比利亚航空", "A320/A330系列"),
    "ICE": ("冰岛航空", "737/757系列"), "IGO": ("靛蓝航空", "A320系列"),
    "IRA": ("伊朗航空", "A320/A330系列"), "IRM": ("马汉航空", "A310/A340系列"),
    "JBU": ("捷蓝航空", "A220/A320系列"),
    "JJA": ("济州航空", "737系列"), "JNA": ("真航空", "737系列"),
    "JST": ("捷星航空", "A320/787系列"),
    "KAR": ("哈萨克航空", "A320/E190"),
    "KZR": ("阿斯塔纳航空", "A320/787系列"), "LAL": ("LATAM智利", "A320/787系列"),
    "LDA": ("拉达姆航空", "737系列"),
    "LGL": ("卢森堡航空", "737系列"), "LHA": ("莱比锡航空", "737系列"),
    "LKA": ("拉基亚航空", "737系列"), "LLR": ("靛蓝航空", "A320系列"),
    "LNE": ("拉美航空", "A320系列"), "LOT": ("波兰航空", "737/787系列"),
    "LPE": ("秘鲁航空", "A320系列"), "LRC": ("哥伦比亚航空", "A320系列"),
    "LYN": ("Lynx航空", "737系列"),
    "MDA": ("中华航空货运", "747F系列"), "MEA": ("中东航空", "A320/A330系列"),
    "MGL": ("蒙古航空", "737系列"), "MGO": ("蒙古航空货运", "737F系列"),
    "MHD": ("马航货运", "A330F系列"), "MKA": ("毛里求斯航空", "A330/A350"),
    "MLR": ("马尔代夫航空", "A320系列"), "MMA": ("缅甸航空", "A320/737系列"),
    "MNA": ("蒙古航空", "737系列"), "MON": ("蒙古航空", "737系列"),
    "MPE": ("马来西亚飞萤", "ATR72"), "MSR": ("埃及航空", "A320/777系列"),
    "MXA": ("墨西哥航空", "737/787系列"), "MYA": ("缅甸国际航空", "A320系列"),
    "NKS": ("精神航空", "A320系列"), "NMA": ("新几内亚航空", "737/787系列"),
    "NOK": ("飞鸟航空", "737系列"), "NXA": ("北欧航空", "A320系列"),
    "OAL": ("奥林匹克航空", "A320系列"), "OAV": ("柬埔寨竹航空", "A320系列"),
    "OMA": ("阿曼航空", "737/787系列"), "ONE": ("ONE航空", "737系列"),
    "OZN": ("OZ航空", "737系列"), "PAA": ("巴拿马航空", "737系列"),
    "PAL": ("菲律宾航空", "A320/A350"), "PBA": ("PHP航空", "737系列"),
    "PCE": ("和平航空", "737系列"), "PIA": ("巴基斯坦航空", "A320/777系列"),
    "PLF": ("波兰航空", "737系列"), "PRI": ("普里航空", "737系列"),
    "PSA": ("PSA航空", "CRJ系列"), "PUA": ("柬埔寨航空", "A320系列"),
    "QDA": ("青岛航空", "A320系列"),
    "QNT": ("捷星太平洋", "A320系列"), "QRL": ("澳洲航空货运", "767F系列"),
    "RAM": ("摩洛哥航空", "737/787系列"),
    "RBA": ("文莱皇家航空", "A320/787系列"), "RCT": ("R航空", "737系列"),
    "RNA": ("俄罗斯航空", "A320/777系列"),
    "ROU": ("鲁昂航空", "A320系列"), "RPB": ("菲律宾亚洲航空", "A320系列"),
    "RSC": ("R航空", "737系列"), "RSU": ("俄罗斯航空", "A320系列"),
    "RZO": ("亚速尔航空", "A320系列"),
    "SBI": ("西伯利亚航空", "A320/737系列"),
    "SCX": ("太阳国航空", "737系列"), "SEY": ("塞舌尔航空", "A320/A330"),
    "SIL": ("西尔航空", "E175系列"),
    "SKU": ("天空航空", "A320系列"), "SLK": ("捷星亚洲", "A320系列"),
    "SMR": ("萨摩亚航空", "737系列"), "SNG": ("刚果航空", "737系列"),
    "SNY": ("圣尼亚航空", "737系列"), "SOO": ("南方航空", "A320系列"),
    "SPA": ("西班牙航空", "A320系列"), "SPM": ("精神航空", "A320系列"),
    "SRQ": ("空中客车航空", "A320系列"), "SSJ": ("苏霍伊航空", "SSJ100"),
    "STY": ("斯特林航空", "737系列"), "SUD": ("苏丹航空", "A320/737系列"),
    "SVA": ("沙特航空", "A320/777系列"),
    "SWR": ("瑞士航空", "A320/A340"), "SXS": ("太阳快递", "737系列"),
    "SYR": ("叙利亚航空", "A320系列"),
    "TAR": ("突尼斯航空", "A320/A330系列"),
    "TCA": ("土耳其货运", "A330F系列"), "TFL": ("TUI航空荷兰", "737/787系列"),
    "TGW": ("酷航", "A320/787系列"), "THA": ("泰国航空", "A320/A350"),
    "THD": ("泰国微笑航空", "A320系列"),
    "TMA": ("马达加斯加航空", "A340系列"), "TMW": ("托马斯库克航空", "A320系列"),
    "TNU": ("A米亚航空", "737系列"), "TOM": ("托马斯库克航空", "737/787系列"),
    "TPA": ("天马航空", "A320系列"), "TRA": ("荷兰泛航", "737系列"),
    "TTW": ("老虎航空", "A320系列"), "TVF": ("法国泛航", "737系列"),
    "TWA": ("葡萄牙航空", "A320/A330系列"), "TXL": ("柏林航空", "A320系列"),
    "UBA": ("缅甸航空", "A320/737系列"), "UBG": ("蒙古航空货运", "737F系列"),
    "UCA": ("康姆航空", "CRJ系列"), "UCC": ("犹他航空", "737系列"),
    "UIA": ("立荣航空", "ATR72"),
    "UKR": ("乌克兰航空", "737系列"), "ULA": ("乌兹别克航空", "A320/767系列"),
    "UPS": ("UPS航空", "747F/767F系列"), "USA": ("美国航空", "737系列"),
    "VAL": ("沃拉里斯航空", "A320系列"),
    "VAU": ("沃罗格航空", "A320/737系列"), "VIR": ("维珍大西洋", "A330/A350"),
    "VIV": ("沃拉里斯航空", "A320系列"), "VJA": ("越捷航空", "A320/A330"),
    "VLK": ("维珍航空", "A320系列"), "VNA": ("越南航空", "A320/A350"),
    "VNV": ("越南航空", "A320系列"), "VOI": ("沃拉里斯航空", "A320系列"),
    "VPA": ("越捷航空", "A320系列"), "VRE": ("越南航空", "A320系列"),
    "VRG": ("巴西航空", "A320系列"), "VTI": ("维斯塔拉航空", "A320系列"),
    "WAL": ("西捷航空", "737/787系列"), "WAT": ("西非航空", "737系列"),
    "WDL": ("WDL航空", "ATR42"), "WEB": ("Webjet航空", "737系列"),
    "WMT": ("Wizz航空", "A320/A321"),
    "WOW": ("WOW航空", "A320/A330系列"), "WSG": ("西捷航空", "737/787系列"),
    "XAR": ("夏威夷航空", "A330系列"), "XAX": ("亚洲航空X", "A330/A340"),
    "XNA": ("快运航空", "CRJ系列"), "XSN": ("新航货运", "747F系列"),
    "XYA": ("新航", "A350/A380"), "Y8": ("杨子江快运", "737F系列"),
    "YEL": ("黄航空", "737系列"), "YZR": ("扬子江快运", "737F系列"),
    "ZDA": ("中龙航空", "737系列"), "ZNA": ("中龙航空", "737系列"),
    "ZZM": ("中联航", "737系列"),
}

def _lookup_aircraft(callsign):
    if not callsign or callsign == "----":
        return (None, None)
    raw = callsign.strip().upper()
    prefix = raw[:3]
    result = CALLSIGN_AIRLINE.get(prefix, (None, None))
    if result[0]:
        return result
    # 少数条目用 2 字符代码（如 CI / Y8），只做 IATA+数字 格式的精确匹配。
    # 不能退化为 startswith 模糊匹配或仅看前两字符（避免 CIX123 误匹配 CI）。
    if len(raw) >= 3 and raw[2].isdigit():
        exact = CALLSIGN_AIRLINE.get(raw[:2])
        if exact and exact[0]:
            return exact
    return (None, None)


def _geodetic_to_ecef(lat_deg, lon_deg, alt_m):
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    n = A / math.sqrt(1 - E2 * math.sin(lat) ** 2)
    x = (n + alt_m) * math.cos(lat) * math.cos(lon)
    y = (n + alt_m) * math.cos(lat) * math.sin(lon)
    z = (n * (1 - E2) + alt_m) * math.sin(lat)
    return x, y, z


def _ecef_to_altaz(ox, oy, oz, tx, ty, tz, obs_lat_deg, obs_lon_deg):
    dx, dy, dz = tx - ox, ty - oy, tz - oz
    lat_r = math.radians(obs_lat_deg)
    lon_r = math.radians(obs_lon_deg)
    east = -math.sin(lon_r) * dx + math.cos(lon_r) * dy
    north = (-math.sin(lat_r) * math.cos(lon_r) * dx
             - math.sin(lat_r) * math.sin(lon_r) * dy
             + math.cos(lat_r) * dz)
    up = (math.cos(lat_r) * math.cos(lon_r) * dx
          + math.cos(lat_r) * math.sin(lon_r) * dy
          + math.sin(lat_r) * dz)
    range_m = math.sqrt(east * east + north * north + up * up)
    alt = math.degrees(math.atan2(up, math.sqrt(east * east + north * north)))
    az = math.degrees(math.atan2(east, north)) % 360
    return alt, az, range_m


def _observation_boxes(lat, lon):
    south, north = max(-90.0, lat - 2), min(90.0, lat + 2)
    west, east = lon - 2, lon + 2
    if west < -180:
        ranges = [(west + 360, 180.0), (-180.0, east)]
    elif east > 180:
        ranges = [(west, 180.0), (-180.0, east - 360)]
    else:
        ranges = [(west, east)]
    return [{"lamin": south, "lamax": north, "lomin": lo, "lomax": hi}
            for lo, hi in ranges]


def _aircraft_from_state(state, observer, lat, lon):
    if not isinstance(state, (list, tuple)) or len(state) < 12 or state[8]:
        return None
    icao = state[0]
    if not isinstance(icao, str) or not icao.strip():
        return None
    try:
        plon, plat, alt_m = map(float, state[5:8])
        velocity = 0.0 if state[9] is None else float(state[9])
        heading = None if state[10] is None else float(state[10])
        rate = None if state[11] is None else float(state[11])
    except (TypeError, ValueError, OverflowError):
        return None
    if not (-90 <= plat <= 90 and -180 <= plon <= 180):
        return None
    alt_ft, speed_kmh = alt_m / 0.3048, velocity * 3.6
    rate_fpm = None if rate is None else rate * 196.85
    if not all(map(math.isfinite, (alt_ft, speed_kmh))):
        return None
    if heading is not None and not math.isfinite(heading):
        return None
    if rate_fpm is not None and not math.isfinite(rate_fpm):
        return None
    position = _geodetic_to_ecef(plat, plon, alt_m)
    alt, az, distance = _ecef_to_altaz(*observer, *position, lat, lon)
    if alt < -5 or not math.isfinite(distance):
        return None
    callsign = state[1].strip() if isinstance(state[1], str) else ""
    country = state[2] if isinstance(state[2], str) else ""
    airline, _ = _lookup_aircraft(callsign)
    return {
        "icao": icao.strip().lower(), "callsign": callsign or "----", "country": country,
        "airline": f"{airline}（按呼号推测）" if airline else "", "model": "",
        "altitude_m": round(alt_m, 0), "altitude_ft": round(alt_ft, 0),
        "altitude": round(alt, 1), "azimuth": round(az, 1),
        "distance_km": round(distance / 1000, 1), "velocity_kmh": round(speed_kmh, 0),
        "heading": round(heading, 0) if heading is not None else None,
        "vert_rate_fpm": round(rate_fpm, 0) if rate_fpm is not None else None,
        "lat": plat, "lon": plon,
    }


def fetch_aircraft(dt: Optional[datetime] = None):
    global AIRCRAFT_CACHE, AIRCRAFT_CACHE_TIME, AIRCRAFT_CACHE_KEY, AIRCRAFT_STATUS
    if dt is None:
        dt = site_now()
    lat, lon = config.latitude, config.longitude
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        with _CACHE_LOCK:
            AIRCRAFT_STATUS = "error"
        return []
    cache_key = (round(lat, 4), round(lon, 4), int(dt.timestamp() // 60))
    with _CACHE_LOCK:
        if AIRCRAFT_CACHE_KEY == cache_key and time.time() - AIRCRAFT_CACHE_TIME < 60:
            return AIRCRAFT_CACHE

    observer = _geodetic_to_ecef(lat, lon, 0)
    by_icao = {}
    complete = True
    for bounds in _observation_boxes(lat, lon):
        try:
            response = cached_get(OPENSKY_URL, params=bounds, timeout=10, ttl=30)
        except Exception:
            response = None
        # OpenSky uses states=null for a successful query with no aircraft.
        if (not isinstance(response, dict) or "error" in response or "states" not in response
                or not isinstance(response["states"], (list, type(None)))):
            complete = False
            continue
        for state in response["states"] or ():
            aircraft = _aircraft_from_state(state, observer, lat, lon)
            if aircraft is not None:
                by_icao[aircraft["icao"]] = aircraft

    results = list(by_icao.values())
    with _CACHE_LOCK:
        if not complete:
            AIRCRAFT_STATUS = "error"
            # 一侧的失败不能抹掉另一侧的有效观测，也不能把不完整结果缓存为完整空域。
            if not results and AIRCRAFT_CACHE_KEY == cache_key:
                return AIRCRAFT_CACHE
            return results
        AIRCRAFT_CACHE = results
        AIRCRAFT_CACHE_TIME = time.time()
        AIRCRAFT_CACHE_KEY = cache_key
        AIRCRAFT_STATUS = "ok" if results else "empty"
    return results


def get_aircraft_status() -> str:
    with _CACHE_LOCK:
        return AIRCRAFT_STATUS


def add_aircraft_trajectories(aircraft_list):
    """Add trajectory predictions (alt/az over time) to each aircraft."""
    lat = config.latitude
    lon = config.longitude
    ox, oy, oz = _geodetic_to_ecef(lat, lon, 0)
    for ac in aircraft_list:
        ac["trajectory"] = _predict_trajectory(ac, ox, oy, oz, lat, lon)
    return aircraft_list


def _predict_trajectory(ac, ox, oy, oz, obs_lat, obs_lon):
    lat = ac["lat"]
    lon_deg = ac["lon"]
    alt_m = ac["altitude_m"]
    heading = ac["heading"]
    velocity_ms = ac["velocity_kmh"] / 3.6
    if velocity_ms < 5 or heading is None or abs(lat) >= 89.5:
        return []
    heading_rad = math.radians(heading)
    trajectory = []
    for dt in [30, 60, 90, 120, 180, 240, 300]:
        dist = velocity_ms * dt
        dlat = dist * math.cos(heading_rad) / 111320.0
        dlon = dist * math.sin(heading_rad) / (111320.0 * math.cos(math.radians(lat)))
        new_lat = lat + dlat
        new_lon = lon_deg + dlon
        tx, ty, tz = _geodetic_to_ecef(new_lat, new_lon, alt_m)
        alt_deg, az_deg, _ = _ecef_to_altaz(ox, oy, oz, tx, ty, tz, obs_lat, obs_lon)
        trajectory.append({"alt": round(alt_deg, 1), "az": round(az_deg, 1), "time_offset_s": dt})
    return trajectory


def _icao24(value):
    if not isinstance(value, str):
        return ""
    address = value.strip().lower()
    return address if re.fullmatch(r"[0-9a-f]{6}", address) else ""


def _registry_text(value):
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if text.upper() in {"", "-", "--", "----", "?", "未知", "UNKNOWN", "UNKN", "N/A", "NONE", "NULL", "ZZZZ"}:
        return ""
    return text


def _registry_record(entry, icao, source):
    """Accept only a registry entry for this exact transponder address."""
    if not isinstance(entry, dict) or _icao24(entry.get("mode_s") or entry.get("hex")) != icao:
        return {"identity_status": "unavailable"}
    code = _registry_text(entry.get("icao_type") or entry.get("icao_type_code")).upper()
    if not re.fullmatch(r"[A-Z0-9]{2,4}", code):
        code = ""
    manufacturer = _registry_text(entry.get("manufacturer"))
    model = _registry_text(entry.get("type"))
    if model.casefold() == manufacturer.casefold() or model.upper() == code:
        model = ""
    if model and manufacturer and not model.casefold().startswith(manufacturer.casefold()):
        model = f"{manufacturer} {model}"
    info = {"identity_source": source, "identity_status": "ok" if model or code else "not_found"}
    if model:
        info.update(aircraft_model=model, model=model)
    if code:
        info["aircraft_type"] = code
    for key in ("registration", "registered_owner"):
        value = _registry_text(entry.get(key))
        if value:
            info[key] = value
    return info


def _download_aircraft_identity(icao):
    # These are airframe registers. Neither endpoint requires a current position.
    best = {}
    failed = False
    for source, url in (("ADSBDB", f"https://api.adsbdb.com/v0/aircraft/{icao}"),
                        ("HexDB", f"https://hexdb.io/api/v2/aircraft/{icao}")):
        try:
            data = cached_get(url, timeout=4, use_cache=False, session=get_wiki_session())
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("code") == 404:
            continue
        if source == "ADSBDB" and isinstance(data, dict):
            response = data.get("response")
            data = response.get("aircraft") if isinstance(response, dict) else None
        info = _registry_record(data, icao, source)
        if info["identity_status"] == "unavailable":
            failed = True
            continue
        if info.get("aircraft_model"):
            # Combine partial records only when both registries identify the same registration.
            if (not info.get("aircraft_type") and best.get("aircraft_type") and info.get("registration")
                    and info["registration"].upper() == best.get("registration", "").upper()):
                info["aircraft_type"] = best["aircraft_type"]
                info["identity_source"] = f"{source} / {best['identity_source']}"
            return info
        # Prefer a verified type code over an entry that gives only a registration.
        if not best or (info.get("aircraft_type") and not best.get("aircraft_type")):
            best = info
    if best.get("aircraft_type"):
        return best
    return {**best, "identity_status": "unavailable" if failed else "not_found"}


def _cached_identity(icao):
    """Caller holds _CACHE_LOCK. Entries expire even after a registry miss."""
    entry = AIRCRAFT_REG_CACHE.get(icao)
    if entry is not None:
        expires, info = entry
        if time.monotonic() < expires:
            return info.copy()
        del AIRCRAFT_REG_CACHE[icao]
    return None


def lookup_aircraft_identity(icao):
    """Resolve a selected ICAO24 in a background worker. Return independent metadata."""
    icao = _icao24(icao)
    if not icao:
        return {"identity_status": "not_found"}
    with _CACHE_LOCK:
        cached = _cached_identity(icao)
    if cached is not None:
        return cached
    info = _download_aircraft_identity(icao)
    ttl = {"ok": 86400, "not_found": 300, "unavailable": 30}[info["identity_status"]]
    with _CACHE_LOCK:
        if len(AIRCRAFT_REG_CACHE) >= 2048:
            del AIRCRAFT_REG_CACHE[next(iter(AIRCRAFT_REG_CACHE))]
        AIRCRAFT_REG_CACHE[icao] = time.monotonic() + ttl, info.copy()
    return info


def apply_cached_aircraft_identities(aircraft_list):
    """Attach previous identifications during a sky refresh without any network calls."""
    with _CACHE_LOCK:
        for ac in aircraft_list:
            info = _cached_identity(_icao24(ac.get("icao")))
            if info is not None:
                ac.update(info)
    return aircraft_list


def fetch_aircraft_registrations(aircraft_list):
    """Explicitly enrich a supplied list in place; normal sky refreshes use cache only."""
    for ac in aircraft_list:
        ac.update(lookup_aircraft_identity(ac.get("icao")))


def check_aircraft_proximity(aircraft_list, target_alt, target_az, max_sep_deg=3.0):
    warnings = []
    for ac in aircraft_list:
        # 天球角距离（alt/az 当作球坐标），正确处理 0/360° 环绕
        a1 = math.radians(ac["altitude"]); az1 = math.radians(ac["azimuth"])
        a2 = math.radians(target_alt); az2 = math.radians(target_az)
        cos_sep = (math.sin(a1) * math.sin(a2)
                   + math.cos(a1) * math.cos(a2) * math.cos(az1 - az2))
        sep = math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))
        if sep < max_sep_deg:
            warnings.append({
                "callsign": ac["callsign"],
                "altitude_ft": ac["altitude_ft"],
                "distance_km": ac["distance_km"],
                "separation": round(sep, 1),
                "lat": ac["lat"],
                "lon": ac["lon"],
            })
    return warnings
