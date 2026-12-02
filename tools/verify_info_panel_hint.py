"""无头验证：单击天体的信息面板提示行统一为「📖 详细知识: 双击了解详情」。

覆盖 2D 渲染器 StarChart._draw_info_panel 与 GL 渲染器 GLHybridChart._ov_info。
断言：
  1. 每类天体都出现且仅出现一次统一提示行；
  2. 不再出现任何外部站点名（N2YO / JetPhotos / 浏览器打开）。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

HINT = "📖 详细知识: 双击了解详情"
FORBIDDEN = ("N2YO", "JetPhotos", "科学图像", "卫星追踪")


class RecordingPainter:
    """包装真实 QPainter，记录所有 drawText 文本。"""

    def __init__(self, painter):
        self._p = painter
        self.texts = []

    def drawText(self, *args):
        if args and isinstance(args[-1], str):
            self.texts.append(args[-1])
        return self._p.drawText(*args)

    def __getattr__(self, name):
        return getattr(self._p, name)


SAMPLES = [
    ("dso", {"type": "dso", "name": "M31", "id": "M031", "altitude": 40.0, "azimuth": 120.0}),
    ("satellite", {"type": "satellite", "name": "ISS", "norad": 25544,
                   "distance_km": 420.0, "altitude": 55.0, "azimuth": 200.0}),
    ("aircraft_with_reg", {"type": "aircraft", "name": "CCA1234", "callsign": "CCA1234",
                           "registration": "B-2020", "altitude": 30.0, "azimuth": 90.0}),
    ("aircraft_no_reg", {"type": "aircraft", "name": "UNKNOWN", "callsign": "----",
                         "altitude": 25.0, "azimuth": 95.0}),
    ("star", {"type": "star", "name": "织女星", "mag": 0.03, "altitude": 60.0, "azimuth": 80.0}),
    ("planet", {"type": "planet", "name": "火星", "distance_au": 0.8,
                "altitude": 35.0, "azimuth": 150.0}),
    ("sun", {"type": "sun", "name": "太阳", "altitude": 45.0, "azimuth": 180.0}),
    ("moon", {"type": "moon", "name": "月亮", "altitude": 20.0, "azimuth": 100.0}),
    # 之前完全没有提示行的类型
    ("asteroid", {"type": "asteroid", "name": "灶神星", "mag": 6.5,
                  "altitude": 15.0, "azimuth": 210.0}),
    ("comet", {"type": "comet", "name": "彗星 C/2026", "mag": 8.2,
               "altitude": 12.0, "azimuth": 260.0}),
]


def run_2d():
    from app.widgets.star_chart import StarChart

    chart = StarChart()
    chart.resize(900, 700)
    failures = []
    for label, obj in SAMPLES:
        chart._selected_obj = obj
        img = QImage(900, 700, QImage.Format_ARGB32)
        real = QPainter(img)
        rec = RecordingPainter(real)
        chart._draw_info_panel(rec, 450, 350, 300)
        real.end()
        joined = "\n".join(rec.texts)
        n = rec.texts.count(HINT)
        if n != 1:
            failures.append(f"[2D/{label}] 提示行出现 {n} 次（应为 1）:\n{joined}")
        for bad in FORBIDDEN:
            if bad in joined:
                failures.append(f"[2D/{label}] 仍含被禁文案 {bad!r}:\n{joined}")
    return failures


def run_gl():
    try:
        from app.widgets.gl_hybrid_chart import GLHybridChart
    except Exception as exc:  # pragma: no cover
        return [f"[GL] 导入失败: {exc}"]

    chart = GLHybridChart()
    chart.resize(900, 700)
    failures = []
    for label, obj in SAMPLES:
        chart._selected_obj = obj
        chart._hovered = None
        img = QImage(900, 700, QImage.Format_ARGB32)
        real = QPainter(img)
        rec = RecordingPainter(real)
        chart._ov_info(rec, 900, 700)
        real.end()
        joined = "\n".join(rec.texts)
        if rec.texts.count(HINT) != 1:
            failures.append(f"[GL/{label}] 提示行缺失或重复:\n{joined}")
        for bad in FORBIDDEN:
            if bad in joined:
                failures.append(f"[GL/{label}] 仍含被禁文案 {bad!r}")
    return failures


def main():
    app = QApplication.instance() or QApplication([])
    failures = run_2d() + run_gl()
    if failures:
        print("FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print(f"OK: {len(SAMPLES)} 类天体 × 2 个渲染器，统一提示行均存在且无外部站点名")
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
