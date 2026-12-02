"""Specialist visual-observing tools with source-labelled, offline reference data."""
import csv
import math
from datetime import timedelta, timezone
from time import monotonic

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QComboBox, QDateTimeEdit, QDoubleSpinBox, QFileDialog,
                               QGraphicsScene, QGraphicsView, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget)
from shiboken6 import isValid

from app.api import specialty
from app.api.astronomy_api import sky
from app.config import config
from app.api.minor_ephemeris import update_year
from app.api.observing_catalog import minor_target, specialty_target
from app.core import background_worker
from app.core.time_utils import site_now, site_tz
from app.theme import Theme


def lunar_disk(data):
    """Orthographic near side with selenographic north up and east to the right."""
    import numpy as np
    _, slat, slon, rows, elat, elon = data
    slat, slon, elat, elon = map(math.radians, (slat, slon, elat, elon))
    def project(lat, lon):
        return (math.cos(lat)*math.sin(lon-elon),
                math.cos(elat)*math.sin(lat)-math.sin(elat)*math.cos(lat)*math.cos(lon-elon),
                math.sin(elat)*math.sin(lat)+math.cos(elat)*math.cos(lat)*math.cos(lon-elon))
    sx, sy, sz = project(slat, slon)
    size = 240
    axis = np.linspace(-1, 1, size)
    x, y = np.meshgrid(axis, -axis)
    r2 = x*x + y*y
    lit = np.maximum(0, x*sx + y*sy + sz*np.sqrt(np.maximum(0, 1-r2)))
    gray = np.where(r2 <= 1, 37 + 190 * np.sqrt(lit), 8).astype(np.uint8)
    image = QImage(gray.data, size, size, gray.strides[0], QImage.Format.Format_Grayscale8).copy()
    pix = QPixmap.fromImage(image)
    pen = QPainter(pix)
    pen.setPen(QPen(QColor("#FFBC55"), 2))
    for r, _, above, _ in rows:
        if above > 0:
            px, py, _ = project(math.radians(r["lat"]), math.radians(r["lon"]))
            i, j = round((1 + px)*(size-1)/2), round((1-py)*(size-1)/2)
            pen.drawEllipse(i-3,j-3,6,6)
            pen.drawText(i+5,j+3,r["name"].split()[0])
    pen.end()
    return pix


class ComparisonChart(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.plot = QGraphicsScene(self)
        self.setScene(self.plot)
        self.setMinimumHeight(195)
        self.setBackgroundBrush(QColor(Theme.BG_PRIMARY))
        self.setSceneRect(-113, -115, 230, 230)

    def render_field(self, points, bright, faint):
        self.plot.clear()
        pen = QPen(QColor(Theme.TEXT_PRIMARY))
        for x1, y1, x2, y2 in ((-6,0,-2,0), (2,0,6,0), (0,-6,0,-2), (0,2,0,6)):
            self.plot.addLine(x1,y1,x2,y2,pen)
        for x, y, star in points:
            x *= 100
            y *= 100
            active = star["id"] in (bright, faint)
            hue = QColor(Theme.WARNING if active else Theme.TEXT_SECONDARY)
            self.plot.addEllipse(x-1.5,y-1.5,3,3,QPen(hue),hue)
            if active:
                label = self.plot.addSimpleText(str(star["label"]))
                label.setBrush(hue)
                label.setPos(x + 2, y - 6)
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)


