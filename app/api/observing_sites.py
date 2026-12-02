"""Named observing sites and azimuth-dependent horizon profiles."""
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import CONFIG_DIR, config
from app.core.time_utils import site_now


def site_timezone(name):
    match = re.fullmatch(r"UTC([+-])(\d{2}):(\d{2})", name)
    if match:
        sign, h, m = match.groups()
        minutes = int(h) * 60 + int(m)
        if int(m) >= 60 or minutes > 840:
            raise ValueError("UTC 偏移必须在 ±14:00 以内")
        return timezone(timedelta(minutes=minutes if sign == "+" else -minutes))
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("请输入有效的 IANA 时区，如 Asia/Shanghai") from None


def horizon_profile(text):
    """Comma-separated azimuth:altitude pairs, interpolated around the circle."""
    values = {}
    for entry in text.replace("，", ",").split(","):
        if not entry.strip():
            continue
        try:
            az, alt = map(float, entry.replace("：", ":").split(":"))
        except ValueError:
            raise ValueError("遮挡格式示例：0:5, 90:25, 180:5, 270:10") from None
        if not (0 <= az <= 360 and 0 <= alt <= 90) or az % 360 in values:
            raise ValueError("方位须为互不重复的 0–360°，遮挡高度须在 0–90°")
        values[az % 360] = alt
    return tuple(sorted(values.items()))


@dataclass(frozen=True)
class ObservingSite:
    name: str
    lat: float
    lon: float
    elevation: float
    zone: str
    horizon: tuple = ()
    site_id: int | None = None

    def __post_init__(self):
        if not self.name.strip() or len(self.name) > 100:
            raise ValueError("请输入 1–100 字的站点名称")
        if not (-90 <= self.lat <= 90 and -180 <= self.lon <= 180
                and -500 <= self.elevation <= 9000):
            raise ValueError("经纬度或海拔超出范围")
        site_timezone(self.zone)
        profile = horizon_profile(",".join(f"{a}:{b}" for a, b in self.horizon))
        object.__setattr__(self, "horizon", profile)

    @classmethod
    def current(cls):
        dt = site_now()
        name = (config.city_name or "").strip()[:100] or "当前观测点"
        key = getattr(dt.tzinfo, "key", None)
        if key and key != "local":
            return cls(name, config.latitude, config.longitude, 0, key)
        minutes = round(dt.utcoffset().total_seconds() / 60)
        h, m = divmod(abs(minutes), 60)
        zone = f"UTC{'+' if minutes >= 0 else '-'}{h:02d}:{m:02d}"
        return cls(name, config.latitude, config.longitude, 0, zone)

    def obstruction(self, azimuth):
        if not self.horizon:
            return 0.0
        angle = azimuth % 360
        az0, h0 = self.horizon[-1]
        az0 -= 360
        for az1, h1 in (*self.horizon, (self.horizon[0][0] + 360, self.horizon[0][1])):
            if angle <= az1:
                return h0 + (h1 - h0) * (angle - az0) / (az1 - az0)
            az0, h0 = az1, h1


class SiteStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else CONFIG_DIR / "observing_sites.sqlite3"

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("""CREATE TABLE IF NOT EXISTS site (
            id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, lat REAL NOT NULL,
            lon REAL NOT NULL, elevation REAL NOT NULL, zone TEXT NOT NULL, horizon TEXT NOT NULL)""")
        return db

    def sites(self):
        if not self.path.exists():
            return []
        with closing(self._open()) as db:
            rows = db.execute("SELECT name,lat,lon,elevation,zone,horizon,id FROM site ORDER BY name").fetchall()
        return [ObservingSite(*row[:5], json.loads(row[5]), row[6]) for row in rows]

    def save(self, site):
        values = (site.name.strip(), site.lat, site.lon, site.elevation, site.zone, json.dumps(site.horizon))
        with closing(self._open()) as db, db:
            try:
                if site.site_id is None:
                    cur = db.execute("INSERT INTO site(name,lat,lon,elevation,zone,horizon) VALUES(?,?,?,?,?,?)", values)
                    return cur.lastrowid
                cur = db.execute("UPDATE site SET name=?,lat=?,lon=?,elevation=?,zone=?,horizon=? WHERE id=?",
                                 (*values, site.site_id))
                if not cur.rowcount:
                    raise ValueError("站点已删除，请重新加载")
                return site.site_id
            except sqlite3.IntegrityError:
                raise ValueError("已有同名站点") from None

    def remove(self, site_id):
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM site WHERE id=?", (site_id,))
