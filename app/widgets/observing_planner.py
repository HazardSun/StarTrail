"""Embeddable multi-site observing planner for a list of equatorial targets."""
import sqlite3
from math import isfinite
import time
from threading import Event

from PySide6.QtCore import QDate, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget, QTabWidget,
)
from shiboken6 import isValid

from app.api.observing_plan import Constraints, compare_nights, schedule_targets
from app.api.observing_reminders import ReminderStore
from app.api.observing_sites import ObservingSite, SiteStore, horizon_profile
from app.core.background_worker import run_in_background
from app.core.time_utils import site_now
from app.config import config
from app.widgets.observing_reminders import RemindersDialog


def _spin(low, high, value):
    box = QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    return box


class SiteDialog(QDialog):
    def __init__(self, site, parent):
        super().__init__(parent)
        self.setWindowTitle("规划站点")
        self.site_id = site.site_id
        self.site = None
        form = QFormLayout(self)
        self.name = QLineEdit(site.name)
        form.addRow("名称", self.name)
        self.numbers = []
        for label, low, high, value, digits in (
                ("纬度（北纬为正）", -90, 90, site.lat, 6),
                ("经度（东经为正）", -180, 180, site.lon, 6),
                ("海拔（米）", -500, 9000, site.elevation, 1)):
            field = QDoubleSpinBox()
            field.setDecimals(digits)
            field.setRange(low, high)
            field.setValue(value)
            self.numbers.append(field)
            form.addRow(label, field)
        self.zone = QLineEdit(site.zone)
        self.zone.setPlaceholderText("Europe/Oslo")
        form.addRow("IANA 时区或 UTC 偏移", self.zone)
        self.profile = QLineEdit(", ".join(f"{a:g}:{h:g}" for a, h in site.horizon))
        self.profile.setPlaceholderText("0:5, 90:25, 180:5, 270:10")
        form.addRow("方位角:遮挡高度（度）", self.profile)
        note = QLabel("方位从正北顺时针量取，各点间按角度插值。留空按平坦地平线计算。")
        note.setWordWrap(True)
        form.addRow(note)
        self.error = QLabel()
        form.addRow(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self):
        try:
            self.site = ObservingSite(self.name.text().strip(), *(f.value() for f in self.numbers),
                                      self.zone.text().strip(), horizon_profile(self.profile.text()), self.site_id)
        except ValueError as e:
            self.error.setText(str(e))
            return
        self.accept()


