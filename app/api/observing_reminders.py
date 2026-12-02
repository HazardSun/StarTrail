"""Persist and deliver local observing-window alerts using absolute UTC instants."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from app.config import CONFIG_DIR


@dataclass(frozen=True)
class Reminder:
    key: int
    site: str
    target: str
    start: float
    end: float
    zone: str
    status: str


class ReminderStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else CONFIG_DIR / "observing_reminders.sqlite3"

    def _open(self, timeout=2):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=timeout)
        db.execute("""CREATE TABLE IF NOT EXISTS reminder(
            id INTEGER PRIMARY KEY, site TEXT NOT NULL, target_id TEXT NOT NULL, target TEXT NOT NULL,
            start REAL NOT NULL, end REAL NOT NULL, zone TEXT NOT NULL, weather TEXT NOT NULL,
            delivered INTEGER NOT NULL DEFAULT 0, UNIQUE(site,target_id,start))""")
        return db

    def add(self, site, target_id, target, start, end, zone, weather):
        if start.tzinfo is None or end.tzinfo is None or end.timestamp() <= start.timestamp():
            raise ValueError("提醒需要带时区的有效起止时刻")
        if end.timestamp() <= datetime.now(timezone.utc).timestamp():
            raise ValueError("这个窗口已经结束")
        with closing(self._open()) as db, db:
            db.execute("""INSERT INTO reminder(site,target_id,target,start,end,zone,weather)
                        VALUES(?,?,?,?,?,?,?) ON CONFLICT(site,target_id,start) DO UPDATE SET
                        end=excluded.end, zone=excluded.zone, weather=excluded.weather,
                        target=excluded.target, delivered=0""",
                       (site, str(target_id), target, start.timestamp(), end.timestamp(), zone, weather))

    def pending(self, now):
        if not self.path.exists():
            return []
        with closing(self._open()) as db:
            rows = db.execute("""SELECT id,site,target,start,end,zone,weather FROM reminder
                                 WHERE delivered=0 AND end>? ORDER BY start,id""", (now,)).fetchall()
        return [Reminder(*row) for row in rows]

    def claim_due(self, now):
        if not self.path.exists():
            return []
        with closing(self._open(timeout=0.05)) as db, db:
            if not db.execute("SELECT 1 FROM reminder WHERE delivered=0 AND start<=? AND end>? LIMIT 1",
                              (now, now)).fetchone():
                return []
            rows = db.execute("""UPDATE reminder SET delivered=1 WHERE delivered=0 AND start<=? AND end>?
                                RETURNING id,site,target,start,end,zone,weather""", (now, now)).fetchall()
        return [Reminder(*row) for row in rows]

    def cancel(self, key):
        if self.path.exists():
            with closing(self._open()) as db, db:
                db.execute("DELETE FROM reminder WHERE id=?", (key,))
