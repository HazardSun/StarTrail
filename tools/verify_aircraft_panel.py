"""无头验证：航空器双击详情面板必须有实质内容。

历史问题：`wiki_api` 对 aircraft 直接返回空候选，面板只剩「高度/方位/距离」三个
通用格子加一句「该类型暂无在线资料」，用户感知为「对话框没有内容」。

本脚本断言：
1. ICAO 机型代码能正确归一到维基「机型系列」条目（含 neo/MAX/多机型歧义等边界）；
2. `aircraft_detail_rows` 能从 ADS-B 字段提取出完整明细；
3. 真实创建 `BodyDetailPanel`，飞行数据卡片确实挂进布局、可见、且文本落在控件上；
4. 维基失败（unsupported/network）时，面板正文仍非空且指向实时飞行数据。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.api import wiki_api  # noqa: E402

failures = []


def check(cond, msg):
    if not cond:
        failures.append(msg)


# ---------------------------------------------------------------- #
# 1. 机型代码 -> 维基条目
# ---------------------------------------------------------------- #
FAMILY_CASES = [
    ("B738", "波音737", "Boeing 737"),
    ("B744", "波音747", "Boeing 747"),
    ("B77W", "波音777", "Boeing 777"),
    ("B78X", "波音787", "Boeing 787"),
    ("B38M", "波音737MAX", "Boeing 737 MAX"),
    ("A320", "空中巴士A320系列", "Airbus A320 family"),
    ("A21N", "空中巴士A320系列", "Airbus A320 family"),
    ("A333", "空中巴士A330", "Airbus A330"),
    ("A359", "空中巴士A350", "Airbus A350"),
    ("A388", "空中巴士A380", "Airbus A380"),
    ("BCS3", "空中巴士A220", "Airbus A220"),
    ("AT76", "ATR 72", "ATR 72"),
    ("C919", "中国商飞C919", "Comac C919"),
]
for code, zh, en in FAMILY_CASES:
    got = wiki_api._aircraft_family(code)
    check(got == (zh, en), f"机型代码 {code} 期望 {(zh, en)}，实际 {got}")

check(wiki_api._aircraft_family("") is None, "空机型代码应返回 None")
check(wiki_api._aircraft_family("ZZZZ") is None, "未知机型代码应返回 None")

# 文本兜底：呼号前缀猜出来的机型描述
check(
    wiki_api._aircraft_family_from_text("737-800") == ("波音737", "Boeing 737"),
    "文本 '737-800' 应推出波音737",
)
check(
    wiki_api._aircraft_family_from_text("A320系列")
    == ("空中巴士A320系列", "Airbus A320 family"),
    "文本 'A320系列' 应推出 A320 系列",
)
check(
    wiki_api._aircraft_family_from_text("A320/737系列") is None,
    "多机型描述含 '/' 时不应猜测（会张冠李戴）",
)

# get_body_wiki_query 端到端
q = wiki_api.get_body_wiki_query(
    {"type": "aircraft", "name": "CCA1234", "aircraft_type": "B738"}
)
check(
    q == [("波音737", "zh"), ("Boeing 737", "en")],
    f"航空器候选词应为机型系列，实际 {q}",
)
q2 = wiki_api.get_body_wiki_query({"type": "aircraft", "name": "CCA1234"})
check(q2 == [], f"无机型信息时应返回空候选，实际 {q2}")

# ---------------------------------------------------------------- #
# 2. 明细行提取
# ---------------------------------------------------------------- #
from app.widgets.body_detail_panel import (  # noqa: E402
    BodyDetailPanel,
    aircraft_detail_rows,
    _compass,
)

AC = {
    "type": "aircraft",
    "name": "CCA1501",
    "callsign": "CCA1501",
    "icao": "780abc",
    "country": "China",
    "airline": "中国国际航空",
    "operator": "中国国际航空",
    "model": "A320系列",
    "aircraft_type": "A21N",
    "aircraft_model": "空客 A321neo",
    "registration": "B-30EF",
    "year": "2021",
    "altitude": 42.3,
    "azimuth": 176.5,
    "altitude_ft": 35000,
    "altitude_m": 10668,
    "velocity_kmh": 892,
    "heading": 275,
    "vert_rate_fpm": -640,
    "distance_km": 48.2,
    "lat": 39.912,
    "lon": 116.401,
}

rows = aircraft_detail_rows(AC)
labels = [r[0] for r in rows]
for expect in (
    "呼号 / 航班",
    "航空公司",
    "机型",
    "机型代码",
    "注册号",
    "ICAO24 地址",
    "出厂年份",
    "飞行高度",
    "地速",
    "航向",
    "升降率",
    "当前位置",
):
    check(expect in labels, f"明细行缺少「{expect}」")

values = dict(rows)
check(values["ICAO24 地址"] == "780ABC", "ICAO24 应大写")
check("35,000 ft" in values["飞行高度"], f"飞行高度格式异常: {values['飞行高度']}")
check("西" in values["航向"], f"航向应含方位词: {values['航向']}")
check("下降" in values["升降率"], f"升降率应识别下降: {values['升降率']}")

check(_compass(0) == "北" and _compass(90) == "东" and _compass(275) == "西", "方位换算错误")

# 稀疏记录也应列出机型的查询状态。
sparse = aircraft_detail_rows({"type": "aircraft", "callsign": "----", "model": "未知"})
check(sparse == [("机型", "暂无机型记录")], f"全是占位值时应标明缺少机型，实际 {sparse}")
sparse2 = aircraft_detail_rows({"type": "aircraft", "callsign": "ABC123"})
check(dict(sparse2) == {"机型": "暂无机型记录", "呼号 / 航班": "ABC123"},
      f"仅有呼号时应标明缺少机型，实际 {sparse2}")

# ---------------------------------------------------------------- #
# 3 & 4. 真实面板渲染
# ---------------------------------------------------------------- #
app = QApplication.instance() or QApplication(sys.argv)

# 拦截网络，避免脚本联网
wiki_api.fetch_wiki_summary = lambda obj: {"ok": False, "reason": "unsupported"}

panel = BodyDetailPanel(AC)
check(panel._ac_block is not None, "航空器面板应构建飞行数据卡片")
check(panel._ac_block.parent() is not None, "飞行数据卡片必须挂进父控件（否则不显示）")

texts = [
    w.text()
    for w in panel._ac_block.findChildren(QLabel)
    if w.text()
]
check("✈  实时飞行数据" in texts, "飞行数据卡片缺少标题")
check("B-30EF" in texts, "注册号未渲染到控件")
check("空客 A321neo" in texts, "机型未渲染到控件")
check(any("35,000 ft" in t for t in texts), "飞行高度未渲染到控件")

panel.show()
app.processEvents()
check(panel._ac_block.isVisible(), "飞行数据卡片应可见")
g = panel._ac_block.geometry()
check(g.width() > 100 and g.height() > 60, f"飞行数据卡片尺寸异常: {g}")

# 维基失败时正文不能空
for reason in ("unsupported", "network", "timeout", "not_found"):
    panel._render({"ok": False, "reason": reason})
    body = panel._extract.text()
    check(len(body) > 10, f"reason={reason} 时正文过短: {body!r}")
    check("实时 ADS-B" in body, f"reason={reason} 时正文应指向实时飞行数据: {body!r}")
check(panel._open_btn.isEnabled(), "维基失败时搜索按钮应可用")
check("机型" in panel._open_btn.text(), f"按钮文案应指向机型: {panel._open_btn.text()}")
check(panel._search_term() == "空客 A321neo", f"搜索词应为机型，实际 {panel._search_term()}")

panel.close()

# 非航空器不应受影响
star = BodyDetailPanel({"type": "star", "name": "织女星", "altitude": 60, "azimuth": 120})
check(star._ac_block is None, "非航空器不应有飞行数据卡片")
star.close()

if failures:
    print("FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK: 机型映射 %d 例 + 明细行 + 面板渲染 + 4 种失败态，全部通过" % len(FAMILY_CASES))
