import tempfile
import os, sys, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPainter, QImage, QColor
from PySide6.QtCore import Qt, QPointF

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
app = QApplication(sys.argv)

from app.config import config
config.mode = "professional"
config.pro_settings["show_dso"] = True
config.pro_settings["dso_max_mag"] = 12
config.pro_settings["dso_min_alt"] = 0

from app.widgets.star_chart import StarChart, _DSO_CAT_COLORS

chart = StarChart()
chart.resize(720, 520)
chart._view_scale = 1.0
chart._view_offset = QPointF(0, 0)
chart._jd_cache = 0.5
chart._show_dso = True
chart._show_dso_nebula = chart._show_dso_cluster = chart._show_dso_galaxy = True

# 注入样例 DSO：横跨星等 3~12、覆盖星云/星团/星系
samples = [
    ("M31", "仙女座星系", "旋涡星系", 3.4),
    ("M42", "猎户座大星云", "发射星云", 4.0),
    ("M45", "昴星团", "疏散星团", 1.6),
    ("M13", "武仙座球状星团", "球状星团", 5.8),
    ("M51", "涡状星系", "旋涡星系", 8.4),
    ("M57", "环状行星状星云", "行星状星云", 8.8),
    ("M81", "波德星系", "旋涡星系", 6.9),
    ("M104", "草帽星系", "椭圆星系", 8.0),
    ("M27", "哑铃星云", "行星状星云", 7.4),
    ("M11", "野鸭星团", "疏散星团", 6.3),
    ("NGC7000", "北美洲星云", "发射星云", 4.0),
    ("M33", "三角座星系", "旋涡星系", 5.7),
    ("M3", "球状星团M3", "球状星团", 6.2),
    ("M76", "小哑铃星云", "行星状星云", 10.1),
    ("M101", "风车星系", "旋涡星系", 7.9),
    ("M97", "枭状星云", "行星状星云", 9.9),
    ("M5", "球状星团M5", "球状星团", 5.6),
    ("M44", "鬼星团", "疏散星团", 3.1),
    ("IC1396", "象鼻星云", "发射星云", 3.5),
    ("M64", "黑眼星系", "旋涡星系", 8.5),
    ("M78", "反射星云M78", "反射星云", 8.3),
    ("M110", "椭圆星系M110", "椭圆星系", 8.1),
    ("M71", "球状星团M71", "球状星团", 8.2),
    ("M103", "疏散星团M103", "疏散星团", 7.4),
    ("M74", "旋涡星系M74", "旋涡星系", 9.4),
]
chart._dsos = [
    {"id": s[0], "name": s[1], "type": s[2], "mag": s[3], "ra": 0, "dec": 0}
    for s in samples
]
# 给可见性字典：altitude 都设为可见范围
chart._dso_visibility = [
    {"id": s[0], "altitude": 50 + (i % 30), "name": s[1], "type": s[2]}
    for i, s in enumerate(samples)
]

img = QImage(720, 520, QImage.Format.Format_RGB32)
img.fill(QColor(11, 14, 26))
painter = QPainter(img)
painter.setRenderHint(QPainter.RenderHint.Antialiasing)
# 背景网格圈（仅作参照）
painter.setPen(QColor(40, 46, 64))
for rr in (60, 120, 180, 240):
    painter.drawEllipse(QPointF(360, 260), rr, rr)

chart._draw_dso(painter, 360, 260, 240)
painter.end()

out = os.path.join(tempfile.gettempdir(), "dso_render.png")
img.save(out)
print("SAVED", out)
print("labeled( brightest, mag<=~6.2 ) should be orange/cyan/purple, size-scaled")
print("brightness(M31 mag3.4)=", max(0.0, min(1.0, (12-3.4)/6.0)))
print("brightness(M74 mag9.4)=", max(0.0, min(1.0, (12-9.4)/6.0)))
