"""Offline gnomonic finder chart using all catalog stars in the selected field."""
import math

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from app.api.observing_catalog import separation, sky_basis, sky_direction


class FinderChart(QWidget):
    measured = Signal(str)
    zoomed = Signal(float)
    target_available = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.catalog = self._target = None
        self.center = (0., 0.)
        self.width_deg = 8.
        self.flip_x = self.flip_y = False
        self.measure = False
        self.points = []
        self.drag = None
        self.setMinimumHeight(190)
        self.setAccessibleName("离线寻星图")
        self.setToolTip("滚轮缩放，拖动平移，双击回到目标。量角模式下点选两个位置。")

    @property
    def target(self):
        return self._target

    @target.setter
    def target(self, row):
        had_target = self._target is not None
        self._target = row
        if had_target != (row is not None):
            self.target_available.emit(row is not None)

    def set_target(self, row):
        self.target = row
        self.center = row["ra_deg"], row["dec_deg"]
        self.points.clear()
        self.measured.emit("")
        self.update()

    def scale(self):
        return max(self.width(), 1) / (2 * math.tan(math.radians(self.width_deg / 2)))

    def sky_at(self, point, center):
        use = sky_basis(*center)
        east = (point.x() - self.width()/2) / self.scale() * (1 if self.flip_x else -1)
        north = (point.y() - self.height()/2) / self.scale() * (1 if self.flip_y else -1)
        return sky_direction(use[0] + east*use[1] + north*use[2])

    def project(self, coord):
        b = sky_basis(*self.center)
        v = sky_basis(*coord)[0]
        z = v @ b[0]
        if z <= 0:
            return None
        x = self.scale() * (v @ b[1]) / z * (1 if self.flip_x else -1)
        y = self.scale() * (v @ b[2]) / z * (1 if self.flip_y else -1)
        return QPointF(x + self.width()/2, y + self.height()/2)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#0b1221"))
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w,h = self.width(), self.height()
        if self.catalog is None or self.target is None:
            p.setPen(QColor("#b6c6d8"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "选择目标以显示寻星图")
            return
        scale = self.scale()
        idx, xs, ys = self.catalog.field(*self.center, w/(2*scale), h/(2*scale))
        sx, sy = -1 if self.flip_x else 1, -1 if self.flip_y else 1
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#d9e5f3"))
        for i,x,y in zip(idx,xs,ys):
            radius = max(.7, 2.5-self.catalog.mag[i]*.17)
            p.drawEllipse(QPointF(w/2+sx*x*scale,h/2+sy*y*scale), radius, radius)
        target = self.project((self.target["ra_deg"], self.target["dec_deg"]))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#ffb653"), 1.5))
        if target is not None:
            p.drawEllipse(target,8,8)
            p.drawText(target+QPointF(11,-7), self.target["name"])
        points = [self.project(point) for point in self.points]
        for point in points:
            if point is not None:
                p.drawEllipse(point,4,4)
        if len(points)==2 and None not in points:
            p.drawLine(*points)
        p.setPen(QColor("#a7becf"))
        up = "南" if self.flip_y else "北"
        left = "西" if self.flip_x else "东"
        p.drawText(10,19,f"{up} ↑    {left} ←")
        span = max(1, w//5)
        deg = math.degrees(math.atan(span/scale))
        p.drawLine(12,h-12,12+span,h-12)
        p.drawText(12,h-18,f"{deg:.2f}°")
        p.drawText(w-120,h-12,f"视场内 {len(idx)} 颗星")

    def wheelEvent(self, event):
        self.zoomed.emit(max(.1,min(30.,self.width_deg * (0.8 if event.angleDelta().y()>0 else 1.25))))
        event.accept()

    def mousePressEvent(self, event):
        if not self.target or event.button()!=Qt.MouseButton.LeftButton:
            return
        if self.measure:
            if len(self.points)==2:
                self.points.clear()
            self.points.append(self.sky_at(event.position(), self.center))
            self.measured.emit(f"角距 {separation(*self.points):.3f}°" if len(self.points)==2 else "请选择第二个位置")
            self.update()
        else:
            self.drag = event.position(), self.center

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            origin, center = self.drag
            self.center = self.sky_at(QPointF(self.width()/2,self.height()/2) + origin - event.position(), center)
            self.update()

    def mouseReleaseEvent(self, event):
        self.drag = None

    def mouseDoubleClickEvent(self, event):
        if self.target:
            self.set_target(self.target)
