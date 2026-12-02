"""按地理方位展示观测点周边的总云量预报。"""
from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QComboBox, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from shiboken6 import isValid

from app.api.cloud_map import SIDE, STEP_KM, fetch_cloud_map, worldview_url
from app.config import config
from app.core import background_worker
from app.core.time_utils import site_tz
from app.theme import Theme
from app.widgets.glass_card import GlassCard


class CloudMapCard(GlassCard):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.set_title("观测点周边云量")
        self._key = self._request = self._data = None
        content = self.content_layout()
        self.status = QLabel("等待获取云量预报")
        self.status.setWordWrap(True)
        content.addWidget(self.status)

        row = QHBoxLayout()
        grid = QGridLayout()
        grid.setSpacing(2)
        self.cells = []
        for index in range(SIDE ** 2):
            cell = QLabel("—")
            cell.setFixedSize(46, 46)
            cell.setAlignment(Qt.AlignmentFlag.AlignCenter)
            grid.addWidget(cell, index // SIDE, index % SIDE)
            self.cells.append(cell)
        row.addLayout(grid)
        side = QVBoxLayout()
        side.setSpacing(6)
        self.hour = QComboBox()
        self.hour.setAccessibleName("云量预报有效时刻")
        self.hour.currentIndexChanged.connect(self._draw)
        side.addWidget(self.hour)
        self.legend = QLabel(
            f"北 ↑　东 →\n中心蓝框为观测点\n相邻采样点约 {STEP_KM} km\n"
            "深色少云 · 浅色多云\n— 缺测")
        self.legend.setWordWrap(True)
        side.addWidget(self.legend)
        self.retry = QPushButton("重新获取云量")
        self.retry.clicked.connect(lambda: self.refresh(force=True))
        side.addWidget(self.retry)
        side.addStretch()
        row.addSpacing(14)
        row.addLayout(side, 1)
        content.addLayout(row)
        credit = QLabel('数值模式预报 · <a href="https://open-meteo.com/">Open-Meteo</a>')
        credit.setOpenExternalLinks(True)
        credit.setWordWrap(True)
        content.addWidget(credit)
        self.imagery = QPushButton("查看卫星影像 · NASA Worldview ↗")
        self.imagery.clicked.connect(self._open_imagery)
        content.addWidget(self.imagery)
        note = QLabel("卫星影像打开当前 UTC 日期的白天过境真彩色图。当天拼图可能尚未覆盖此地，夜间可回看前一日。")
        note.setWordWrap(True)
        content.addWidget(note)
        self._clock = QTimer(self)
        self._clock.setInterval(60000)
        self._clock.timeout.connect(self.refresh)
        self._draw()

    def showEvent(self, event):
        super().showEvent(event)
        self._clock.start()

    def hideEvent(self, event):
        self._clock.stop()
        super().hideEvent(event)

    def refresh(self, force=False):
        if not isValid(self):
            return
        start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        lat, lon = config.latitude, config.longitude
        key = (lat, lon, start)
        if key == self._key and not force:
            if self._data and self._tz != site_tz():
                self._set_hours()
            return
        self._key = key
        token = object()
        self._request = token
        self._data = None
        self.hour.clear()
        self.hour.setEnabled(False)
        self.retry.hide()
        self.status.setText(f"{lat:.2f}°, {lon:.2f}° · 正在获取周边云量…")
        self._draw()

        def is_current():
            if not isValid(self) or self._request is not token:
                return False
            if (config.latitude, config.longitude) != (lat, lon):
                self._key = None
                return False
            return True

        def ready(data):
            if is_current():
                self._data = data
                self._set_hours()
                self.hour.setEnabled(True)

        def failed(_error):
            if is_current():
                self.status.setText("云量预报暂不可用，请稍后重试。")
                self.retry.show()

        background_worker.run_in_background(lambda: fetch_cloud_map(lat, lon, start),
                                            on_finished=ready, on_error=failed)

    def _set_hours(self):
        index = max(0, self.hour.currentIndex())
        self._tz = site_tz()
        self.hour.blockSignals(True)
        self.hour.clear()
        for stamp in self._data.times:
            self.hour.addItem(stamp.astimezone(self._tz).strftime("%m-%d %H:%M %z"))
        self.hour.setCurrentIndex(index)
        self.hour.blockSignals(False)
        self._draw()

    def _draw(self, _index=None):
        index = self.hour.currentIndex()
        frame = self._data.frames[index] if self._data and index >= 0 else [None] * len(self.cells)
        center = len(frame) // 2
        if self._data:
            lat, lon = self._data.points[center]
            available = sum(v is not None for v in frame)
            polar = " · 极点方向以所设经线为参考" if abs(lat) == 90 else ""
            self.status.setText(f"观测点 {lat:.2f}°, {lon:.2f}° · 有效采样 {available}/{len(frame)}{polar}")
        for i, (cell, value) in enumerate(zip(self.cells, frame)):
            if value is None:
                color = Theme.BG_ELEVATED
            else:
                # 深蓝到浅灰蓝的单调亮度梯度；格内数字便于精确比较。
                color = QColor(25 + round(value * 1.87), 49 + round(value * 1.74),
                               79 + round(value * 1.54)).name()
            fg = "#132941" if value is not None and value >= 46 else "#F5F8FB"
            border = "3px solid #499BFF" if i == center else "1px solid transparent"
            cell.setStyleSheet(f"background:{color}; color:{fg}; border:{border}; border-radius:3px;")
            cell.setText("—" if value is None else f"{value}%")
            if self._data:
                lat, lon = self._data.points[i]
                cell.setToolTip(f"采样点 {lat:.3f}°, {lon:.3f}° · {cell.text()}")
            else:
                cell.setToolTip("")

    def _open_imagery(self):
        url = worldview_url(config.latitude, config.longitude, datetime.now(timezone.utc).date())
        QDesktopServices.openUrl(QUrl(url))
