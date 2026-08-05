"""无头验证：航空器详情面板的 Flightradar24 深链。

覆盖三条链接路径（注册号 / IATA 航班号 / 坐标兜底）、ICAO→IATA 转换的
拒绝条件，以及面板底部按钮的主次布局。

用法：
    QT_QPA_PLATFORM=offscreen PYTHONPATH=. python tools/verify_fr24_link.py
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api.flight_links import callsign_to_iata_flight, fr24_link  # noqa: E402

fails = []


def check(label, got, want):
    if got != want:
        fails.append(f"{label}\n     got : {got!r}\n     want: {want!r}")


# ---------------------------------------------------------------- 呼号转换
print("== ICAO 呼号 → IATA 航班号 ==")
cases = [
    ("CCA1234", "CA1234"),   # 国航
    ("CES5108", "MU5108"),   # 东航
    ("CSN3456", "CZ3456"),   # 南航
    ("CPA880", "CX880"),     # 国泰
    ("UAE201", "EK201"),     # 阿联酋
    ("cca1234", "CA1234"),   # 小写归一
    (" CCA1234 ", "CA1234"),  # 首尾空格
    ("B-1791", None),        # 通航直接用注册号当呼号 → 无航班号
    ("N628TS", None),        # 公务机同理
    ("ZZZ9999", None),       # 未知航司码，绝不硬拼
    ("CCA", None),           # 太短
    ("", None),              # 空
    (None, None),            # 缺字段
]
for cs, want in cases:
    got = callsign_to_iata_flight(cs)
    check(f"callsign_to_iata_flight({cs!r})", got, want)
    print(f"  {str(cs):12} -> {got}")

# ---------------------------------------------------------------- 链接优先级
print("\n== fr24_link 优先级 ==")
B = "https://www.flightradar24.com"

reg_body = {"type": "aircraft", "callsign": "CCA1234",
            "registration": "B-1791", "lat": 39.9, "lon": 116.4}
got = fr24_link(reg_body)
check("注册号优先", got, ("在 Flightradar24 查看本机  ›", f"{B}/data/aircraft/b-1791"))
print(f"  有注册号        -> {got[1]}")

flight_body = {"type": "aircraft", "callsign": "CES5108", "lat": 31.2, "lon": 121.5}
got = fr24_link(flight_body)
check("无注册号用航班号", got,
      ("在 Flightradar24 查看航班  ›", f"{B}/data/flights/mu5108"))
print(f"  无注册号有呼号  -> {got[1]}")

map_body = {"type": "aircraft", "callsign": "ZZZ9999", "lat": 39.904, "lon": 116.407}
got = fr24_link(map_body)
check("未知航司退坐标", got,
      ("在 Flightradar24 地图定位  ›", f"{B}/39.90,116.41/11"))
print(f"  未知航司码      -> {got[1]}")

no_id_body = {"type": "aircraft", "callsign": "", "lat": None, "lon": None}
check("无任何标识符返回 None", fr24_link(no_id_body), None)
print(f"  无任何标识符    -> {fr24_link(no_id_body)}")
check("空 dict 不崩", fr24_link({}), None)
check("None 不崩", fr24_link(None), None)

# 脏数据：ADS-B 常见占位值不能拼进 URL
dirty = {"type": "aircraft", "registration": "----", "callsign": "未知",
         "lat": 30.0, "lon": 120.0}
got = fr24_link(dirty)
check("占位值不入 URL", got, ("在 Flightradar24 地图定位  ›", f"{B}/30.00,120.00/11"))
print(f"  占位值 ----     -> {got[1]}")

# ---------------------------------------------------------------- 面板布局
print("\n== 面板底部按钮 ==")
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.widgets.body_detail_panel import BodyDetailPanel  # noqa: E402

app = QApplication.instance() or QApplication([])


def footer_buttons(body):
    from PySide6.QtWidgets import QPushButton
    p = BodyDetailPanel(dict(body))
    p.show()
    btns = [w.text() for w in p.findChildren(QPushButton) if w.text()]
    fr24 = getattr(p, "_fr24", None)
    p.close()
    return btns, fr24


btns, fr24 = footer_buttons(reg_body)
if not any("Flightradar24" in b for b in btns):
    fails.append(f"航空器面板缺少 FR24 按钮，实际按钮={btns}")
if not any("机型百科" in b for b in btns):
    fails.append(f"航空器面板缺少机型百科次按钮，实际按钮={btns}")
print(f"  航空器(有注册号) 按钮: {btns}")

btns_star, fr24_star = footer_buttons(
    {"type": "star", "name": "天狼星", "altitude": 40.0, "azimuth": 180.0}
)
if any("Flightradar24" in b for b in btns_star):
    fails.append(f"非航空器不应出现 FR24 按钮，实际={btns_star}")
if fr24_star is not None:
    fails.append(f"非航空器 _fr24 应为 None，实际={fr24_star}")
print(f"  恒星             按钮: {btns_star}")

btns_noid, fr24_noid = footer_buttons(
    {"type": "aircraft", "callsign": "", "altitude": 20.0, "azimuth": 90.0}
)
if any("Flightradar24" in b for b in btns_noid):
    fails.append(f"无标识符航空器不应出现 FR24 按钮，实际={btns_noid}")
print(f"  航空器(无标识符) 按钮: {btns_noid}")

# ---------------------------------------------------------------- 结果
print()
if fails:
    print(f"FAILED ({len(fails)}):")
    for f in fails:
        print("  - " + f)
    sys.exit(1)
print(f"OK: 呼号转换 {len(cases)} 例 + 链接优先级 4 条路径 + 面板按钮 3 类天体")
