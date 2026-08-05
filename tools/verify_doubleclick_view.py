"""无头防回归：双击不得改变视角/缩放。

背景：两个渲染器的 mouseDoubleClickEvent 曾在打开详情面板后无条件重置
_view_scale / _view_offset / _rot_x / _rot_z（「双击=重置视角」的老行为残留），
导致用户每次双击天体看详情、或双击空白刷新，星空都会突然缩回 1.0x 并复位。

本脚本断言：
  1. 双击命中天体  → 打开详情面板，视角/缩放**完全不变**
  2. 双击空白处    → 调用 refresh()，视角/缩放**完全不变**
  3. R 键          → 仍能重置视角（重置能力没有丢失）
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

failures = []


def check(cond, msg):
    if cond:
        print(f"  ok   {msg}")
    else:
        print(f"  FAIL {msg}")
        failures.append(msg)


class FakeMouseEvent:
    """双击处理器只用到 position()。"""

    def __init__(self, x, y):
        self._p = QPointF(x, y)

    def position(self):
        return self._p


class FakeKeyEvent:
    def __init__(self, key):
        self._k = key

    def key(self):
        return self._k


def install_panel_stub():
    """拦截 BodyDetailPanel，避免真实建面板/发网络请求。"""
    import app.widgets.body_detail_panel as bdp

    created = []
    original = bdp.BodyDetailPanel

    class Stub:
        def __init__(self, body, parent=None):
            created.append(body)

    bdp.BodyDetailPanel = Stub
    return created, (bdp, original)


def restore_panel(saved):
    mod, original = saved
    mod.BodyDetailPanel = original


HIT_ITEM = {
    "sx": 100.0,
    "sy": 100.0,
    "type": "star",
    "name": "测试星",
    "altitude": 45.0,
    "azimuth": 180.0,
}


def verify_2d():
    print("\n[2D StarChart]")
    from app.widgets.star_chart import StarChart

    created, saved = install_panel_stub()
    try:
        w = StarChart()
        w.resize(800, 600)

        refreshed = []
        w.refresh = lambda: refreshed.append(1)

        # 用户已缩放并平移到某个状态
        w._view_scale = 3.5
        w._view_offset = QPointF(42.0, -17.0)
        w._hit_stars = [dict(HIT_ITEM)]

        # --- 1) 双击命中天体 ---
        w.mouseDoubleClickEvent(FakeMouseEvent(100, 100))
        check(len(created) == 1, "命中天体：打开了详情面板")
        check(w._view_scale == 3.5, f"命中天体：缩放不变 (={w._view_scale})")
        check(
            w._view_offset == QPointF(42.0, -17.0),
            f"命中天体：平移不变 (={w._view_offset.x()},{w._view_offset.y()})",
        )
        check(len(refreshed) == 0, "命中天体：不触发 refresh（只看详情）")

        # --- 2) 双击空白处 ---
        created.clear()
        w.mouseDoubleClickEvent(FakeMouseEvent(700, 500))
        check(len(created) == 0, "双击空白：不打开面板")
        check(len(refreshed) == 1, "双击空白：触发 refresh")
        check(w._view_scale == 3.5, f"双击空白：缩放不变 (={w._view_scale})")
        check(
            w._view_offset == QPointF(42.0, -17.0),
            "双击空白：平移不变",
        )

        # --- 3) R 键仍能重置 ---
        w.keyPressEvent(FakeKeyEvent(Qt.Key.Key_R))
        check(w._view_scale == 1.0, "R 键：缩放已重置为 1.0")
        check(w._view_offset == QPointF(0, 0), "R 键：平移已归零")
    finally:
        restore_panel(saved)


def verify_gl():
    print("\n[GL HybridChart]")
    from app.widgets.gl_hybrid_chart import GLHybridChart

    created, saved = install_panel_stub()
    try:
        w = GLHybridChart()
        w.resize(800, 600)

        refreshed = []
        w.refresh = lambda: refreshed.append(1)

        w._view_scale = 2.75
        w._rot_x = 31.0
        w._rot_z = -64.0
        w._hit_stars = [dict(HIT_ITEM)]

        # --- 1) 双击命中天体 ---
        w.mouseDoubleClickEvent(FakeMouseEvent(100, 100))
        check(len(created) == 1, "命中天体：打开了详情面板")
        check(w._view_scale == 2.75, f"命中天体：缩放不变 (={w._view_scale})")
        check(w._rot_x == 31.0 and w._rot_z == -64.0, "命中天体：旋转不变")
        check(len(refreshed) == 0, "命中天体：不触发 refresh（只看详情）")

        # --- 2) 双击空白处 ---
        created.clear()
        w.mouseDoubleClickEvent(FakeMouseEvent(700, 500))
        check(len(created) == 0, "双击空白：不打开面板")
        check(len(refreshed) == 1, "双击空白：触发 refresh")
        check(w._view_scale == 2.75, f"双击空白：缩放不变 (={w._view_scale})")
        check(w._rot_x == 31.0 and w._rot_z == -64.0, "双击空白：旋转不变")

        # --- 3) R 键仍能重置 ---
        w.keyPressEvent(FakeKeyEvent(Qt.Key.Key_R))
        check(w._view_scale == 1.0, "R 键：缩放已重置为 1.0")
        check(w._rot_x == 0.0 and w._rot_z == 0.0, "R 键：旋转已归零")
    finally:
        restore_panel(saved)


def verify_no_reset_in_source():
    """源码级守卫：双击处理器内不得出现视角重置赋值。"""
    print("\n[源码守卫]")
    import re

    targets = [
        ("app/widgets/star_chart.py", ("_view_scale", "_view_offset")),
        ("app/widgets/gl_hybrid_chart.py", ("_view_scale", "_rot_x", "_rot_z")),
    ]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel, fields in targets:
        src = open(os.path.join(root, rel), encoding="utf-8").read()
        m = re.search(
            r"def mouseDoubleClickEvent.*?(?=\n    def )", src, re.S
        )
        body = m.group(0) if m else ""
        bad = [f for f in fields if re.search(rf"self\.{f}\s*=", body)]
        check(not bad, f"{rel}: 双击处理器内无视角重置赋值 (脏字段={bad})")


verify_2d()
verify_gl()
verify_no_reset_in_source()

print()
if failures:
    print(f"FAILED: {len(failures)} 项")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("OK: 双击不改视角/缩放，R 键重置仍可用（2D + GL 双渲染器）")