class SpecialtyView(QWidget):
    target_requested = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._inflight = {}
        self._shown = {}
        self._revision = {}
        self._online_busy = set()
        outer = QVBoxLayout(self)
        title = QLabel("观测专题")
        title.setFont(Theme.h1())
        outer.addWidget(title)
        row = QHBoxLayout()
        row.addWidget(QLabel("观测点当地时间"))
        self.when = QDateTimeEdit()
        self.when.setCalendarPopup(True)
        self.when.setDisplayFormat("yyyy-MM-dd HH:mm")
        row.addWidget(self.when)
        now = QPushButton("现在")
        now.clicked.connect(self.set_now)
        row.addWidget(now)
        row.addStretch()
        outer.addLayout(row)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        self.texts = {}
        self.pages = {}
        for name in ("月面地貌", "行星与木卫", "双星", "变星估光", "小天体", "卫星过境"):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            self.tabs.addTab(scroll, name)
        self._build_tab(0)
        self.network_status = QLabel()
        self.network_status.setWordWrap(True)
        outer.addWidget(self.network_status)
        self.set_now()
        self.when.dateTimeChanged.connect(self.refresh)
        self.tabs.currentChanged.connect(self.refresh)

    def _build_tab(self, index):
        if index in self.pages:
            return
        page = QWidget()
        layout = self.pages[index] = QVBoxLayout(page)
        self.tabs.widget(index).setWidget(page)
        label = self.texts[index] = QLabel()
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(label)
        layout.addStretch()

        if index == 0:
            self.moon_disk = QLabel()
            self.moon_disk.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.moon_disk.setAccessibleName("月面照明示意与地貌位置，北上东右")
            layout.insertWidget(0, self.moon_disk)
        elif index == 1:
            self.update_jupiter = self._action(index, "从 JPL 获取所选 UTC 日的木卫事件",
                                               lambda: self._online("jupiter"))
        elif index == 2:
            self.catalog = specialty.catalog()
            self.double = self._selector(index, self.catalog["double"])
            self.double.currentIndexChanged.connect(self.refresh)
            self._action(index, "加入观测工作台", lambda: self._send_target(False))
        elif index == 3:
            self.catalog = specialty.catalog()
            self.variable = self._selector(index, self.catalog["variable"])
            self.variable.currentIndexChanged.connect(self.refresh)
            self._action(index, "加入观测工作台", lambda: self._send_target(True))
            self._build_comparison_chart()
        elif index == 4:
            sky._load_minor_bodies()
            self.minor_targets = [minor_target(body) for body in sky._MINOR_BODIES if body.get("horizons")]
            self.minor_combo = self._selector(index, self.minor_targets)
            self._action(index, "加入观测工作台", self._send_minor)
            self.update_minor = self._action(index, "从 JPL 更新所选 UTC 年的小天体星历",
                                             lambda: self._online("minor"))

    def _build_comparison_chart(self):
        self.chart = ComparisonChart()
        self.pages[3].insertWidget(2, self.chart, 1)
        controls = QGridLayout()
        self.pages[3].insertLayout(3, controls)
        self.bright, self.faint = QComboBox(), QComboBox()
        for i, (desc, combo) in enumerate((("亮比较星",self.bright), ("暗比较星",self.faint))):
            controls.addWidget(QLabel(desc), i, 0)
            controls.addWidget(combo, i, 1)
            combo.currentIndexChanged.connect(self._estimate)
        controls.addWidget(QLabel("从亮到暗的比例"), 2, 0)
        self.fraction = QDoubleSpinBox()
        self.fraction.setRange(0,1)
        self.fraction.setSingleStep(.1)
        self.fraction.setValue(.5)
        self.fraction.valueChanged.connect(self._estimate)
        controls.addWidget(self.fraction, 2, 1)
        self.estimate_label = QLabel()
        self.pages[3].insertWidget(4, self.estimate_label)
        self.save_button = self._action(3,"导出本次目视估光 CSV",self._save_estimate)

    def _selector(self, index, entries):
        combo = QComboBox()
        for row in entries:
            combo.addItem(row["name"])
        self.pages[index].insertWidget(0, combo)
        return combo

    def _action(self, index, title, callback):
        button = QPushButton(title)
        button.clicked.connect(callback)
        self.pages[index].insertWidget(self.pages[index].count() - 1, button)
        return button

    def set_now(self):
        self.when.setDateTime(QDateTime.fromString(site_now().strftime("%Y-%m-%d %H:%M"), "yyyy-MM-dd HH:mm"))

    def instant(self):
        wall = self.when.dateTime().toPython()
        return wall.replace(tzinfo=site_tz(), second=0, microsecond=0)

    def on_show(self):
        self.refresh()

    def _send_minor(self):
        index = self.minor_combo.currentIndex()
        if index >= 0:
            self.target_requested.emit(dict(self.minor_targets[index]))

    def _send_target(self, variable):
        r = (self.catalog["variable"][self.variable.currentIndex()] if variable
             else self.catalog["double"][self.double.currentIndex()])
        self.target_requested.emit(specialty_target(r, variable))

    def refresh(self, *_):
        i = self.tabs.currentIndex()
        if i < 0:
            return
        self._build_tab(i)
        if i == 2:
            r = self.catalog["double"][self.double.currentIndex()]
            self.texts[i].setText(
                f"WDS {r['wds']} · {r['pair']}\n{r['epoch']} 年测量　角距 {r['sep']:g}″　"
                f"位置角 {r['pa']}°（从北向东）\n分量星等 {r['mags'][0]:g} / {r['mags'][1]:g}\n"
                f"J2000 赤经 {r['ra']:.5f}°　赤纬 {r['dec']:+.5f}°\n来源　USNO 华盛顿双星目录")
            return
        if i == 3:
            self._variable()
            return
        at = self.instant()
        key = self._detail_key(i, at)
        shown = self._shown.get(i)
        if shown and shown[0] == key and (i != 5 or monotonic() - shown[1] < 300):
            return
        self._shown.pop(i, None)
        if i == 0:
            self.moon_disk.clear()
        self.texts[i].setText("正在读取观测数据…")
        if i in self._inflight:
            return
        self._inflight[i] = key

        def done(text, success=True):
            if not isValid(self):
                return
            self._inflight.pop(i, None)
            if key != self._detail_key(i, self.instant()):
                if self.tabs.currentIndex() == i:
                    self.refresh()
                return
            if i == 0:
                if isinstance(text, tuple):
                    text, data = text
                    self.moon_disk.setPixmap(lunar_disk(data))
                else:
                    self.moon_disk.clear()
            self.texts[i].setText(text)
            if success:
                self._shown[i] = key, monotonic()

        background_worker.run_in_background(lambda: self._details(i, at), on_finished=done,
            on_error=lambda err: done(f"该时刻的数据暂不可用。{err}", False))

    def _detail_key(self, index, at):
        return (at.isoformat(), config.latitude, config.longitude, self._revision.get(index, 0))

    @staticmethod
    def _details(index, at):
        utc = at.astimezone(timezone.utc)
        if index == 0:
            data = specialty.terrain(at)
            moon_alt, lat, lon, rows, _, _ = data
            lines = [f"月球在观测点的高度 {moon_alt:+.1f}°　月面太阳直射点 {lat:+.1f}°, {lon:+.1f}°",
                     "地貌中心太阳高度 0° 附近为晨昏线。正值为日照区，负值为阴影区。", ""]
            for r, sunlight, earth, side in rows:
                lines.append(f"{r['name']}　直径 {r['diameter']:g} km　纬 {r['lat']:+.2f}° / 经 {r['lon']:+.2f}°\n"
                             f"　太阳高度 {sunlight:+.1f}° · {side} · " + ("朝向观测者" if earth > 0 else "位于月球背向面"))
            return "\n".join([*lines, "", "月面照明示意图北上东右 · IAU/USGS 地名录 · JPL DE421 姿态 · 球形月面"]), data
        if index == 1:
            planets = [r for r in sky.get_planet_positions(at) if not r.get("synthetic")]
            lines = ["地平线上行星 · 赤道视直径（不含行星环）"]
            lines += [f"{r['name']}　{r['diameter_arcsec']:.1f}″　高度 {r['altitude']:.1f}°　"
                      f"星等约 {r['magnitude']:.1f}" for r in planets]
            if not planets:
                lines.append("当前没有可报告的地平线上行星。")
            lines += ["", f"木卫现象 · UTC {utc:%Y-%m-%d} · 地心视角",
                      "下列时段按观测点时间显示，边界取自 5 分钟采样。"]
            events = specialty.jupiter_day(utc.date())
            if events is None:
                lines.append("此日尚无离线资料，可从 JPL 获取。")
            elif not events:
                lines.append("该日的 5 分钟采样未记录到木卫现象。")
            else:
                midnight = utc.replace(hour=0,minute=0,second=0,microsecond=0)
                from skyfield.api import wgs84
                horizon = None
                if sky._ensure_loaded():
                    horizon = sky._earth + wgs84.latlon(config.latitude, config.longitude)
                for body, code, a, b in events:
                    begin, end = ((midnight + timedelta(minutes=n)).astimezone(at.tzinfo) for n in (a,b))
                    altitude = ""
                    if horizon is not None:
                        try:
                            mid = sky._ts.from_datetime(midnight + timedelta(minutes=(a + b) / 2))
                            jupiter = horizon.at(mid).observe(sky._planets["jupiter"])
                            altitude = f"　中点木星高度 {jupiter.apparent().altaz()[0].degrees:+.0f}°"
                        except ValueError:
                            pass
                    lines.append(f"{begin:%m-%d %H:%M} — {end:%m-%d %H:%M}　{specialty.JOVIAN_MOONS[body]}　{specialty.EVENTS[code]}{altitude}")
            return "\n".join([*lines, "", "JPL Horizons 卫星几何预报 · Skyfield / JPL DE421 行星位置"])
        if index == 4:
            objects = sky.get_minor_bodies(at)
            if not objects:
                return "所选时刻暂无可用星历。随包覆盖 2025–2028 年，可按 UTC 年联网更新。"
            lines = ["JPL Horizons · 地心逐日位置插值并修正站心视差 · 按星等排序", ""]
            for r in objects:
                mag = "星等缺测" if r["mag"] is None else f"{r['mag']:.1f} 等"
                lines.append(f"{r['name']}　{mag}　高度 {r['altitude']:+.1f}°　方位 {r['azimuth']:.1f}°")
            return "\n".join(lines)
        passes = sky.predict_satellite_passes(25544, at)
        lines = ["国际空间站 · 未来 24 小时高于 10° 的完整过境 · 当地时间",
                 "按 30 秒或更密的采样检查地影与观测点太阳高度。"]
        for item in passes:
            text = {True:"有卫星受光且太阳低于 −6° 的时段", False:"未满足日照与暮光条件",
                    None:"日照与暮光未知"}[item.get("optical_candidate")]
            lines.append(f"{item['date']} {item['start']} — {item['end']}　最高 {item['max_alt']}°　{text}")
        if not passes:
            lines.append("暂无完整过境或缺少有效轨道数据。使用轨道历元附近 14 天的 TLE。")
        return "\n".join(lines)

    def _online(self, kind):
        if kind in self._online_busy:
            return
        day = self.instant().astimezone(timezone.utc).date()
        self._online_busy.add(kind)
        button = self.update_jupiter if kind == "jupiter" else self.update_minor
        button.setEnabled(False)
        self.network_status.setText("正在从 NASA/JPL 逐个获取目标…")
        def finish(message):
            if isValid(self):
                self._online_busy.discard(kind)
                button.setEnabled(True)
                self.network_status.setText(message)
                index = 1 if kind == "jupiter" else 4
                self._revision[index] = self._revision.get(index, 0) + 1
                self.refresh()
        def fetch():
            if kind == "minor":
                return update_year(day.year)
            specialty.jupiter_day(day, online=True)
            return f"已保存 {day} UTC 的木卫事件。"
        background_worker.run_in_background(fetch,on_finished=finish,on_error=lambda e:finish(f"更新失败。{e}"))

    def _variable(self):
        r = self.catalog["variable"][self.variable.currentIndex()]
        self.texts[3].setText(f"{r['type']}　GCVS 参考周期 {r['period']:g} 天\n"
            f"AAVSO VSP 比较星图 {r['chart']}　视场 {r['fov']:g}′　北上东左　中心十字为变星\n"
            "选择比目标亮和暗的两颗比较星，按目视判断调节目标在两者之间的位置。")
        if getattr(self, "_chart_id", None) == r["chart"]:
            return
        self._chart_id = r["chart"]
        self._points = specialty.sequence_points(r)
        for combo in (self.bright,self.faint):
            combo.blockSignals(True)
            combo.clear()
            for _, _, star in self._points:
                combo.addItem(f"{star['label']} · V {star['v']:.2f}",star)
            combo.blockSignals(False)
        self.faint.setCurrentIndex(min(1, len(self._points)-1))
        self._estimate()

    def _estimate(self, *_):
        a,b = self.bright.currentData(),self.faint.currentData()
        self.chart.render_field(self._points, a["id"] if a else None, b["id"] if b else None)
        valid = bool(a and b and a["v"] < b["v"])
        self.save_button.setEnabled(valid)
        if not valid:
            self.estimate_label.setText("请选择 V 星等数值较小的亮比较星和数值较大的暗比较星。")
            return
        self.estimated = a["v"] + (b["v"] - a["v"]) * self.fraction.value()
        self.estimate_label.setText(f"本次目视估光 {self.estimated:.1f} 等（按比较星 V 星等插值）")

    def _save_estimate(self):
        name = self.variable.currentText()
        path, _ = QFileDialog.getSaveFileName(self, "保存目视估光", f"{name}-{self.instant():%Y%m%d-%H%M}.csv","CSV (*.csv)")
        if not path:
            return
        a,b = self.bright.currentData(), self.faint.currentData()
        r = self.catalog["variable"][self.variable.currentIndex()]
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow(["time","target","method","visual_mag","bright_auid","bright_v","faint_auid","faint_v","fraction","vsp_chart"])
                writer.writerow([self.instant().isoformat(),name,"visual",f"{self.estimated:.1f}",a["id"],a["v"],b["id"],b["v"],self.fraction.value(),r["chart"]])
            self.network_status.setText("本次目视估光已导出。")
        except OSError as e:
            self.network_status.setText(f"保存失败。{e}")
