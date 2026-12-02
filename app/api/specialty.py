"""Observing calculations for lunar terrain, Jupiter's moons, and visual sequences."""
import json
import math
import os
import tempfile
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from app import config as settings
from app.api.astronomy_api import sky, to_utc
from app.api.minor_ephemeris import DATA, horizon_rows

JOVIAN_MOONS = {"501": "木卫一 Io", "502": "木卫二 Europa", "503": "木卫三 Ganymede", "504": "木卫四 Callisto"}
EVENTS = {"t": "凌木", "O": "木掩", "p": "部分食", "P": "木掩并部分食", "u": "全食", "U": "木掩并全食"}


@lru_cache(maxsize=1)
def catalog():
    return json.loads((DATA / "specialty_catalog.json").read_text(encoding="utf8"))


@lru_cache(maxsize=1)
def lunar_frame():
    from skyfield.api import PlanetaryConstants
    pc = PlanetaryConstants()
    for name in ("moon_080317.tf", "pck00008.tpc"):
        with (DATA / "lunar" / name).open("rb") as f:
            pc.read_text(f)
    f = (DATA / "lunar" / "moon_pa_de421_1900-2050.bpc").open("rb")
    try:
        pc.read_binary(f)
        return pc.build_frame_named("MOON_ME_DE421")
    except Exception:
        f.close()
        raise


def terrain(at):
    """Solar and observer altitudes above a spherical lunar feature's horizon."""
    from skyfield.api import wgs84
    if not sky._ensure_loaded():
        raise ValueError("月球星历暂不可用")
    t = sky._ts.from_datetime(to_utc(at))
    frame = lunar_frame()
    moon = sky._eph["moon"]
    observer = sky._earth + wgs84.latlon(settings.config.latitude, settings.config.longitude)
    sun = moon.at(t).observe(sky._eph["sun"]).apparent()
    sublat, sublon, _ = sun.frame_latlon(frame)
    obs_lat, obs_lon, _ = moon.at(t).observe(observer).apparent().frame_latlon(frame)
    moon_alt = observer.at(t).observe(moon).apparent().altaz()[0].degrees
    def altitude(phi, lam, lat, lon):
        dot = math.sin(phi) * math.sin(lat) + math.cos(phi) * math.cos(lat) * math.cos(lon-lam)
        return math.degrees(math.asin(max(-1.0, min(1.0, dot))))
    rows = []
    for loc in catalog()["moon"]:
        lat, lon = math.radians(loc["lat"]), math.radians(loc["lon"])
        sun_alt = altitude(sublat.radians, sublon.radians, lat, lon)
        earth_alt = altitude(obs_lat.radians, obs_lon.radians, lat, lon)
        # On the Moon the subsolar longitude decreases with time (east-positive).
        side = "月面上午" if math.sin(sublon.radians - lon) > 0 else "月面下午"
        rows.append((loc, sun_alt, earth_alt, side))
    return (moon_alt, sublat.degrees, (sublon.degrees + 180) % 360 - 180, rows,
            obs_lat.degrees, obs_lon.degrees)


def fetch_jupiter(start, end):
    """Five-minute geocentric Horizons satellite visibility codes (quantity 12)."""
    days = (end - start).days
    result = {(start + timedelta(days=i)).isoformat(): [] for i in range(days)}
    jd0 = start.toordinal() + 1721424.5
    for body in JOVIAN_MOONS:
        measurements = horizon_rows(body, start, end, "5 m", "12")
        if len(measurements) != days * 288 + 1:
            raise ValueError("木卫事件采样不完整")
        states = []
        for i, row in enumerate(measurements):
            code = row[4].strip().lstrip("/")
            if (abs(float(row[0]) - jd0 - i / 288) > 0.000003
                    or code not in (*EVENTS, "*")):
                raise ValueError("Horizons 木卫事件字段无效")
            states.append(code)
        for d, events in enumerate(result.values()):
            day = states[d * 288:(d + 1) * 288 + 1]
            i = 0
            while i < 288:
                code = day[i]
                j = i + 1
                while j < 288 and day[j] == code:
                    j += 1
                if code in EVENTS:
                    events.append([body, code, i * 5, j * 5])
                i = j
    for events in result.values():
        events.sort(key=lambda e: e[2])
    return result


def jupiter_day(day, online=False):
    key = day.isoformat()
    path = settings.CONFIG_DIR / ("jupiter_" + key + ".json")
    if online:
        records = fetch_jupiter(day, day + timedelta(days=1))[key]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", dir=path.parent, delete=False) as f:
                tmp = Path(f.name)
                json.dump(records, f)
            os.replace(tmp, path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return records
    try:
        return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        try:
            return json.loads((DATA / "jupiter_events.json").read_text(encoding="utf8")).get(key)
        except (OSError, ValueError):
            return None


def sequence_points(star):
    """Tangent-plane comparison positions (north up, east left), units of half-field."""
    ra, dec = map(math.radians, (star["ra"], star["dec"]))
    limit = math.tan(math.radians(star["fov"] / 120))
    points = []
    for comp in star["comparison"]:
        a, d = map(math.radians, (comp["ra"], comp["dec"]))
        z = math.sin(dec) * math.sin(d) + math.cos(dec) * math.cos(d) * math.cos(a - ra)
        if z <= 0:
            continue
        x = -math.cos(d) * math.sin(a - ra) / (z * limit)
        y = -(math.cos(dec) * math.sin(d) - math.sin(dec) * math.cos(d) * math.cos(a - ra)) / (z * limit)
        if abs(x) <= 1 and abs(y) <= 1:
            points.append((x, y, comp))
    return sorted(points, key=lambda p: p[2]["v"])
