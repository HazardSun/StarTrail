import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from app.api.observing_journal import Journal


def field_log(tmp_path):
    journal = Journal(tmp_path / "journal.sqlite3")
    moment = datetime.fromisoformat("2026-11-23T22:00:00+08:00")
    args = (journal.session("深空"), {"id": "M031", "name": "仙女座星系"}, moment, moment,
            "杭州", "已见", "8x40", "少云", "第一份记录")
    return journal, args


def test_stale_edit_preserves_new_notes_and_attachments(tmp_path):
    journal, args = field_log(tmp_path)
    entry = journal.record(*args)
    other = Journal(journal.path)
    first = other.observations()[0]
    assert first["start"] == "2026-11-23T14:00:00+00:00"
    attachment = tmp_path / "sketch"
    attachment.write_bytes(b"drawing")
    journal.record(*args[:-1], "清晰可见", files=[attachment], entry=entry,
                   expected_revision=first["revision"])
    with pytest.raises(ValueError, match="重新打开"):
        other.record(*args, files=[attachment], entry=entry, expected_revision=first["revision"])
    assert other.observations(query="少云")[0]["notes"] == "清晰可见"
    assert len(other.attachments(entry)) == 1


def test_old_database_migrates_and_displays_local_offsets_as_utc(tmp_path):
    journal, args = field_log(tmp_path)
    journal.record(*args)
    with journal.connection() as db:
        db.execute("ALTER TABLE observation DROP COLUMN revision")
        db.execute("UPDATE observation SET start='2026-11-23T22:00:00+08:00'")
    old = Journal(journal.path)
    row, = old.observations()
    assert row["revision"] == 0 and row["start"] == "2026-11-23T14:00:00+00:00"


def test_upgrade_repairs_saved_pointing_and_preserves_history(tmp_path):
    journal, args = field_log(tmp_path)
    sid, original = args[:2]
    target = {**original, "name": "旧星表名称", "ra_deg": 0, "dec_deg": 0}
    journal.add(sid, target)
    journal.add(sid, {**target, "id": "NGC 224"})
    journal.record(sid, target, *args[2:])
    with journal.connection() as db:
        db.execute("PRAGMA user_version=0")
    upgraded = Journal(journal.path)
    corrected, = upgraded.targets(sid)
    assert corrected["id"] == "M031" and corrected["ra_deg"] == pytest.approx(10.68479, abs=0.001)
    assert upgraded.observations()[0]["target_name"] == "旧星表名称"


def test_v130_messier_snapshot_no_longer_points_at_ngc1954(tmp_path):
    journal, args = field_log(tmp_path)
    sid = args[0]
    journal.add(sid, {"id": "M001", "name": "蟹状星云", "ra_deg": 83.20137,
                      "dec_deg": -14.06278, "type": "星系"})
    with journal.connection() as db:
        db.execute("PRAGMA user_version=0")
    crab, = Journal(journal.path).targets(sid)
    assert crab["id"] == "M001" and crab["type"] == "超新星遗迹"
    assert crab["ra_deg"] == pytest.approx(83.633, abs=.01)
    assert crab["dec_deg"] == pytest.approx(22.014, abs=.01)


def test_file_operations_protect_journal_and_previous_export(tmp_path):
    journal, args = field_log(tmp_path)
    asset = tmp_path / "blank"
    asset.write_bytes(b"")
    entry = journal.record(*args, files=[asset])
    file_id = journal.attachments(entry)[0]["id"]
    alias = tmp_path / "alias"
    alias.hardlink_to(journal.path)
    for path in (journal.path, alias, Path(str(journal.path) + "-wal")):
        with pytest.raises(ValueError):
            journal.save_attachment(file_id, path)
        with pytest.raises(ValueError):
            journal.export(path, [])
        with pytest.raises(ValueError):
            journal.backup(path)
        with pytest.raises(ValueError):
            journal.record(*args, files=[path])
    destination = tmp_path / "exports.csv"
    destination.write_text("已有文件", encoding="utf8")
    with pytest.raises(KeyError):
        journal.export(destination, [{}])
    assert destination.read_text(encoding="utf8") == "已有文件"
    with pytest.raises(sqlite3.Error):
        journal.save_attachment(-1, destination)
    assert destination.read_text(encoding="utf8") == "已有文件"
    assert len(journal.observations()) == 1


def test_damaged_queue_row_does_not_hide_other_targets(tmp_path):
    journal, args = field_log(tmp_path)
    sid, target = args[:2]
    journal.add(sid, target)
    with journal.connection() as db:
        db.execute("INSERT INTO target VALUES (?,?,?)", (sid, "custom:old", "{"))
    unreadable = []
    assert journal.targets(sid, on_invalid=unreadable.append) == [target]
    assert unreadable == ["custom:old"]
    with journal.connection() as db:
        assert db.execute("SELECT count(*) FROM target").fetchone()[0] == 2
