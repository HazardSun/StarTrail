"""In-app reminders for observing windows selected in the workbench."""
import logging
import sqlite3
import time
from datetime import datetime, timezone

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QLabel,
                               QListWidget, QListWidgetItem, QPushButton, QVBoxLayout)

from app.api.observing_reminders import ReminderStore
from app.api.observing_sites import site_timezone


def describe(item):
    zone = site_timezone(item.zone)
    start, end = (datetime.fromtimestamp(t, zone) for t in (item.start, item.end))
    return f"{item.target} · {item.site}\n{start:%m-%d %H:%M %z} 至 {end:%m-%d %H:%M %z} · {item.status}"


class ReminderService(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.store = ReminderStore()
        self.timer = QTimer(self)
        self.timer.setInterval(15000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        QApplication.instance().applicationStateChanged.connect(self.poll)
        QTimer.singleShot(0, self, self.poll)

    def poll(self, *args):
        from app.core.shutdown import is_shutting_down

        if is_shutting_down():
            return
        if args and isinstance(args[0], Qt.ApplicationState) and args[0] != Qt.ApplicationState.ApplicationActive:
            return
        try:
            alerts = self.store.claim_due(time.time())
        except (OSError, sqlite3.Error):
            logging.getLogger(__name__).exception("无法读取本地观测提醒")
            return
        if alerts:
            self.notify(alerts)

    def notify(self, alerts):
        dialog = QDialog(self.window)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle("观测窗口已开始")
        layout = QVBoxLayout(dialog)
        for alert in alerts:
            try:
                text = describe(alert)
            except ValueError:
                start, end = (datetime.fromtimestamp(t, timezone.utc) for t in (alert.start, alert.end))
                text = f"{alert.target} · {alert.site}\n{start:%m-%d %H:%M} 至 {end:%m-%d %H:%M} UTC · {alert.status}"
            label = QLabel(text)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        button = QPushButton("知道了")
        button.clicked.connect(dialog.accept)
        layout.addWidget(button)
        dialog.show()
        QApplication.alert(self.window, 5000)


class RemindersDialog(QDialog):
    def __init__(self, store, parent):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("待提醒的观测窗口")
        self.resize(440, 300)
        layout = QVBoxLayout(self)
        self.items = QListWidget()
        layout.addWidget(self.items)
        self.status = QLabel("窗口开始后，应用运行时会提示；休眠恢复后仍在窗口内也会提示。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        cancel = QPushButton("取消选中提醒")
        cancel.clicked.connect(self._remove)
        layout.addWidget(cancel)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self._refresh()

    def _refresh(self):
        self.items.clear()
        try:
            for alert in self.store.pending(time.time()):
                item = QListWidgetItem(describe(alert))
                item.setData(Qt.ItemDataRole.UserRole, alert.key)
                self.items.addItem(item)
        except (OSError, sqlite3.Error, ValueError) as error:
            self.status.setText(f"无法读取提醒：{error}")

    def _remove(self):
        item = self.items.currentItem()
        if item is None:
            return
        try:
            self.store.cancel(item.data(Qt.ItemDataRole.UserRole))
        except (OSError, sqlite3.Error) as error:
            self.status.setText(f"无法取消提醒：{error}")
            return
        self._refresh()
