from datetime import datetime, timezone

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.api.observing_journal import Journal
from app.api.observing_catalog import get_catalog
from app.views import observing_view


@pytest.fixture
def workbench(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    store = Journal(tmp_path / "ui.sqlite3")
    monkeypatch.setattr(observing_view, "Journal", lambda: store)
    v = observing_view.ObservingView()
    v.catalog = v.finder.catalog = get_catalog()
    yield v
    v.deleteLater()
    app.processEvents()


def test_removed_draft_keeps_target_and_conflicting_edit_survives(workbench):
    v = workbench
    sid = v.sessions.currentData()
    a, b = (get_catalog().search(k)[0] for k in ("M31", "M42"))
    for target in (a, b):
        v.import_target(target)
    v.queue.setCurrentRow(1)
    v._note_target()
    v.notes.setPlainText("M42 草稿")
    v._remove_target()
    assert v.note_target.currentData()["id"] == b["id"]
    assert v._record_fields() != v._saved_fields
    v._save_record()
    entry, = v.journal.observations(sid)
    assert entry["object_id"] == b["id"]
    v._edit_record()
    v.notes.setPlainText("本窗口尚未保存的修改")
    at = datetime.now(timezone.utc)
    v.journal.record(sid,b,at,at,"站台","已见","","","另一实例已更新",entry=entry["id"])
    v._save_record()
    assert v.tabs.currentIndex() == 2
    assert v.notes.toPlainText() == "本窗口尚未保存的修改"
    assert v.journal.observations(sid)[0]["notes"] == "另一实例已更新"
    assert "保存失败" in v.status.text()


def test_cancel_session_change_and_queue_retarget_preserves_draft(workbench, monkeypatch):
    v = workbench
    sid = v.sessions.currentData()
    for name in ("M31", "M42"):
        v.import_target(get_catalog().search(name)[0])
    v._note_target()
    v.notes.setPlainText("尚未保存")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Cancel)
    other = v.journal.session("另一次观测")
    v._load_sessions(sid)
    v.sessions.setCurrentIndex(v.sessions.findData(other))
    assert v.sessions.currentData() == sid
    v.queue.setCurrentRow(1)
    v._note_target()
    assert v.note_target.currentData()["id"] == "M031" and v.notes.toPlainText() == "尚未保存"


def test_search_uses_rows_needed_and_disables_unavailable_actions(workbench):
    v = workbench
    v.search.setText("M31")
    v._search()
    one = v.matches.height()
    v.search.setText("")
    v._search()
    assert v.matches.height() > one
    v.search.setText("123456789999zzx")
    v._search()
    assert v.matches.isHidden()
    assert not any(button.isEnabled() for button in v.atlas_actions)


def test_revisiting_finder_refreshes_site_without_resetting_pan_or_ruler(workbench, monkeypatch):
    v = workbench
    v.search.setText("M31")
    v._search()
    v.finder.center = (70, 40)
    v.finder.points = [(66, 41)]
    monkeypatch.setattr(observing_view, "target_position", lambda row, at: (11, 40, -12, 20))
    v.on_show()
    assert "-12.0°" in v.detail.text()
    assert v.finder.center == (70, 40) and v.finder.points == [(66, 41)]


def test_open_history_first_and_edit_a_saved_observation(workbench):
    v = workbench
    assert v._planner is None and v.note_target is None and v.history is None
    target = v.catalog.search("M31")[0]
    now = datetime.now(timezone.utc)
    v.journal.record(v.sessions.currentData(), target, now, now, "海边", "已见", "", "", "旧记录")
    v.tabs.setCurrentIndex(3)
    assert v._planner is None and v.note_target is None
    v._edit_record()
    assert v.tabs.currentIndex() == 2 and v.notes.toPlainText() == "旧记录"
    assert v.note_target.currentData()["id"] == target["id"]
    v.notes.setPlainText("正在修订")
    v.tabs.setCurrentIndex(1)
    assert v.planner is v._planner
    v.tabs.setCurrentIndex(2)
    assert v.notes.toPlainText() == "正在修订"

