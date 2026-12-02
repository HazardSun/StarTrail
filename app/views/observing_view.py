"""An observing session ties the offline atlas, night planner and field notes together."""
import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, QDateTime, QTime, QTimeZone, QSignalBlocker
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QLineEdit, QPushButton,
    QComboBox, QDoubleSpinBox, QCheckBox, QTabWidget, QListWidget, QListWidgetItem,
    QFileDialog, QInputDialog, QMessageBox, QPlainTextEdit, QDateTimeEdit, QScrollArea, QSizePolicy,
)
from shiboken6 import isValid

from app.api.observing_catalog import get_catalog, target_position
from app.api.observing_journal import Journal
from app.config import config
from app.core.background_worker import run_in_background
from app.core.time_utils import site_now
from app.theme import Theme
from app.widgets.finder_chart import FinderChart


def button(text, slot, layout):
    widget = QPushButton(text)
    widget.clicked.connect(slot)
    layout.addWidget(widget)
    return widget


def item(text, value, listing):
    row = QListWidgetItem(text)
    row.setData(Qt.ItemDataRole.UserRole, value)
    listing.addItem(row)


def selected(listing):
    row = listing.currentItem()
    return row.data(Qt.ItemDataRole.UserRole) if row else None


def _utc_minute(dt=None):
    val = (dt if dt is not None else QDateTime.currentDateTimeUtc()).toUTC()
    t = val.time()
    return QDateTime(val.date(), QTime(t.hour(), t.minute(), 0, 0), QTimeZone.utc())


def utc_edit():
    field = QDateTimeEdit()
    field.setTimeZone(QTimeZone.utc())
    field.setDisplayFormat("yyyy-MM-dd HH:mm")
    field.setDateTime(_utc_minute())
    return field


