import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.theme import Theme


COLOR_MAP = {
    "success": "#4CAF50",
    "warning": "#FFA726",
    "danger": "#EF5350",
}


class SeeingChart(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._data = []
        self.setAccessibleName("逐小时视宁度，单位角秒，越小越好")
        self.setMinimumHeight(112)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def set_data(self, hourly_data):
        self._data = []
        readings = []
        for row in hourly_data or ():
            value = row.get("seeing")
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                value = None
            hour = row.get("hour", "")
            self._data.append((hour, value, row.get("color")))
            reading = "缺测" if value is None else f"{value:g} 角秒"
            readings.append(f"{hour} {reading}")
        details = "，".join(readings) or "暂无视宁度数据"
        self.setAccessibleDescription(details)
        self.setToolTip(details)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            self._draw(painter)
        finally:
            painter.end()

    def _draw(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(Theme.font(8))
        metrics = painter.fontMetrics()
        line_height = metrics.height()
        w, h = self.width(), self.height()
        painter.setPen(QColor(Theme.TEXT_MUTED))
        valid = [i for i, (_, value, _) in enumerate(self._data) if value is not None]
        if not valid:
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无视宁度数据")
            return

        title = "角秒（越小越好）"
        if metrics.horizontalAdvance(title) > w:
            title = "角秒"
        painter.drawText(QRectF(0, 0, w, line_height), Qt.AlignmentFlag.AlignLeft, title)

        # A zero-based scale keeps lower (better) seeing at the top.
        upper = max(2, math.ceil(max(self._data[i][1] for i in valid)))
        ticks = (0, upper / 2, upper)
        left = max(metrics.horizontalAdvance(f"{v:g}") for v in ticks) + 5
        right = w - 5
        top, bottom = line_height + 5, h - line_height - 7
        if left >= right or top >= bottom:
            return
        count = len(self._data)

        def x_at(i):
            return (left + right) / 2 if count == 1 else left + (right - left) * i / (count - 1)

        def y_at(value):
            return top + (value / upper) * (bottom - top)

        for value in ticks:
            y = y_at(value)
            painter.setPen(QPen(Theme.qcolor(Theme.TEXT_MUTED, 100), 1, Qt.PenStyle.DotLine))
            painter.drawLine(QPointF(left, y), QPointF(right, y))
            painter.setPen(QColor(Theme.TEXT_MUTED))
            rect = QRectF(0, y - line_height / 2, left - 4, line_height)
            painter.drawText(rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{value:g}")

        previous = None
        for i, (_, value, _) in enumerate(self._data):
            if value is None:
                previous = None
                continue
            point = QPointF(x_at(i), y_at(value))
            if previous is not None:
                painter.setPen(QPen(QColor(Theme.ACCENT), 1.5))
                painter.drawLine(previous, point)
            previous = point

        painter.setPen(Qt.PenStyle.NoPen)
        for i in valid:
            _, value, color = self._data[i]
            painter.setBrush(QColor(COLOR_MAP.get(color, Theme.ACCENT)))
            painter.drawEllipse(QPointF(x_at(i), y_at(value)), 3, 3)

        # Reserve space for complete time labels, including at both edges.
        labels = valid if len(valid) == 1 else range(count)
        label_width = max(metrics.horizontalAdvance(self._data[i][0]) for i in labels) + 2
        def label_left(i):
            return max(0, min(w - label_width, x_at(i) - label_width / 2))

        last_left = label_left(labels[-1])
        previous_right = -5
        painter.setPen(QColor(Theme.TEXT_MUTED))
        for i in labels:
            x = label_left(i)
            if x < previous_right + 5:
                continue
            if labels[0] < i < labels[-1] and x + label_width + 5 > last_left:
                continue
            rect = QRectF(x, h - line_height, label_width, line_height)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._data[i][0])
            previous_right = x + label_width
