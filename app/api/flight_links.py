"""Flightradar24 深链构造（GUI-free，便于单测）。

链接格式均已实测（2026-08-04，返回真实页面而非回落首页）：
  /data/aircraft/<注册号>     → 机身详情页，含实时位置 + 历史航班   ✅
  /data/flights/<IATA航班号>  → 航班历史页                          ✅
  /<lat>,<lon>/<zoom>         → 实时地图定位到该坐标                ✅

⚠️ 关键陷阱：``/data/flights/`` **只认 IATA 航班号**（CA1234）。
ADS-B 广播的是 **ICAO 呼号**（CCA1234），直接拼进去 FR24 会静默回落到首页
（HTTP 仍是 200，仅 <title> 变成通用的 Live Flight Tracker），用户看到的是
一个「点了没反应」的按钮。因此必须先经 ICAO→IATA 航司码映射转换；
映射不到时宁可退到地图定位，也不要拼一个假链接。
"""

from typing import Optional, Tuple

FR24_BASE = "https://www.flightradar24.com"

# ICAO 航司三字码 → IATA 二字码。
# 仅收录可确认的对应关系；拿不准的宁缺毋滥（错误映射会跳到别家航司的航班页）。
ICAO_TO_IATA = {
    # —— 中国大陆 ——
    "CCA": "CA", "CES": "MU", "CSN": "CZ", "CSC": "3U", "CSZ": "ZH",
    "CHH": "HU", "CXA": "MF", "DKH": "HO", "CUA": "KN", "TBA": "TV",
    "GCR": "GS", "KNA": "KY", "RLH": "DR", "UEA": "EU", "EPA": "NS",
    "HXA": "G5", "CQN": "OQ", "CDG": "SC", "CQH": "9C", "CYZ": "CF",
    "CKK": "CK", "JDL": "JD", "LKE": "LT", "CBJ": "8L", "CSH": "FM",
    "CYN": "8C", "GDC": "ZH",
    # —— 中国港澳台 ——
    "CPA": "CX", "HDA": "KA", "CRK": "HX", "HKE": "UO", "GBA": "HB",
    "CAL": "CI", "EVA": "BR", "TTW": "AE", "SJX": "IT", "AMU": "NX",
    # —— 亚太 ——
    "JAL": "JL", "ANA": "NH", "KAL": "KE", "AAR": "OZ", "SIA": "SQ",
    "MAS": "MH", "GIA": "GA", "THA": "TG", "AIQ": "FD", "HVN": "VN",
    "PAL": "PR", "QFA": "QF", "ANZ": "NZ", "JST": "JQ", "SLK": "TR",
    "AXM": "AK", "IGO": "6E", "AIC": "AI", "ALK": "UL", "BBC": "BG",
    "MNA": "IT", "FJI": "FJ",
    # —— 欧洲 ——
    "BAW": "BA", "AFR": "AF", "DLH": "LH", "KLM": "KL", "SAS": "SK",
    "FIN": "AY", "IBE": "IB", "AZA": "AZ", "AUA": "OS", "SWR": "LX",
    "TAP": "TP", "CSA": "OK", "LOT": "LO", "ICE": "FI", "CTN": "OU",
    "RYR": "FR", "EZY": "U2", "EWG": "EW", "VLG": "VY", "WZZ": "W6",
    "NAX": "DY", "TRA": "HV", "BEL": "SN", "EXS": "LS", "CLH": "CL",
    "AEE": "A3", "TAR": "TU", "AFL": "SU", "SBI": "S7", "UTA": "UT",
    # —— 中东 / 非洲 ——
    "UAE": "EK", "QTR": "QR", "ETD": "EY", "THY": "TK", "GWL": "GF",
    "MSR": "MS", "RJA": "RJ", "SVA": "SV", "ELY": "LY", "IRA": "IR",
    "KAC": "KU", "OMA": "WY", "ETH": "ET", "KQA": "KQ", "SAA": "SA",
    "DAH": "AH", "RAM": "AT", "UZB": "HY", "AZQ": "J2",
    # —— 美洲 ——
    "AAL": "AA", "UAL": "UA", "DAL": "DL", "SWA": "WN", "JBU": "B6",
    "ASA": "AS", "NKS": "NK", "FFT": "F9", "HAL": "HA", "ACA": "AC",
    "WJA": "WS", "TSC": "TS", "AMX": "AM", "VOI": "Y4", "AVA": "AV",
    "LAN": "LA", "TAM": "JJ", "ARG": "AR", "CMP": "CM", "SKU": "H2",
    "ENY": "MQ", "SKW": "OO", "RPA": "YX",
}


def _clean(value) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    return "" if s in ("", "----", "未知", "None") else s


def _num(value) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def callsign_to_iata_flight(callsign: str) -> Optional[str]:
    """ICAO 呼号 → FR24 可识别的 IATA 航班号。

    CCA1234 → CA1234；映射不到航司码时返回 None（绝不硬拼）。
    通航/公务机的呼号常常直接就是注册号（如 B-1791、N628TS），这类没有
    航班号概念，同样返回 None。
    """
    cs = _clean(callsign).upper().replace(" ", "")
    if len(cs) < 4:
        return None
    prefix, number = cs[:3], cs[3:]
    # 航班号部分必须以数字开头（CCA1234 / CCA123A 合法；N628TS 不合法）
    if not number or not number[0].isdigit():
        return None
    iata = ICAO_TO_IATA.get(prefix)
    if not iata:
        return None
    return f"{iata}{number}"


def fr24_link(body: dict) -> Optional[Tuple[str, str]]:
    """按可靠性从高到低返回 (按钮文案, FR24 链接)；都不可用时返回 None。

    优先级依据实测：注册号页信息最全且必定命中；航班号页需 IATA 转换；
    坐标定位无需任何标识符，作为最后兜底（用户能在地图上直接看到这架飞机）。
    """
    b = body or {}

    reg = _clean(b.get("registration"))
    if reg:
        slug = reg.lower().replace(" ", "")
        return ("在 Flightradar24 查看本机  ›", f"{FR24_BASE}/data/aircraft/{slug}")

    flight = callsign_to_iata_flight(b.get("callsign"))
    if flight:
        return (
            "在 Flightradar24 查看航班  ›",
            f"{FR24_BASE}/data/flights/{flight.lower()}",
        )

    lat, lon = _num(b.get("lat")), _num(b.get("lon"))
    if lat is not None and lon is not None:
        return (
            "在 Flightradar24 地图定位  ›",
            f"{FR24_BASE}/{lat:.2f},{lon:.2f}/11",
        )

    return None
