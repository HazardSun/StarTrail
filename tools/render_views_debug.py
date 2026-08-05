import tempfile
"""无头渲染 settings_view / calendar_view 到 PNG，定位黑框位置。

模拟真实窗口背景（BG_PRIMARY），让未绘制背景的容器区域呈现与真实 GUI 一致的深空黑，
从而能直观看到「文字背后黑框 / 卡片发黑」等问题。
"""
import sys
import os

sys.path.insert(0, os.getcwd())

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPainter, QImage
from PySide6.QtCore import Qt

from app.theme import Theme
from app.views.settings_view import SettingsView
from app.views.calendar_view import CalendarView

app_qt = QApplication(sys.argv)

for name, View in [("settings", SettingsView), ("calendar", CalendarView)]:
    if name == "settings":
        w, h = 940, 780
    else:
        w, h = 1280, 840
    v = View()
    v.resize(w, h)
    v.adjustSize()
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(Theme.qcolor(Theme.BG_PRIMARY))  # 模拟窗口背景（深空黑）
    v.render(img)
    img.save(os.path.join(tempfile.gettempdir(), f"{name}.png"))
    print(f"{name}: saved {w}x{h}")