class ObservingView(QWidget):
    sky_requested = Signal(dict)
    equipment_requested = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.journal = Journal()
        self.catalog = None
        self._loading = False
        self.rows = []
        self._files = []
        self._editing = None
        self._editing_revision = None
        self._planner = None
        self.note_target = None
        self.history = None
        self._targets = []
        self._saved_fields = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        title = QLabel("观测工作台")
        title.setFont(Theme.h1())
        layout.addWidget(title)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("观测清单"))
        self.sessions = QComboBox()
        self.sessions.setAccessibleName("当前观测清单")
        self.sessions.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.sessions.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        bar.addWidget(self.sessions)
        button("新建清单", self._new_session, bar)
        layout.addLayout(bar)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._pages = [self._page(title) for title in ("目标与寻星", "整夜计划", "现场记录", "历史记录")]
        self._build_atlas()
        self._load_sessions(config.pro_settings.get("observing_session"))
        self.sessions.currentIndexChanged.connect(self._change_session)
        self.tabs.currentChanged.connect(self._tab_changed)
        self._refresh()
        self._active_session = self.sessions.currentData()

    def _page(self, title):
        page = QWidget()
        page.setObjectName("observingPage")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(page)
        self.tabs.addTab(scroll, title)
        return QVBoxLayout(page)

    def _build_atlas(self):
        layout = self._pages[0]
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索观测目标")
        self.search.setPlaceholderText("名称、编号或 J2000 坐标，如 M31、HIP 32349、10.68, 41.27")
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.matches = QListWidget()
        self.matches.setAccessibleName("匹配的观测目标")
        self.matches.setFixedHeight(45)
        layout.addWidget(self.matches)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.finder = FinderChart()
        layout.addWidget(self.finder, 1)
        controls = QHBoxLayout()
        self.fov = QDoubleSpinBox()
        self.fov.setRange(.1,30)
        self.fov.setValue(8)
        self.fov.setSuffix("°")
        controls.addWidget(QLabel("图宽"))
        controls.addWidget(self.fov)
        self.mx, self.my, self.measure = [QCheckBox(x) for x in ("左右镜像","上下镜像","量角")]
        for box in (self.mx,self.my,self.measure):
            controls.addWidget(box)
            box.toggled.connect(self._chart_options)
        controls.addStretch()
        layout.addLayout(controls)
        row = QHBoxLayout()
        self.atlas_actions = [button(name, slot, row) for name, slot in (
            ("加入清单", self._add_target), ("星图定位", self._show_sky),
            ("交给器材", self._equipment), ("保存寻星图", self._save_chart))]
        for action in self.atlas_actions:
            action.setEnabled(False)
            self.finder.target_available.connect(action.setEnabled)
        self.atlas_actions[0].setProperty("primaryAction", True)
        layout.addLayout(row)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.setInterval(140)
        self.delay.timeout.connect(self._search)
        self.search.textChanged.connect(lambda: self.delay.start())
        self.search.returnPressed.connect(self._search)
        self.matches.currentRowChanged.connect(self._select_match)
        self.fov.valueChanged.connect(self._chart_options)
        self.finder.zoomed.connect(self.fov.setValue)
        self.finder.measured.connect(self.status.setText)

    @property
    def planner(self):
        if self._planner is None:
            self._build_plan()
        return self._planner

    def _build_plan(self):
        from app.widgets.observing_planner import ObservingPlanner

        layout = self._pages[1]
        self.queue = QListWidget()
        self.queue.setAccessibleName("清单中的观测目标")
        self.queue.setMaximumHeight(100)
        layout.addWidget(self.queue)
        row = QHBoxLayout()
        self.queue_actions = [button(name, slot, row) for name, slot in (
            ("寻星图", self._queue_chart), ("记录此目标", self._note_target),
            ("交给器材", lambda: self._handoff_target(selected(self.queue))),
            ("移出清单", self._remove_target))]
        self.add_first = button("搜索并添加目标", lambda: self.tabs.setCurrentIndex(0), row)
        row.addStretch()
        layout.addLayout(row)
        self._planner = ObservingPlanner()
        layout.addWidget(self._planner)
        self._update_plan(False)

    def _build_notes(self):
        layout = self._pages[2]
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.note_target = QComboBox()
        self.start, self.finish = utc_edit(), utc_edit()
        self.site = QLineEdit()
        self.result = QComboBox()
        self.result.addItems(["已见","未见","已拍摄","进行中","中断"])
        self.gear, self.conditions = QLineEdit(), QLineEdit()
        self.gear.setPlaceholderText("望远镜、目镜倍率或相机曝光")
        self.conditions.setPlaceholderText("透明度、视宁度、云量等现场情况")
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("写下看到的细节、失败原因或下次要尝试的设置")
        for label, widget in (("目标",self.note_target),("开始（UTC）",self.start),
                              ("结束（UTC）",self.finish),("地点",self.site),
                              ("结果",self.result),("器材",self.gear),
                              ("观测条件",self.conditions),("笔记",self.notes)):
            if widget in (self.start, self.finish):
                time_row = QHBoxLayout()
                time_row.addWidget(widget)
                button("现在", lambda checked=False, field=widget: field.setDateTime(_utc_minute()), time_row)
                form.addRow(label,time_row)
            else:
                form.addRow(label,widget)
        layout.addLayout(form)
        row = QHBoxLayout()
        button("添加照片或草图", self._attach, row)
        button("清空待附文件", self._clear_files, row)
        self.file_label = QLabel()
        self.file_label.setWordWrap(True)
        layout.addLayout(row)
        layout.addWidget(self.file_label)
        save_row = QHBoxLayout()
        self.save_button = button("保存本次观测", self._save_record, save_row)
        self.save_button.setProperty("primaryAction", True)
        button("新记录", self._start_record, save_row)
        layout.addLayout(save_row)
        layout.addStretch()
        self._update_note_targets(False)
        self._saved_fields = self._record_fields()

    def _build_history(self):
        layout = self._pages[3]
        row = QHBoxLayout()
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("搜索目标、器材、地点或笔记")
        self.all_sessions = QCheckBox("所有清单")
        row.addWidget(self.filter,1)
        row.addWidget(self.all_sessions)
        layout.addLayout(row)
        self.history = QListWidget()
        layout.addWidget(self.history)
        self.history_detail = QPlainTextEdit()
        self.history_detail.setReadOnly(True)
        layout.addWidget(self.history_detail)
        self.attachments = QComboBox()
        row = QHBoxLayout()
        row.addWidget(self.attachments,1)
        self.attachment_button = button("另存附件",self._export_attachment,row)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.edit_button = button("继续编辑", self._edit_record, row)
        self.csv_button = button("导出当前结果 CSV",self._export_csv,row)
        button("备份全部记录及附件",self._backup,row)
        layout.addLayout(row)
        self.filter.textChanged.connect(self._load_history)
        self.all_sessions.toggled.connect(self._load_history)
        self.history.currentRowChanged.connect(self._history_detail)

    def on_show(self):
        if self.note_target is not None and self._editing is None and self._record_fields() == self._saved_fields:
            self.site.setText(f"{config.city_name} ({config.latitude:.4f}, {config.longitude:.4f})")
            self._saved_fields = self._record_fields()
        if self.catalog is not None:
            if self.tabs.currentIndex() == 0:
                self._select_match(preserve_view=True)
            return
        if self._loading:
            return
        self._loading = True
        self.status.setText("正在建立离线目录索引…")
        def ready(catalog):
            if isValid(self):
                self._loading = False
                self.catalog = self.finder.catalog = catalog
                if self.status.text() == "正在建立离线目录索引…":
                    self.status.clear()
                if self.matches.count() == 0:
                    self._search()
        def failed(err):
            if isValid(self):
                self._loading = False
                self.status.setText(f"星表加载失败：{err}")
        run_in_background(get_catalog, on_finished=ready, on_error=failed)

    def _search(self):
        if not self.catalog:
            return
        self.matches.clear()
        for row in self.catalog.search(self.search.text()):
            label = f"{row['name']}　{row['type']}"
            if row["id"] != row["name"] and not row["id"].startswith(("HYG@", "coord:")):
                label += f"　{row['id']}"
            item(label,row,self.matches)
        self._size_matches()
        if self.matches.count():
            self.matches.setCurrentRow(0)
        else:
            self.detail.setText("没有匹配项。坐标可输入十进制度，或 00:42:44, +41:16:09。")
            self.finder.target = None
            self.finder.update()

    def _select_match(self, *_, preserve_view=False):
        target = selected(self.matches)
        if target:
            at = site_now()
            position = target_position(target, at)
            if position is None:
                self.detail.setText("当前日期无可用星历。")
                self.finder.target = None
                self.finder.update()
                return
            ra, dec, alt, _ = position
            target = {**target, "ra_deg":ra, "dec_deg":dec}
            key = target.get("ephemeris_key") or ""
            if key.startswith("horizons:"):
                from app.api.minor_ephemeris import at_time
                from datetime import timezone
                command = key.removeprefix("horizons:")
                sample = at_time(at.astimezone(timezone.utc), command).get(command)
                target["mag"] = sample[1] if sample else None
            mag = target.get("mag")
            frame = "当前站心 · ICRS 轴" if target.get("ephemeris_key") else "J2000"
            parts = [f"{frame}　RA {ra:.4f}°　Dec {dec:+.4f}°",f"本站当前高度 {alt:+.1f}°",
                     f"{mag:g} 等" if mag is not None else "星等未知"]
            if target.get("size"):
                parts.append(f"长轴 {target['size']:g}′")
            if target.get("surface"):
                parts.append(f"表面亮度 {target['surface']:g} mag/arcsec²")
            self.detail.setText("　·　".join(parts))
            prior = self.finder.target
            if preserve_view and prior and prior["id"] == target["id"]:
                if self.finder.center == (prior["ra_deg"], prior["dec_deg"]):
                    self.finder.center = (ra, dec)
                self.finder.target = target
                self.finder.update()
            else:
                self.finder.set_target(target)
        else:
            self.finder.target = None
            self.finder.update()

    def _size_matches(self):
        count = self.matches.count()
        self.matches.setVisible(count > 0)
        if count:
            self.matches.setFixedHeight(min(count, 4) * self.matches.sizeHintForRow(0) + 14)

    def _chart_options(self):
        self.finder.width_deg = self.fov.value()
        self.finder.flip_x, self.finder.flip_y = self.mx.isChecked(), self.my.isChecked()
        self.finder.measure = self.measure.isChecked()
        if not self.finder.measure:
            self.finder.points.clear()
        self.finder.update()

    def _load_sessions(self, sid=None):
        self.sessions.blockSignals(True)
        self.sessions.clear()
        rows = self.journal.sessions()
        if rows:
            for r in rows:
                self.sessions.addItem(r["name"],r["id"])
        else:
            name = site_now().strftime("%Y-%m-%d 观测")
            self.sessions.addItem(name, self.journal.session(name))
        self.sessions.setCurrentIndex(max(0,self.sessions.findData(sid)))
        self.sessions.blockSignals(False)

    def _new_session(self):
        name, ok = QInputDialog.getText(self,"新建观测清单","名称")
        if ok and name.strip() and self._allow_discard():
            try:
                self._load_sessions(self.journal.session(name))
            except (OSError, ValueError, sqlite3.Error) as error:
                self.status.setText(f"无法建立清单：{error}")
                return
            self._activate_session()

    def _change_session(self):
        if not self._allow_discard():
            self.sessions.blockSignals(True)
            self.sessions.setCurrentIndex(self.sessions.findData(self._active_session))
            self.sessions.blockSignals(False)
            return
        self._activate_session()

    def _activate_session(self):
        self._active_session = self.sessions.currentData()
        if self.note_target is not None:
            self._new_record()
        config.pro_settings["observing_session"] = self.sessions.currentData()
        self._refresh(keep_selection=False)
        if self.note_target is not None:
            self._saved_fields = self._record_fields()
        try:
            config.save()
        except OSError as error:
            self.status.setText(f"已切换清单，上次使用的清单未能写入设置：{error}")

    def _refresh(self, keep_selection=True):
        invalid = []
        try:
            self._targets = self.journal.targets(self.sessions.currentData(), on_invalid=invalid.append)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.status.setText(f"观测库读取失败：{exc}")
            return
        if invalid:
            self.status.setText(f"有 {len(invalid)} 条清单数据无法读取，原始内容仍可随日志备份。")
        if self._planner is not None:
            self._update_plan(keep_selection)
        if self.note_target is not None:
            self._update_note_targets(keep_selection)
        if self.tabs.currentIndex() == 3:
            self._load_history()

    def _update_plan(self, keep_selection):
        targets = self._targets
        queued = selected(self.queue) if keep_selection else None
        self.queue.clear()
        for target in targets:
            item(target["name"],target,self.queue)
        indices = {t["id"]: i for i,t in enumerate(targets)}
        if targets:
            self.queue.setCurrentRow(indices.get(queued["id"], 0) if queued else 0)
        self.queue.setVisible(bool(targets))
        for action in self.queue_actions:
            action.setVisible(bool(targets))
        self.add_first.setVisible(not targets)
        self._planner.set_targets(targets)

    def _update_note_targets(self, keep_selection):
        previous = self.note_target.currentData() if keep_selection else None
        preserve_removed = previous and (self._editing is not None or self._record_fields() != self._saved_fields)
        self.note_target.clear()
        for target in self._targets:
            self.note_target.addItem(target["name"], target)
        if previous:
            index = next((i for i, t in enumerate(self._targets) if t["id"] == previous["id"]), -1)
            if index >= 0:
                self.note_target.setCurrentIndex(index)
            elif preserve_removed:
                self._add_removed_target(previous)
        self.save_button.setEnabled(self.note_target.currentData() is not None)
        if not self.site.text():
            self.site.setText(f"{config.city_name} ({config.latitude:.4f}, {config.longitude:.4f})")

    def _add_target(self):
        target = self.finder.target
        if target:
            try:
                added = self.journal.add(self.sessions.currentData(), target)
            except (OSError, sqlite3.Error, ValueError) as exc:
                self.status.setText(f"观测库读取失败：{exc}")
                return
            self._refresh()
            self.status.setText(f"{target['name']} " + ("已加入当前清单" if added else "已在当前清单中"))

    def import_target(self, target):
        try:
            self.journal.add(self.sessions.currentData(), target)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.status.setText(f"观测库读取失败：{exc}")
            return
        self._refresh()
        self.tabs.setCurrentIndex(1)
        self.status.setText(f"{target['name']} 已在当前观测清单中")

    def _remove_target(self):
        target = selected(self.queue)
        if target:
            try:
                self.journal.remove(self.sessions.currentData(), target["id"])
            except (OSError, sqlite3.Error, ValueError) as exc:
                self.status.setText(f"观测库读取失败：{exc}")
                return
            self._refresh()

    def _note_target(self):
        row = self.queue.currentRow()
        if row >= 0:
            if self.note_target is None:
                self._build_notes()
            chosen = selected(self.queue)
            current = self.note_target.currentData()
            if self._editing is not None or not current or current["id"] != chosen["id"]:
                if not self._allow_discard():
                    return
                self._new_record()
            self.note_target.setCurrentIndex(row)
            self.tabs.setCurrentIndex(2)

    def _record_fields(self):
        selected_id = (self.note_target.currentData() or {}).get("id") if self._editing is not None else None
        return (self.notes.toPlainText(), self.gear.text(), self.conditions.text(), self.site.text(),
                self.result.currentIndex(), self.start.dateTime().toSecsSinceEpoch(),
                self.finish.dateTime().toSecsSinceEpoch(), tuple(self._files), selected_id)

    def _allow_discard(self):
        if self.note_target is None or self._record_fields() == self._saved_fields:
            return True
        answer = QMessageBox.question(self, "未保存的现场记录", "丢弃本次尚未保存的修改？",
                                      QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        return answer == QMessageBox.StandardButton.Discard

    def _start_record(self):
        if self._allow_discard():
            self._new_record()

    def _queue_chart(self):
        target = selected(self.queue)
        if target:
            self.tabs.setCurrentIndex(0)
            self.delay.stop()
            self.search.setText(target["name"])
            self.delay.stop()
            self.matches.clear()
            item(target["name"], target, self.matches)
            self._size_matches()
            self.matches.setCurrentRow(0)

    def _tab_changed(self, index):
        self.status.clear()
        if index == 0 and self.catalog:
            self._select_match(preserve_view=True)
        elif index == 1 and self._planner is None:
            self._build_plan()
        elif index == 2 and self.note_target is None:
            self._build_notes()
        elif index == 3:
            if self.history is None:
                self._build_history()
            self._load_history()

    def _show_sky(self):
        target = self.finder.target
        if target:
            self.sky_requested.emit(target)

    def _equipment(self):
        self._handoff_target(self.finder.target)

    def _handoff_target(self, target):
        if target:
            if target.get("ephemeris_key"):
                position = target_position(target, site_now())
                if position is None:
                    self.status.setText("当前时刻无可用星历")
                    return
                target = {**target, "ra_deg": position[0], "dec_deg": position[1]}
            self.equipment_requested.emit(target)

    def _save_chart(self):
        if self.finder.target:
            path = QFileDialog.getSaveFileName(self,"保存寻星图","寻星图.png","PNG (*.png)")[0]
            if path:
                ok = self.finder.grab().save(path,"PNG")
                self.status.setText("寻星图已保存" if ok else "无法保存寻星图，请检查目标路径")

    def _attach(self):
        files = QFileDialog.getOpenFileNames(self,"选择观测附件","","所有文件 (*)")[0]
        self._files = list(dict.fromkeys(self._files + files))
        self.file_label.setText("、".join(Path(f).name for f in self._files))

    def _clear_files(self):
        self._files = []
        self.file_label.clear()

    def _new_record(self):
        self._editing = None
        self._editing_revision = None
        for i in range(self.note_target.count() - 1, -1, -1):
            if self.note_target.itemData(i, Qt.ItemDataRole.UserRole + 1):
                self.note_target.removeItem(i)
        self.save_button.setEnabled(self.note_target.currentData() is not None)
        self.save_button.setText("保存本次观测")
        self._clear_files()
        self.notes.clear()
        self.result.setCurrentIndex(0)
        self.site.setText(f"{config.city_name} ({config.latitude:.4f}, {config.longitude:.4f})")
        self.gear.clear()
        self.conditions.clear()
        self.start.setDateTime(_utc_minute())
        self.finish.setDateTime(self.start.dateTime())
        self._saved_fields = self._record_fields()

    def _add_removed_target(self, target):
        self.note_target.addItem(f"{target['name']}（已移出清单）", target)
        last = self.note_target.count() - 1
        self.note_target.setItemData(last, True, Qt.ItemDataRole.UserRole + 1)
        self.note_target.setCurrentIndex(last)

    def _edit_record(self):
        from datetime import datetime
        r = selected(self.history)
        if not r or not self._allow_discard():
            return
        if self.note_target is None:
            self._build_notes()
        if self._active_session != r["session_id"]:
            self._load_sessions(r["session_id"])
            self._activate_session()
        self._new_record()
        self._editing = r["id"]
        self._editing_revision = r["revision"]
        idx = next((i for i in range(self.note_target.count())
                    if self.note_target.itemData(i)["id"] == r["object_id"]), -1)
        if idx < 0:
            self._add_removed_target({"id":r["object_id"], "name":r["target_name"]})
            idx = self.note_target.count()-1
        self.note_target.setCurrentIndex(idx)
        self.save_button.setEnabled(True)
        for field, value in ((self.start,r["start"]), (self.finish,r["finish"])):
            seconds = int(datetime.fromisoformat(value).timestamp())
            field.setDateTime(_utc_minute(QDateTime.fromSecsSinceEpoch(seconds, QTimeZone.utc())))
        self.result.setCurrentText(r["status"])
        self.site.setText(r["site"])
        self.gear.setText(r["equipment"])
        self.conditions.setText(r["conditions"])
        self.notes.setPlainText(r["notes"])
        self.save_button.setText("保存修改")
        self._saved_fields = self._record_fields()
        self.tabs.setCurrentIndex(2)

    def _save_record(self):
        from datetime import datetime, timezone
        start, finish = [datetime.fromtimestamp(x.dateTime().toSecsSinceEpoch(), timezone.utc)
                         for x in (self.start,self.finish)]
        try:
            self.journal.record(self.sessions.currentData(),self.note_target.currentData(),
                                start,finish,self.site.text(),self.result.currentText(),self.gear.text(),
                                self.conditions.text(),self.notes.toPlainText(),self._files,self._editing,
                                expected_revision=self._editing_revision)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status.setText(f"保存失败：{exc}")
            return
        self._new_record()
        self.tabs.setCurrentIndex(3)
        self.status.setText("观测已保存")

    def _load_history(self):
        previous = selected(self.history)
        sid = None if self.all_sessions.isChecked() else self.sessions.currentData()
        try:
            self.rows = self.journal.observations(sid,self.filter.text())
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.status.setText(f"观测库读取失败：{exc}")
            return
        with QSignalBlocker(self.history):
            self.history.clear()
            for r in self.rows:
                item(f"{r['start'][:16].replace('T',' ')} UTC　{r['target_name']}　{r['status']}",r,self.history)
            row = next((i for i, r in enumerate(self.rows) if previous and previous["id"] == r["id"]), 0)
            self.history.setCurrentRow(row)
        self.csv_button.setEnabled(bool(self.rows))
        self._history_detail()

    def _history_detail(self):
        self.attachments.clear()
        r = selected(self.history)
        self.edit_button.setEnabled(r is not None)
        self.attachment_button.setEnabled(False)
        if not r:
            self.history_detail.clear()
            return
        self.history_detail.setPlainText("\n".join([r["session_name"],r["object_id"],
            r["start"]+" → "+r["finish"],r["site"],r["equipment"],r["conditions"],r["notes"]]))
        try:
            attachments = self.journal.attachments(r["id"])
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.status.setText(f"观测库读取失败：{exc}")
            return
        for a in attachments:
            self.attachments.addItem(a["filename"],a["id"])
        self.attachment_button.setEnabled(self.attachments.count() > 0)

    def _write_file(self, title, filename, extension, save):
        path = QFileDialog.getSaveFileName(self,title,filename,extension)[0]
        if path:
            try:
                save(path)
                self.status.setText("已保存 " + path)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.status.setText(f"无法保存：{exc}")

    def _export_attachment(self):
        key = self.attachments.currentData()
        if key is not None:
            self._write_file("另存附件",self.attachments.currentText(),"所有文件 (*)",
                             lambda path:self.journal.save_attachment(key,path))

    def _export_csv(self):
        self._write_file("导出观测记录","观测记录.csv","CSV (*.csv)",lambda p:self.journal.export(p,self.rows))

    def _backup(self):
        self._write_file("备份观测库","星迹观测库.sqlite3","SQLite (*.sqlite3)",self.journal.backup)
