"""Offline observing sessions and observations. Attachments travel with the database."""
import csv
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app import config as settings


class Journal:
    def __init__(self, path=None):
        self.path = Path(path or settings.CONFIG_DIR / "observations.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS session (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS target (
                    session_id INTEGER REFERENCES session, object_id TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(session_id, object_id));
                CREATE TABLE IF NOT EXISTS observation (
                    id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES session,
                    object_id TEXT NOT NULL, target_name TEXT NOT NULL, start TEXT NOT NULL,
                    finish TEXT NOT NULL, site TEXT NOT NULL, status TEXT NOT NULL,
                    equipment TEXT NOT NULL, conditions TEXT NOT NULL, notes TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS attachment (
                    id INTEGER PRIMARY KEY, observation_id INTEGER NOT NULL REFERENCES observation,
                    filename TEXT NOT NULL, content BLOB NOT NULL);
            """)
            if "revision" not in {row["name"] for row in db.execute("PRAGMA table_info(observation)")}:
                db.execute("ALTER TABLE observation ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                self._update_saved_catalog(db)
                db.execute("PRAGMA user_version=1")

    @staticmethod
    def _update_saved_catalog(db):
        """Repair queued catalog positions by stable identifier; historical logs describe the original observation."""
        rows = db.execute("SELECT rowid, object_id, payload FROM target").fetchall()
        if not rows:
            return
        from app.api.observing_catalog import get_catalog, normalize
        catalog = None
        for row in rows:
            key = row["object_id"]
            if not key or not key.startswith(("M", "NGC", "IC", "HIP", "HD", "HYG@")):
                continue
            if catalog is None:
                catalog = get_catalog()
            matches = catalog.exact.get(normalize(key), ())
            if len(matches) != 1:
                continue
            fresh = catalog.rows[matches[0]]
            try:
                previous = json.loads(row["payload"])
            except (ValueError, TypeError):
                previous = {}
            if not isinstance(previous, dict):
                previous = {}
            if previous.get("ephemeris_key"):
                continue
            updated = {**previous, **fresh}
            if updated == previous:
                continue
            changed = db.execute("UPDATE OR IGNORE target SET object_id=?,payload=? WHERE rowid=?",
                                 (fresh["id"], json.dumps(updated, ensure_ascii=False), row["rowid"]))
            if not changed.rowcount:
                db.execute("DELETE FROM target WHERE rowid=?", (row["rowid"],))

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def session(self, name):
        name = name.strip()
        if not name:
            raise ValueError("请输入清单名称")
        with self.connection() as db:
            db.execute("INSERT INTO session(name) VALUES (?) ON CONFLICT(name) DO NOTHING", (name,))
            return db.execute("SELECT id FROM session WHERE name=?", (name,)).fetchone()[0]

    def sessions(self):
        with self.connection() as db:
            return db.execute("SELECT * FROM session ORDER BY id DESC").fetchall()

    def add(self, sid, target):
        with self.connection() as db:
            result = db.execute("INSERT OR IGNORE INTO target VALUES (?,?,?)",
                                (sid, target["id"], json.dumps(target, ensure_ascii=False)))
            return bool(result.rowcount)

    def remove(self, sid, key):
        with self.connection() as db:
            db.execute("DELETE FROM target WHERE session_id=? AND object_id=?", (sid, key))

    def targets(self, sid, on_invalid=None):
        with self.connection() as db:
            targets = []
            for row in db.execute("SELECT object_id,payload FROM target WHERE session_id=? ORDER BY rowid", (sid,)):
                try:
                    target = json.loads(row["payload"])
                    if not isinstance(target, dict) or target.get("id") != row["object_id"] or not target.get("name"):
                        raise ValueError
                except (ValueError, TypeError):
                    if on_invalid is not None:
                        on_invalid(row["object_id"])
                    continue
                targets.append(target)
            return targets

    def record(self, sid, target, start, finish, site, status, equipment, conditions, notes,
               files=(), entry=None, expected_revision=None):
        if not target or not site.strip():
            raise ValueError("请选择目标并填写观测地点")
        if start.tzinfo is None or finish.tzinfo is None or finish.timestamp() < start.timestamp():
            raise ValueError("请核对观测开始和结束时间")
        with self.connection() as db:
            values = (sid,target["id"],target["name"],start.astimezone(timezone.utc).isoformat(),
                      finish.astimezone(timezone.utc).isoformat(),
                      site.strip(),status,equipment,conditions,notes)
            if entry is None:
                entry = db.execute("INSERT INTO observation(session_id,object_id,target_name,start,finish,"
                                   "site,status,equipment,conditions,notes) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                   values).lastrowid
            else:
                changed = db.execute("UPDATE observation SET session_id=?,object_id=?,target_name=?,start=?,"
                                     "finish=?,site=?,status=?,equipment=?,conditions=?,notes=?,revision=revision+1 "
                                     "WHERE id=? AND (? IS NULL OR revision=?)",
                                     (*values,entry,expected_revision,expected_revision)).rowcount
                if not changed:
                    raise ValueError("此记录已被修改或删除，请重新打开最新记录再保存")
            for file in files:
                path = Path(file)
                self._check_external_path(path)
                with path.open("rb") as source:
                    size = os.fstat(source.fileno()).st_size
                    row = db.execute("INSERT INTO attachment(observation_id,filename,content) "
                                     "VALUES(?,?,zeroblob(?))", (entry, path.name, size)).lastrowid
                    if size:
                        with db.blobopen("attachment", "content", row) as blob:
                            shutil.copyfileobj(source, blob, length=1024*1024)
                            if blob.tell() != size:
                                raise OSError("附件在读取时发生了变化，请重试")
            return entry

    def observations(self, sid=None, query=""):
        with self.connection() as db:
            rows = db.execute("SELECT o.*, s.name AS session_name FROM observation o JOIN session s "
                              "ON s.id=o.session_id WHERE (? IS NULL OR o.session_id=?) "
                              "ORDER BY julianday(start) DESC, o.id DESC", (sid,sid)).fetchall()
        q = query.strip().casefold()
        result = []
        for row in rows:
            if q and not any(q in str(row[k]).casefold() for k in (
                    "target_name","object_id","site","status","notes","session_name","equipment","conditions")):
                continue
            record = dict(row)
            for key in ("start","finish"):
                record[key] = datetime.fromisoformat(record[key]).astimezone(timezone.utc).isoformat()
            result.append(record)
        return result

    def attachments(self, entry):
        with self.connection() as db:
            return db.execute("SELECT id,filename FROM attachment WHERE observation_id=?", (entry,)).fetchall()

    def _check_external_path(self, path):
        path = Path(path).resolve()
        database = self.path.resolve()
        for suffix in ("", "-wal", "-shm", "-journal"):
            protected = database.with_name(database.name + suffix)
            if path == protected or (protected.exists() and path.exists() and path.samefile(protected)):
                raise ValueError("请选择观测日志数据库及其工作文件以外的文件")

    @contextmanager
    def _output_path(self, path):
        self._check_external_path(path)
        path = Path(path)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
            staged = Path(file.name)
        try:
            yield staged
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)

    def save_attachment(self, file_id, path):
        with self._output_path(path) as staged, self.connection() as db:
            with db.blobopen("attachment","content",file_id,readonly=True) as blob, staged.open("wb") as dest:
                shutil.copyfileobj(blob, dest, length=1024*1024)

    def export(self, path, rows):
        columns = ("session_name","object_id","target_name","start","finish","site","status","equipment","conditions","notes")
        with self._output_path(path) as staged, staged.open("w", encoding="utf-8-sig", newline="") as dest:
            writer = csv.writer(dest)
            writer.writerow(("清单","编号","目标","开始","结束","地点","结果","器材","条件","记录"))
            for r in rows:
                writer.writerow(r[k] for k in columns)

    def backup(self, path):
        with self._output_path(path) as staged, self.connection() as db:
            dest = sqlite3.connect(staged)
            try:
                db.backup(dest)
            finally:
                dest.close()
