import tempfile
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPainter, QImage, QColor
from PySide6.QtCore import Qt, QPointF

app = QApplication(sys.argv)
from app.config import config
config.mode = "professional"
config.pro_settings["show_dso"] = True
config.pro_settings["dso_max_mag"] = 99   # 默认不额外限制，由设备驱动
config.pro_settings["dso_min_alt"] = 0

from app.widgets.star_chart import StarChart, _DSO_CAT_COLORS
from app.api.astronomy_api import DEVICE_CONFIGS

samples = [
    ("M45", "昴星团", "疏散星团", 1.6), ("M44", "鬼星团", "疏散星团", 3.1),
    ("IC1396", "象鼻星云", "发射星云", 3.5), ("M31", "仙女座星系", "旋涡星系", 3.4),
    ("M42", "猎户座大星云", "发射星云", 4.0), ("NGC7000", "北美洲星云", "发射星云", 4.0),
    ("M33", "三角座星系", "旋涡星系", 5.7), ("M5", "球状星团M5", "球状星团", 5.6),
    ("M13", "武仙座球状星团", "球状星团", 5.8), ("M3", "球状星团M3", "球状星团", 6.2),
    ("M11", "野鸭星团", "疏散星团", 6.3), ("M81", "波德星系", "旋涡星系", 6.9),
    ("M27", "哑铃星云", "行星状星云", 7.4), ("M103", "疏散星团M103", "疏散星团", 7.4),
    ("M104", "草帽星系", "椭圆星系", 8.0), ("M110", "椭圆星系M110", "椭圆星系", 8.1),
    ("M71", "球状星团M71", "球状星团", 8.2), ("M78", "反射星云M78", "反射星云", 8.3),
    ("M51", "涡状星系", "旋涡星系", 8.4), ("M64", "黑眼星系", "旋涡星系", 8.5),
    ("M101", "风车星系", "旋涡星系", 7.9), ("M57", "环状行星状星云", "行星状星云", 8.8),
    ("M74", "旋涡星系M74", "旋涡星系", 9.4), ("M97", "枭状星云", "行星状星云", 9.9),
    ("M76", "小哑铃星云", "行星状星云", 10.1),
]

def render(device_idx, out_path):
    chart = StarChart()
    chart.resize(720, 520)
    chart._view_scale = 1.0; chart._view_offset = QPointF(0, 0); chart._jd_cache = 0.5
    chart._show_dso = True
    chart._show_dso_nebula = chart._show_dso_cluster = chart._show_dso_galaxy = True
    chart._device_config = DEVICE_CONFIGS[device_idx]
    chart._dsos = [{"id": s[0], "name": s[1], "type": s[2], "mag": s[3], "ra": i*15.0, "dec": 0} for i, s in enumerate(samples)]
    chart._dso_visibility = [{"id": s[0], "altitude": 50 + (i % 30), "name": s[1], "type": s[2], "ra": i*15.0, "dec": 0} for i, s in enumerate(samples)]

    cutoff = min(chart._device_config["mag_limit"], config.pro_settings.get("dso_max_mag", 99))
    vis = [s for s in samples if s[3] <= cutoff]
    print(f"{chart._device_config['name']:8s} cutoff={cutoff:5.1f} -> 可见样例 {len(vis)}/{len(samples)}")

    img = QImage(720, 520, QImage.Format.Format_RGB32)
    img.fill(QColor(11, 14, 26))
    p = QPainter(img); p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor(40, 46, 64))
    for rr in (60, 120, 180, 240): p.drawEllipse(QPointF(360, 260), rr, rr)
    chart._draw_dso(p, 360, 260, 240)
    p.end()
    img.save(out_path)
    print("  saved", out_path)

render(0, os.path.join(tempfile.gettempdir(), "dso_naked.png"))      # 肉眼 5.5
render(1, os.path.join(tempfile.gettempdir(), "dso_binocular.png"))  # 双筒 9.0
render(2, os.path.join(tempfile.gettempdir(), "dso_small_tel.png"))  # 小望远镜 12.0
render(3, os.path.join(tempfile.gettempdir(), "dso_large_tel.png"))  # 大望远镜 99
