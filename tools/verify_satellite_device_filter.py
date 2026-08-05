"""无头验证：人造卫星可见性跟随观测设备的星等上限。

背景：用户报「不论选什么观测设备，人造卫星都一直显示」。诊断发现
_star_chart._draw_satellites 与 gl_hybrid_chart._ov_sats 只判断 alt<-5，
完全没套用 device_config["mag_limit"]（与小行星/彗星修复前同理）。本脚本回归此修复。

做法：注入 7 颗卫星（带典型星等 mag），对肉眼/双筒/大型望远镜分别设 _device_config，
调用绘制函数，断言被绘制（进入命中列表）的卫星集合随设备星等上限变化。

期望（mag_limit: 肉眼 5.5 / 双筒 9.0 / 大型 99.0）：
  肉眼  -> ISS(-1.8) 天宫(1.5) 哈勃(3.0)                      = 3
  双筒  -> 上述3 + 哨兵6(6.5) 星链1000(7.5) 星链1001(7.5)     = 6
  大型  -> 上述6 + 韦伯(25.0, L2深空)                         = 7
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


# 注入 7 颗卫星：与 SATELLITE_CATALOG 同典型星等，高度均为正、方位各异
SAT = [
    {"name": "ISS (国际空间站)", "norad": 25544, "color": "#FFFFFF", "is_primary": True,
     "mag": -1.8, "altitude": 80.0, "azimuth": 10.0, "ra": 0, "dec": 0, "distance_km": 400, "trajectory": []},
    {"name": "天宫空间站", "norad": 48274, "color": "#FFD700", "is_primary": True,
     "mag": 1.5, "altitude": 78.0, "azimuth": 60.0, "ra": 0, "dec": 0, "distance_km": 400, "trajectory": []},
    {"name": "哈勃望远镜", "norad": 20580, "color": "#6C8CFF", "is_primary": True,
     "mag": 3.0, "altitude": 75.0, "azimuth": 110.0, "ra": 0, "dec": 0, "distance_km": 600, "trajectory": []},
    {"name": "韦伯望远镜", "norad": 50463, "color": "#B8860B", "is_primary": True,
     "mag": 25.0, "altitude": 72.0, "azimuth": 160.0, "ra": 0, "dec": 0, "distance_km": 1500000, "trajectory": []},
    {"name": "哨兵6号", "norad": 44713, "color": "#4CAF50", "is_primary": False,
     "mag": 6.5, "altitude": 70.0, "azimuth": 200.0, "ra": 0, "dec": 0, "distance_km": 1300, "trajectory": []},
    {"name": "星链-1000", "norad": 54222, "color": "#A8C8FF", "is_primary": False,
     "mag": 7.5, "altitude": 68.0, "azimuth": 250.0, "ra": 0, "dec": 0, "distance_km": 550, "trajectory": []},
    {"name": "星链-1001", "norad": 54223, "color": "#A8C8FF", "is_primary": False,
     "mag": 7.5, "altitude": 66.0, "azimuth": 300.0, "ra": 0, "dec": 0, "distance_km": 550, "trajectory": []},
]

# 设备索引 -> 期望被绘制的卫星名集合
EXPECT = {
    0: {"ISS (国际空间站)", "天宫空间站", "哈勃望远镜"},
    1: {"ISS (国际空间站)", "天宫空间站", "哈勃望远镜", "哨兵6号", "星链-1000", "星链-1001"},
    3: {"ISS (国际空间站)", "天宫空间站", "哈勃望远镜", "韦伯望远镜", "哨兵6号", "星链-1000", "星链-1001"},
}


def set_device(chart, idx):
    chart._device_index = idx
    chart._device_config = DEVICE_CONFIGS[idx]


def run_2d():
    from app.widgets.star_chart import StarChart

    chart = StarChart()
    chart.resize(900, 700)
    chart._show_satellites = True
    chart._view_scale = 1.0
    chart._satellites = [dict(s) for s in SAT]
    failures = []
    with mock.patch.object(type(config), "is_pro", new_callable=mock.PropertyMock, return_value=True):
        for idx, expect in EXPECT.items():
            set_device(chart, idx)
            chart._hit_satellites_list.clear()
            img = QImage(900, 700, QImage.Format_ARGB32)
            real = QPainter(img)
            chart._draw_satellites(real, 450, 350, 280)
            real.end()
            drawn = {s["name"] for s in chart._hit_satellites_list}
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
    chart._show_satellites = True
    chart._satellites = [dict(s) for s in SAT]
    # 无头环境无 GL 上下文，_hit_pt 依赖 GL 视口返回 None；stub 掉几何映射，
    # 仅验证「设备星等过滤 + 命中收集」分支（过滤逻辑在 _hit_pt 之前）。
    chart._hit_pt = lambda alt, az, w, h: QPointF(450.0, 350.0)
    failures = []
    with mock.patch.object(type(config), "is_pro", new_callable=mock.PropertyMock, return_value=True):
        for idx, expect in EXPECT.items():
            set_device(chart, idx)
            chart._hit_sats.clear()
            img = QImage(900, 700, QImage.Format_ARGB32)
            real = QPainter(img)
            chart._ov_sats(real, 900, 700)
            real.end()
            drawn = {s["name"] for s in chart._hit_sats}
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
    if 'if sat.get("mag", 99) > _sat_cutoff:' not in s1:
        fails.append("[src] star_chart.py 缺少卫星设备星等过滤")
    if 'if sat.get("mag",99) > _sat_cutoff:' not in s2:
        fails.append("[src] gl_hybrid_chart.py 缺少卫星设备星等过滤")
    return fails


def main():
    app = QApplication.instance() or QApplication([])
    failures = run_2d() + run_gl() + src_guard()
    if failures:
        print("FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print(f"OK: 人造卫星在 肉眼/双筒/大型望远镜 下分别显示 "
          f"{len(EXPECT[0])}/{len(EXPECT[1])}/{len(EXPECT[3])} 颗，已正确跟随设备星等上限")
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
