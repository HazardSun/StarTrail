from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from app.api.observing_catalog import coordinates, get_catalog, separation
from app.api.observing_journal import Journal


def test_catalog_aliases_coordinates_and_field_wrap():
    c = get_catalog()
    m31 = c.search("NGC 224")[0]
    assert m31 == c.search("仙女座大星系")[0] == c.search("m 031")[0]
    assert c.search("HIP32349")[0] == c.search("Sirius")[0] == c.search("天狼星")[0]
    assert c.search("M40")[0]["type"] == "光学双星"
    assert c.search("WDS 19307+2758")[0]["id"] == c.search("Albireo")[0]["id"]
    assert c.search("GCVS RR Lyr")[0]["id"] == c.search("RR Lyr")[0]["id"]
    assert c.search("mars")[0]["ephemeris_key"] == "mars"
    assert coordinates("24:12:00,+20:00:00") is None
    assert coordinates("00:00:00,-00:30:00")["dec_deg"] == -.5
    assert coordinates("12:60:00,10") is None
    direction = (359.9, 89.)
    local, x, y = c.field(*direction,.035,.05)
    assert len(local) and all(abs(x)<=.035) and all(abs(y)<=.05)
    assert separation((359,0),(1,0)) == pytest.approx(2)


def test_journal_persists_records_and_attachment_atomically(tmp_path):
    path = tmp_path / "field.sqlite3"
    journal = Journal(path)
    sid = journal.session("周末")
    target = get_catalog().search("M31")[0]
    assert journal.add(sid,target) and not journal.add(sid,get_catalog().search("NGC224")[0])
    now = datetime.now(timezone.utc)
    attachment = tmp_path / "photo.bin"
    attachment.write_bytes(b"observation-photo")
    args = sid,target,now,now+timedelta(minutes=2),"站点A","已见","8x40","少云","尘带"
    with pytest.raises(FileNotFoundError):
        journal.record(*args,files=[attachment,tmp_path/"missing"])
    assert not journal.observations(sid)
    oid = journal.record(*args,files=[attachment])
    with pytest.raises(FileNotFoundError):
        journal.record(*args[:-1], "不应提交", files=[tmp_path/"missing"], entry=oid)
    assert journal.observations(sid)[0]["notes"] == "尘带"
    assert journal.record(*args[:-1], "尘带清楚", entry=oid) == oid
    journal.remove(sid,target["id"])
    journal.backup(tmp_path/"backup.sqlite3")
    copy = Journal(tmp_path/"backup.sqlite3")
    rows = copy.observations(query="尘带")
    assert len(rows)==1 and rows[0]["id"]==oid
    files = copy.attachments(oid)
    copy.save_attachment(files[0]["id"],tmp_path/"retrieved")
    assert (tmp_path/"retrieved").read_bytes()==attachment.read_bytes()
    copy.export(tmp_path/"log.csv", rows)
    assert "NGC" not in (tmp_path/"log.csv").read_text(encoding="utf-8-sig").splitlines()[0]
    assert "尘带" in (tmp_path/"log.csv").read_text(encoding="utf-8-sig")


def test_main_workbench_find_plan_record_and_reopen(qt_workbench, tmp_path):
    view = qt_workbench
    view.catalog = view.finder.catalog = get_catalog()
    view.search.setText("M31")
    view._search()
    assert view.finder.target["id"] == "M031"
    view._add_target()
    assert view.planner.targets[0]["id"] == "M031"
    view.tabs.setCurrentIndex(1)
    view.queue.setCurrentRow(0)
    view._note_target()
    assert view.tabs.currentIndex()==2
    view.notes.setPlainText("淡淡的星系核")
    view.result.setCurrentText("已见")
    view._save_record()
    assert view.tabs.currentIndex()==3 and "淡淡的星系核" in view.history_detail.toPlainText()
    assert Journal(view.journal.path).observations(query="星系核")
    view._edit_record()
    assert view.tabs.currentIndex() == 2 and view.notes.toPlainText() == "淡淡的星系核"
    view.notes.setPlainText("确认星系核")
    view._save_record()
    rows = Journal(view.journal.path).observations()
    assert len(rows) == 1 and rows[0]["notes"] == "确认星系核"
    view.tabs.setCurrentIndex(0)
    view.finder.resize(500,250)
    view.mx.setChecked(True)
    point = QPointF(100,80)
    coord = view.finder.sky_at(point,view.finder.center)
    assert (view.finder.project(coord)-point).manhattanLength()<1e-7
    assert not view.finder.grab().isNull()


@pytest.fixture
def qt_workbench(monkeypatch,tmp_path):
    from app.views import observing_view
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(observing_view, "Journal",lambda:Journal(tmp_path/"workbench.sqlite3"))
    v = observing_view.ObservingView()
    yield v
    v.deleteLater()
