"""无头验证：小行星 / 彗星可见性跟随观测设备的星等上限。

背景：用户报「不论选什么观测设备，小行星和彗星都一直显示」。诊断发现
_star_chart._draw_minor 与 gl_hybrid_chart._ov_minor 只判断 alt<=0，完全
没有套用 device_config["mag_limit"]，而 DSO 那段有过滤。本脚本回归此修复。

做法：注入 5 个已知星等的小行星/彗星（含 1 个地平线下体），对肉眼/双筒/
大型望远镜分别直接设 _device_config 并调用绘制函数，用 RecordingPainter
收集实际被画出来的 name，断言集合与设备星等上限一致。

期望（mag_limit: 肉眼 5.5 / 双筒 9.0 / 大型 99.0）：
  肉眼  -> 大彗星(1.0) + 灶神星(5.1)
  双筒  -> 上述两个 + 智神星(7.0)
  大型  -> 上述三个 + 暗小行星X(12.0)   （地平下体任何设备都不画）
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from app.api.astronomy_api import DEVICE_CONFIGS  # noqa: E402
from app.config import config  # noqa: E402
import unittest.mock as mock  # noqa: E402


class RecordingPainter:
    """包装真实 QPainter，记录所有 drawText 文本（即被绘制的天体名）。"""

    def __init__(self, painter):
        self._p = painter
        self.texts = []

    def drawText(self, *args):
        if args and isinstance(args[-1], str):
            self.texts.append(args[-1])
        return self._p.drawText(*args)

    def __getattr__(self, name):
        return getattr(self._p, name)


# 注入数据：不同星等 + 1 个地平线下体
MINOR = [
    {"name": "大彗星C/2020", "type": "comet", "mag": 1.0, "altitude": 80.0, "azimuth": 10.0},
    {"name": "灶神星", "type": "asteroid", "mag": 5.1, "altitude": 80.0, "azimuth": 60.0},
    {"name": "智神星", "type": "asteroid", "mag": 7.0, "altitude": 80.0, "azimuth": 120.0},
    {"name": "暗小行星X", "type": "asteroid", "mag": 12.0, "altitude": 80.0, "azimuth": 180.0},
    {"name": "地平下小行星", "type": "asteroid", "mag": 6.0, "altitude": -10.0, "azimuth": 240.0},
]

# 设备索引 -> 期望被绘制的天体名集合
EXPECT = {
    0: {"大彗星C/2020", "灶神星"},                          # 肉眼 5.5
    1: {"大彗星C/2020", "灶神星", "智神星"},                # 双筒 9.0
    3: {"大彗星C/2020", "灶神星", "智神星", "暗小行星X"},    # 大型 99.0
}


def set_device(chart, idx):
    chart._device_index = idx
    chart._device_config = DEVICE_CONFIGS[idx]


def run_2d():
    from app.widgets.star_chart import StarChart

    chart = StarChart()
    chart.resize(900, 700)
    chart._show_minor = True
    chart._minor = list(MINOR)
    failures = []
    with mock.patch.object(type(config), "is_pro", new_callable=mock.PropertyMock, return_value=True):
        for idx, expect in EXPECT.items():
            set_device(chart, idx)
            img = QImage(900, 700, QImage.Format_ARGB32)
            real = QPainter(img)
            rec = RecordingPainter(real)
            chart._draw_minor(rec, 450, 350, 280)
            real.end()
            drawn = set(rec.texts)
            if drawn != expect:
                failures.append(f"[2D/dev{idx}] 应画 {sorted(expect)}，实际 {sorted(drawn)}")
    return failures


def run_gl():
    try:
        from app.widgets.gl_hybrid_chart import GLHybridChart
    except Exception as exc:  # pragma: no cover
        return [f"[GL] 导入失败: {exc}"]

    chart = GLHybridChart()
    chart.resize(900, 700)
    chart._show_minor = True
    chart._minor = list(MINOR)
    # 无头环境无 GL 上下文，_hit_pt 依赖 GL 视口返回 None；stub 掉几何映射，
    # 仅验证「设备星等过滤 + 绘制收集」分支（过滤逻辑在 _hit_pt 之后、绘制之前）。
    chart._hit_pt = lambda alt, az, w, h: QPointF(450.0, 350.0)
    failures = []
    with mock.patch.object(type(config), "is_pro", new_callable=mock.PropertyMock, return_value=True):
        for idx, expect in EXPECT.items():
            set_device(chart, idx)
            img = QImage(900, 700, QImage.Format_ARGB32)
            real = QPainter(img)
            rec = RecordingPainter(real)
            chart._ov_minor(rec, 900, 700)
            real.end()
            drawn = set(rec.texts)
            if drawn != expect:
                failures.append(f"[GL/dev{idx}] 应画 {sorted(expect)}，实际 {sorted(drawn)}")
    return failures


def src_guard():
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    f1 = os.path.join(base, "app", "widgets", "star_chart.py")
    f2 = os.path.join(base, "app", "widgets", "gl_hybrid_chart.py")
    s1 = open(f1, encoding="utf-8").read()
    s2 = open(f2, encoding="utf-8").read()
    fails = []
    if 'if mag > _minor_cutoff:' not in s1:
        fails.append("[src] star_chart.py 缺少 _minor_cutoff 设备星等过滤")
    if 'if mag > min(self._device_config["mag_limit"]' not in s2:
        fails.append("[src] gl_hybrid_chart.py 缺少 mag_limit 设备星等过滤")
    return fails


def main():
    app = QApplication.instance() or QApplication([])
    failures = run_2d() + run_gl() + src_guard()
    if failures:
        print("FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print(f"OK: 小行星/彗星在 肉眼/双筒/大型望远镜 下分别显示 "
          f"{len(EXPECT[0])}/{len(EXPECT[1])}/{len(EXPECT[3])} 个，已正确跟随设备星等上限")
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
