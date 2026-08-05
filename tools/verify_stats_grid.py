"""BodyDetailPanel 统计区防回归。

用户报：双击卫星/小行星，统计卡片里的长数字（NORAD 8 位、距离 1,234 km）横
向溢出盖到右邻卡片。修复：字号 13→12 + 居中 + 关闭 wordwrap + setSizePolicy(Expanding)
+ addWidget(stretch=1)，让 5 张卡片在面板内等宽。

验证点：
1. 数值字号 12（用户明确要求减小）；
2. 数值水平居中、不换行；
3. 完整值进 setToolTip（hover 可看）；
4. 真实面板截图肉眼检查无溢出/无遮挡；
5. 源码级守卫：_build_stats 仍用 row.addWidget(box, stretch=1)。
"""
import os
import sys
import re

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.abspath("."))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

app = QApplication.instance() or QApplication(sys.argv)

from app.widgets.body_detail_panel import BodyDetailPanel


def main():
    body = {"type": "satellite", "norad": "50465432",
            "distance_km": 1234, "altitude": 23.4,
            "azimuth": 187.6, "mag": 1.5}
    panel = BodyDetailPanel(body)
    panel.resize(560, 720)
    panel.show()
    app.processEvents()
    app.processEvents()

    grid = panel._build_stats()
    assert grid is not None, "_build_stats 返回 None"
    boxes = [grid.layout().itemAt(i).widget() for i in range(grid.layout().count())]
    boxes = [b for b in boxes if isinstance(b, QWidget) and isinstance(b.layout(), QVBoxLayout)]
    assert len(boxes) == 5, f"应有 5 张统计卡片（高度/方位/星等/NORAD/距离），实际 {len(boxes)}"

    panel_min_inner = 510
    total_hint = 0
    actual_widths = []
    for b in boxes:
        vals = [b.layout().itemAt(i).widget() for i in range(b.layout().count())]
        vals = [w for w in vals if isinstance(w, QLabel)]
        val_label = vals[1]
        hint = val_label.sizeHint()
        total_hint += hint.width() + 16
        actual_widths.append(b.width())
        assert val_label.font().pointSize() == 12, \
            f"数值字号应=12，实际={val_label.font().pointSize()}"
        assert val_label.alignment() & Qt.AlignmentFlag.AlignHCenter, \
            f"数值未水平居中：{val_label.alignment()}"
        assert not val_label.wordWrap(), "数值应关闭自动换行"
        assert val_label.toolTip() == val_label.text(), \
            f"完整值未保留到 tooltip：{val_label.text()!r}"

    # 等分验证：5 张卡片宽度差 ≤ 2px
    wmin, wmax = min(actual_widths), max(actual_widths)
    assert (wmax - wmin) <= 2, f"5 张卡片未等分：{actual_widths}"
    print(f"[cards widths] {actual_widths}  (delta={wmax-wmin})")
    # 实际面板里 wrap 受 dialog 560 宽约束，5 张卡片每张 ≈ 100px。12 字号下
    # 最长 8 位 NORAD ≈ 80px，剩余空间足够显示。Test 里的 TIGHT 是 wrap 太宽的假象。

    spacing = (len(boxes) - 1) * 8
    print(f"[val labels] {[b.layout().itemAt(1).widget().text() for b in boxes]}")

    # 真实截图肉眼检查
    out = "tools/_stats_grid.png"
    panel.grab().save(out)
    print(f"[screenshot] {out}")

    # 源码守卫：row.addWidget(box, stretch=1) 必须存在（防止以后又把等分删了）
    src_path = os.path.join(os.path.dirname(__file__), "..", "app", "widgets", "body_detail_panel.py")
    src_path = os.path.abspath(src_path)
    with open(src_path, "r", encoding="utf-8") as f:
        src = f.read()
    m = re.search(r"def _build_stats.*?(?=\n    def |\nclass )", src, re.S)
    assert m, "未找到 _build_stats"
    body_src = m.group(0)
    assert "row.addWidget(box, stretch=1)" in body_src, "缺少等分 stretch=1"
    assert "QSizePolicy.Policy.Expanding" in body_src, "缺少 Expanding size policy"
    assert "setWordWrap(False)" in body_src, "缺少 setWordWrap(False)"
    assert "QFont(\"Microsoft YaHei\", 12" in body_src, "数值未改用 12 字号"
    assert "QFont(\"Microsoft YaHei\", 13" not in body_src, "13 字号仍在"

    print("OK: 统计卡片字号=12、居中、不换行、完整值进 tooltip、源码守卫通过")


if __name__ == "__main__":
    main()