class AltitudeCurve(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.result = None
        self.setMinimumHeight(150)
        self.setAccessibleName("目标高度曲线")

    def paintEvent(self, event):
        result = self.result
        if result is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(42, 10, max(1, self.width() - 82), max(1, self.height() - 42))
        count = len(result.altitude)
        x = lambda i: bounds.left() + bounds.width() * i / count
        y = lambda alt: bounds.bottom() - (alt + 30) * bounds.height() / 120
        p.save()
        p.setClipRect(bounds)
        for i in range(count):
            if result.usable[i]:
                color = QColor(45, 170, 130, 84)
            elif result.unconfirmed[i]:
                color = QColor(160, 155, 101, 65)
            else:
                continue
            p.fillRect(QRectF(x(i), bounds.top(), bounds.width() / count + 0.5, bounds.height()), color)
        for alt in (0, 30, 60, 90):
            p.setPen(QPen(QColor("#637283"), 0.6))
            p.drawLine(QPointF(x(0), y(alt)), QPointF(x(count), y(alt)))
        for values, color in ((result.horizon, "#df9565"), (result.altitude, "#579ce8")):
            path = QPainterPath()
            new_segment = True
            for i, alt in enumerate(values):
                if not isfinite(alt):
                    new_segment = True
                    continue
                if new_segment:
                    path.moveTo(x(i + 0.5), y(alt))
                    new_segment = False
                else:
                    path.lineTo(x(i + 0.5), y(alt))
            p.setPen(QPen(QColor(color), 2))
            p.drawPath(path)
        p.restore()
        p.setPen(self.palette().text().color())
        for alt in (0, 30, 60, 90):
            p.drawText(QPointF(5, y(alt) + 5), f"{alt}°")
        for i in (0, count // 4, count // 2, count * 3 // 4, count):
            label = result.edges[i].strftime("%H:%M")
            p.drawText(QPointF(x(i) - 16, bounds.bottom() + 18), label)
        p.end()


def _ranges(result, field):
    return "、".join(f"{a:%m-%d %H:%M %z} 至 {b:%m-%d %H:%M %z}"
                    for a, b in result.intervals(field)) or "无"


class ObservingPlanner(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.store = SiteStore()
        self.reminders = ReminderStore()
        self.targets, self.results, self.sites = [], [], []
        self._job = {"cancel": None}
        self._schedule_job = {"cancel": None}
        saved = config.pro_settings.get("target_schedule_minutes", {})
        self._durations = {k: v for k, v in saved.items() if type(v) is int and 1 <= v <= 1440} if isinstance(saved, dict) else {}
        layout = QVBoxLayout(self)
        station_row = QHBoxLayout()
        self.site_picker = QComboBox()
        self.site_picker.setAccessibleName("选择规划站点")
        station_row.addWidget(QLabel("站点"))
        station_row.addWidget(self.site_picker, 1)
        for label, callback in (("新增", lambda: self._edit_site(True)), ("编辑", lambda: self._edit_site(False)),
                                ("删除", self._delete_site)):
            button = QPushButton(label)
            button.clicked.connect(callback)
            station_row.addWidget(button)
        layout.addLayout(station_row)
        controls = QGridLayout()
        today = site_now().date()
        self.day = QDateEdit(QDate(today.year, today.month, today.day))
        self.day.setCalendarPopup(True)
        self.day.setDisplayFormat("yyyy-MM-dd")
        self.day.setDateRange(QDate(1900, 1, 1), QDate(2052, 12, 23))
        self.nights = _spin(1, 7, 3)
        self.twilight = QComboBox()
        for name, limit in (("按目标（深空 −18°，明亮行星和月亮 −6°）", None),
                            ("天文黑夜 −18°", -18), ("航海暮光以下 −12°", -12),
                            ("民用暮光以下 −6°", -6), ("全天", 90)):
            self.twilight.addItem(name, limit)
        self.altitude, self.moon = _spin(0, 90, 25), _spin(0, 180, 25)
        self.cloud, self.rain = _spin(0, 100, 50), _spin(0, 100, 30)
        for i, (label, field) in enumerate((("首夜日期", self.day), ("比较夜数", self.nights),
                                            ("最低高度 °", self.altitude), ("最小月距 °", self.moon),
                                            ("云量上限 %", self.cloud), ("降水概率上限 %", self.rain))):
            controls.addWidget(QLabel(label), i // 2, (i % 2) * 2)
            controls.addWidget(field, i // 2, (i % 2) * 2 + 1)
        controls.addWidget(QLabel("天空亮度"), 3, 0)
        controls.addWidget(self.twilight, 3, 1, 1, 3)
        layout.addLayout(controls)
        row = QHBoxLayout()
        self.weather = QCheckBox("获取 Open-Meteo 逐小时预报")
        self.weather.setChecked(True)
        row.addWidget(self.weather)
        self.compute = QPushButton("计算观测窗口")
        self.compute.setProperty("primaryAction", True)
        self.compute.clicked.connect(self.calculate)
        row.addWidget(self.compute)
        layout.addLayout(row)
        self.status = QLabel("将目标加入清单后可比较各站点的观测窗口。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        manage_alerts = QPushButton("管理提醒")
        manage_alerts.clicked.connect(lambda: RemindersDialog(self.reminders, self).exec())
        row.addWidget(manage_alerts)
        self.result_tabs = QTabWidget()
        self.result_tabs.setAccessibleName("整夜计划计算结果")
        windows_page = QWidget()
        schedule_page = QWidget()
        self.result_tabs.addTab(windows_page, "可观测时段")
        self.result_tabs.addTab(schedule_page, "清单排程")
        layout.addWidget(self.result_tabs)
        self.result_tabs.hide()
        layout.addStretch()
        layout = QVBoxLayout(windows_page)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["当地首夜", "站点", "目标", "几何可观测", "天气通过", "中天"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.currentCellChanged.connect(self._show_row)
        self.table.setMinimumHeight(145)
        layout.addWidget(self.table)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.details)
        self.curve = AltitudeCurve()
        layout.addWidget(self.curve)
        self.legend = QLabel("蓝线为目标高度，橙线为地平遮挡；绿色为天气通过，黄色为天气待确认。横轴为站点当地时间。")
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)
        reminders = QHBoxLayout()
        self.alert_range = QComboBox()
        self.alert_range.setAccessibleName("选择要提醒的观测窗口")
        reminders.addWidget(self.alert_range, 1)
        self.set_alert = QPushButton("窗口开始时提醒")
        self.set_alert.setEnabled(False)
        self.set_alert.clicked.connect(self._set_alert)
        reminders.addWidget(self.set_alert)
        layout.addLayout(reminders)
        self._build_schedule(QVBoxLayout(schedule_page))
        self._load_sites()
        for signal in (self.site_picker.currentIndexChanged, self.day.dateChanged, self.nights.valueChanged,
                       self.altitude.valueChanged, self.moon.valueChanged, self.cloud.valueChanged,
                       self.rain.valueChanged, self.weather.toggled, self.twilight.currentIndexChanged):
            signal.connect(self._invalidate)
        self.compute.setEnabled(False)
        self.destroyed.connect(lambda *_, state=self._job: state["cancel"] and state["cancel"].set())
        self.destroyed.connect(lambda *_, state=self._schedule_job: state["cancel"] and state["cancel"].set())

    def _invalidate(self, *_):
        if self._job["cancel"]:
            self._job["cancel"].set()
        self._job["cancel"] = None
        self.results = []
        self._invalidate_schedule()
        self.table.setRowCount(0)
        self.details.clear()
        self.alert_range.clear()
        self.set_alert.setEnabled(False)
        self.curve.result = None
        self.curve.update()
        self.compute.setEnabled(bool(self.targets))
        self.status.setText("点击计算，按当前条件比较。" if self.targets else "请先在清单中添加目标。")

    def set_targets(self, rows):
        targets = [dict(row) for row in rows]
        if targets != self.targets:
            self.targets = targets
            self.duration_target.blockSignals(True)
            self.duration_target.clear()
            for target in targets:
                self.duration_target.addItem(target["name"], target["id"])
            self.duration_target.blockSignals(False)
            self._load_duration()
            self._invalidate()

    def _build_schedule(self, layout):
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        duration_row = QHBoxLayout()
        self.duration_target = QComboBox()
        self.duration_target.setAccessibleName("设置时长的目标")
        self.duration_target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.duration_target.setMinimumContentsLength(8)
        self.duration_value = _spin(1, 1440, 30)
        self.duration_value.setSuffix(" 分钟")
        duration_row.addWidget(self.duration_target, 1)
        duration_row.addWidget(self.duration_value)
        form.addRow("每目标连续时长", duration_row)
        self.schedule_mode = QComboBox()
        self.schedule_mode.addItem("仅安排天气通过的窗口", "weather")
        self.schedule_mode.addItem("仅按几何窗口（忽略天气）", "geometry")
        form.addRow("排程依据", self.schedule_mode)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.make_schedule = QPushButton("生成不重叠排程")
        self.make_schedule.setProperty("primaryAction", True)
        self.make_schedule.setEnabled(False)
        self.make_schedule.clicked.connect(self._schedule)
        self.schedule_alert = QPushButton("提醒选中排程")
        self.schedule_alert.setEnabled(False)
        self.schedule_alert.clicked.connect(self._alert_slot)
        row.addWidget(self.make_schedule)
        row.addWidget(self.schedule_alert)
        layout.addLayout(row)
        self.schedule_status = QLabel("先计算观测窗口，再按各目标时长分配连续时段。")
        self.schedule_status.setWordWrap(True)
        layout.addWidget(self.schedule_status)
        self.schedule_table = QTableWidget(0, 6)
        self.schedule_table.setAccessibleName("各站点的整夜排程")
        self.schedule_table.setHorizontalHeaderLabels(["首夜", "站点", "开始（当地）", "结束（当地）", "目标", "依据或未排入原因"])
        self.schedule_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.schedule_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.schedule_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.schedule_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.schedule_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.schedule_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.schedule_table.setMinimumHeight(175)
        layout.addWidget(self.schedule_table)
        self.duration_target.currentIndexChanged.connect(self._load_duration)
        self.duration_value.valueChanged.connect(self._set_duration)
        self.schedule_mode.currentIndexChanged.connect(self._invalidate_schedule)
        self.schedule_table.itemSelectionChanged.connect(self._select_slot)
        self._slot_rows = []

    def _load_duration(self, *_):
        self.duration_value.blockSignals(True)
        self.duration_value.setValue(self._durations.get(self.duration_target.currentData(), 30))
        self.duration_value.blockSignals(False)

    def _set_duration(self, minutes):
        key = self.duration_target.currentData()
        if key is not None:
            self._durations[key] = minutes
            self._invalidate_schedule()

    def _invalidate_schedule(self, *_):
        self.result_tabs.setVisible(bool(self.results))
        if self._schedule_job["cancel"]:
            self._schedule_job["cancel"].set()
        self._schedule_job["cancel"] = None
        self._slot_rows = []
        self.schedule_table.setRowCount(0)
        self.schedule_alert.setEnabled(False)
        self.make_schedule.setEnabled(bool(self.results))
        self.schedule_status.setText("可按当前时长和依据生成排程。" if self.results else "请先计算观测窗口。")

    def _schedule(self):
        if not self.results:
            return
        self._invalidate_schedule()
        results, durations = list(self.results), dict(self._durations)
        mode = self.schedule_mode.currentData()
        basis = "天气通过" if mode == "weather" else "仅几何，未核查天气"
        save_error = ""
        if durations != config.pro_settings.get("target_schedule_minutes", {}):
            config.pro_settings["target_schedule_minutes"] = durations
            try:
                config.save()
            except OSError:
                save_error = " 本次时长设置未写入磁盘。"
        cancel = self._schedule_job["cancel"] = Event()
        self.make_schedule.setEnabled(False)
        self.schedule_status.setText("正在按站点和首夜分配连续时段…")

        def done(schedules):
            if cancel.is_set() or not isValid(self):
                return
            self._schedule_job["cancel"] = None
            self.make_schedule.setEnabled(True)
            display, slot_rows = [], []
            n_scheduled = 0
            for night in schedules:
                for slot in night.slots:
                    reason = basis + (" · 历史回算" if night.retrospective else "")
                    display.append((str(night.day), night.site.name, f"{slot.start:%m-%d %H:%M %z}",
                                    f"{slot.end:%m-%d %H:%M %z}", slot.target["name"], reason))
                    slot_rows.append((night.site, slot, basis))
                    n_scheduled += 1
                for target, reason in night.unassigned:
                    display.append((str(night.day), night.site.name, "未排入", "—", target["name"], reason))
                    slot_rows.append(None)
            self._slot_rows = slot_rows
            self.schedule_table.setRowCount(len(display))
            for i, values in enumerate(display):
                for col, value in enumerate(values):
                    self.schedule_table.setItem(i, col, QTableWidgetItem(value))
            method = ("部分站点夜晚超过 14 个具备窗口的目标，使用限时优先或短任务优先排程。"
                      if any(not night.exact for night in schedules) else "每站每夜优先排入最多目标。")
            self.schedule_status.setText(f"{basis} · {len(schedules)} 个站点夜晚，共安排 {n_scheduled} 段。"
                                         f"{method}时长为连续观测时间，不含换目标、调焦等准备时间。{save_error}")
            if display:
                self.schedule_table.selectRow(0)

        def failed(error):
            if not cancel.is_set() and isValid(self):
                self._schedule_job["cancel"] = None
                self.make_schedule.setEnabled(True)
                self.schedule_status.setText(f"排程失败：{error}")
        run_in_background(lambda: schedule_targets(results, durations, mode, cancel=cancel),
                          on_finished=done, on_error=failed)

    def _select_slot(self):
        i = self.schedule_table.currentRow()
        picked = self._slot_rows[i] if 0 <= i < len(self._slot_rows) else None
        self.schedule_alert.setEnabled(bool(picked and picked[1].end.timestamp() > time.time()))

    def _alert_slot(self):
        i = self.schedule_table.currentRow()
        if not 0 <= i < len(self._slot_rows) or self._slot_rows[i] is None:
            return
        site, slot, basis = self._slot_rows[i]
        try:
            self.reminders.add(f"{site.name} ({site.lat:.4f}, {site.lon:.4f})", slot.target["id"],
                               slot.target["name"], slot.start, slot.end, site.zone, f"排程 · {basis}")
        except (OSError, sqlite3.Error, ValueError) as e:
            self.schedule_status.setText(f"保存排程提醒失败：{e}")
            return
        self.schedule_status.setText(f"已保存排程提醒：{slot.target['name']} · {slot.start:%m-%d %H:%M %z}")

    def _load_sites(self, site_id=None):
        try:
            saved = self.store.sites()
        except (OSError, sqlite3.Error, ValueError) as e:
            self.status.setText(f"无法读取站点：{e}")
            saved = []
        self.sites = [ObservingSite.current(), *saved]
        self.site_picker.blockSignals(True)
        self.site_picker.clear()
        self.site_picker.addItem("全部站点", -1)
        self.site_picker.addItem(f"当前地点 · {self.sites[0].name}", 0)
        for i, site in enumerate(saved, 1):
            self.site_picker.addItem(site.name, i)
            if site.site_id == site_id:
                self.site_picker.setCurrentIndex(i + 1)
        self.site_picker.blockSignals(False)

    def _sync_current_site(self):
        site = ObservingSite.current()
        if self.sites and self.sites[0] != site:
            self.sites[0] = site
            self.site_picker.setItemText(1, f"当前地点 · {site.name}")
            if self.site_picker.currentData() in (-1, 0):
                self._invalidate()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_current_site()

    def _edit_site(self, new):
        i = self.site_picker.currentData()
        if not new and i <= 0:
            self.status.setText("请选择一个已保存的站点进行编辑。")
            return
        site = ObservingSite.current() if new else self.sites[i]
        dialog = SiteDialog(site, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            key = self.store.save(dialog.site)
        except (OSError, sqlite3.Error, ValueError) as e:
            self.status.setText(f"站点保存失败：{e}")
            return
        self._invalidate()
        self._load_sites(key)

    def _delete_site(self):
        i = self.site_picker.currentData()
        if i <= 0:
            self.status.setText("请选择一个已保存的站点。")
            return
        site = self.sites[i]
        if QMessageBox.question(self, "删除站点", f"删除“{site.name}”？") != QMessageBox.StandardButton.Yes:
            return
        try:
            self.store.remove(site.site_id)
        except (OSError, sqlite3.Error) as e:
            self.status.setText(f"删除失败：{e}")
            return
        self._invalidate()
        self._load_sites()

    def calculate(self):
        if not self.targets:
            self.status.setText("请先在清单中添加目标。")
            return
        self._invalidate()
        self._sync_current_site()
        i = self.site_picker.currentData()
        sites = list(self.sites) if i == -1 else [self.sites[i]]
        day = self.day.date().toPython()
        nights = self.nights.value()
        limits = Constraints(self.altitude.value(), self.moon.value(), self.cloud.value(), self.rain.value(),
                             self.twilight.currentData())
        targets, with_weather = list(self.targets), self.weather.isChecked()
        cancel = self._job["cancel"] = Event()
        self.compute.setEnabled(False)
        self.status.setText(f"正在计算 {len(sites)} 个站点 · {nights} 夜 · {len(targets)} 个目标…")

        def done(results):
            if cancel.is_set() or not isValid(self):
                return
            self._job["cancel"] = None
            self.compute.setEnabled(True)
            self.results = results
            self.result_tabs.setCurrentIndex(0)
            self._invalidate_schedule()
            self.table.setRowCount(len(results))
            for j, result in enumerate(results):
                def hours(field):
                    seconds = sum(b.timestamp() - a.timestamp() for a, b in result.intervals(field))
                    return f"{seconds / 3600:.1f} h"
                values = (str(result.day), result.site.name, result.target["name"], hours("geometric"),
                          hours("usable") if any(result.usable) or not any(result.unconfirmed) else "待确认",
                          "、".join(f"{t:%m-%d %H:%M}" for t in result.transit) or "区间外")
                for k, v in enumerate(values):
                    self.table.setItem(j, k, QTableWidgetItem(v))
            self.status.setText("按当地正午至次日正午，每 10 分钟评估。月距限制仅在月亮高于站点遮挡时生效；太阳和月亮目标免月距限制。")
            if results:
                self.table.selectRow(0)
                self._show_row(0)

        def failed(error):
            if not cancel.is_set() and isValid(self):
                self._job["cancel"] = None
                self.compute.setEnabled(True)
                self.status.setText(f"计算失败：{error}")
        run_in_background(lambda: compare_nights(sites, day, nights, targets, limits, with_weather, cancel=cancel),
                          on_finished=done, on_error=failed)

    def _show_row(self, row, *_):
        if not 0 <= row < len(self.results):
            return
        result = self.results[row]
        reasons = "、".join(f"{reason} {count * 10} 分" for reason, count in result.reasons.most_common())
        sep = f"{result.moon_min:.1f}°" if result.moon_min is not None else "不适用或无共同可见采样"
        self.details.setText(f"{result.site.name} · {result.site.zone} · 海拔 {result.site.elevation:g} m\n"
                             f"几何窗口：{_ranges(result, 'geometric')}\n"
                             f"天气通过：{_ranges(result, 'usable')}\n"
                             f"待天气确认：{_ranges(result, 'unconfirmed')}\n"
                             f"天空条件：{result.light_condition} · 时段内最小月距：{sep}\n"
                             f"限制因素（可重叠）：{reasons or '无'}")
        self.curve.result = result
        self.curve.update()
        self.alert_range.clear()
        now = time.time()
        choices = sorted((a.timestamp(), a, b, label)
                         for field, label in (("usable", "天气通过"), ("unconfirmed", "天气待确认"))
                         for a, b in result.intervals(field) if b.timestamp() > now)
        for _, a, b, label in choices:
            self.alert_range.addItem(f"{a:%m-%d %H:%M %z} · {label}", (result, a, b, label))
        self.set_alert.setEnabled(bool(choices))

    def _set_alert(self):
        selected = self.alert_range.currentData()
        if not selected:
            return
        result, start, end, label = selected
        site = result.site
        try:
            self.reminders.add(f"{site.name} ({site.lat:.4f}, {site.lon:.4f})",
                               result.target["id"], result.target["name"], start, end, site.zone, label)
        except (OSError, sqlite3.Error, ValueError) as e:
            self.status.setText(f"保存提醒失败：{e}")
            return
        self.status.setText(f"已保存提醒：{result.target['name']} · {start:%m-%d %H:%M %z}，应用运行时提示。")
