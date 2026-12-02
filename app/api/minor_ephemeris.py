"""Daily geocentric ICRF astrometry and photometry from JPL Horizons."""
import csv
import gzip
import json
import math
import os
import tempfile
from datetime import date
from functools import lru_cache
from pathlib import Path

from app.api.client import get_session, get_with_fallback
from app import config as settings

HORIZONS = "https://ssd.jpl.nasa.gov/api/horizons.api"
DATA = Path(__file__).resolve().parents[2] / "data"
COMMANDS = ("1;", "4;", "2;", "3;", "7;", "6;", "15;", "8;", "433;", "16;", "29;", "52;",
            "DES=1P;CAP;NOFRAG;", "DES=2P;CAP;NOFRAG;", "DES=67P;CAP;NOFRAG;")
FILENAME = "minor_horizons.json.gz"


def horizon_rows(command, start, end, step, quantities, center="500@399"):
    params = dict(format="json", COMMAND=f"'{command}'", EPHEM_TYPE="OBSERVER",
                  CENTER=f"'{center}'", START_TIME=f"'{start}'", STOP_TIME=f"'{end}'",
                  STEP_SIZE=f"'{step}'", QUANTITIES=f"'{quantities}'", ANG_FORMAT="DEG",
                  CAL_FORMAT="JD", CSV_FORMAT="YES", EXTRA_PREC="YES", OBJ_DATA="NO")
    response = get_with_fallback(HORIZONS, session=get_session(), params=params, timeout=(5, 35))
    response.raise_for_status()
    body = response.json().get("result", "")
    if "$$SOE" not in body or "$$EOE" not in body:
        raise ValueError("Horizons 暂未提供该目标的星历")
    lines = body.split("$$SOE", 1)[1].split("$$EOE", 1)[0].strip().splitlines()
    return list(csv.reader(lines, skipinitialspace=True))


def download_snapshot(start, end, destination=None):
    """Publish all targets together, and retain the previous file on any failure."""
    days = (end - start).days
    if not 1 <= days <= 1500:
        raise ValueError("星历日期范围无效")
    start_jd = start.toordinal() + 1721424.5
    objects = {}
    for command in COMMANDS:
        raw = horizon_rows(command, start, end, "1 d", "1,9,20")
        if len(raw) != days + 1:
            raise ValueError("Horizons 返回的日期不完整")
        records = []
        for i, row in enumerate(raw):
            jd, ra, dec, distance = map(float, (row[0], row[3], row[4], row[7]))
            if (jd != start_jd + i or not 0 <= ra <= 360 or not -90 <= dec <= 90
                    or not math.isfinite(distance) or distance <= 0):
                raise ValueError("Horizons 返回的坐标或日期无效")
            mag = None if row[5].strip() in ("n.a.", "") else float(row[5])
            if mag is not None and not math.isfinite(mag):
                raise ValueError("Horizons 返回的亮度无效")
            records.append([round(ra, 7), round(dec, 7), round(distance, 8), mag])
        objects[command] = records
    path = destination or settings.CONFIG_DIR / f"minor_horizons_{start.year}.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        with gzip.open(temp_path, "wt", encoding="utf-8") as f:
            json.dump(dict(start=start.isoformat(), end=end.isoformat(), objects=objects,
                           source="NASA/JPL Horizons · Earth geocenter ICRF · UTC daily"),
                      f, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
    return path


@lru_cache(maxsize=4)
def _read(path, stamp):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        data = json.load(f)
    return date.fromisoformat(data["start"]), date.fromisoformat(data["end"]), data["objects"]


def _xyz(row):
    ra, dec = map(math.radians, row[:2])
    d = row[2]
    return (d * math.cos(dec) * math.cos(ra), d * math.cos(dec) * math.sin(ra), d * math.sin(dec))


def at_time(utc, only=None):
    """Cubic Cartesian interpolation across RA=0, linear at coverage boundaries."""
    paths = [settings.CONFIG_DIR / f"minor_horizons_{utc.year}.json.gz"]
    if (utc.month, utc.day, utc.hour, utc.minute, utc.second, utc.microsecond) == (1, 1, 0, 0, 0, 0):
        paths.append(settings.CONFIG_DIR / f"minor_horizons_{utc.year - 1}.json.gz")
    paths.append(DATA / FILENAME)
    for path in paths:
        try:
            start, end, objects = _read(path, path.stat().st_mtime_ns)
            days = (utc.date() - start).days
            offset = (utc.hour + utc.minute / 60 + (utc.second + utc.microsecond / 1e6) / 3600) / 24
            if days < 0 or days + offset > (end - start).days:
                continue
            result = {}
            keys = objects if only is None else (only,)
            for key in keys:
                table = objects.get(key)
                if not table:
                    continue
                a, b = table[days], table[min(days + 1, len(table) - 1)]
                u = offset
                if u and 0 < days < len(table) - 2:
                    axes = zip(*(_xyz(r) for r in table[days-1:days+3]))
                    # Catmull–Rom spline through the two bracketing samples.
                    vector = tuple(q + 0.5*u*((r-p) + u*((2*p-5*q+4*r-s) +
                                   u*(3*q-p-3*r+s))) for p,q,r,s in axes)
                else:
                    vector = tuple(x + (y-x)*u for x,y in zip(_xyz(a), _xyz(b)))
                mag = a[3] if offset == 0 else None
                if a[3] is not None and b[3] is not None:
                    mag = a[3] + (b[3] - a[3]) * offset
                result[key] = vector, mag
            return result
        except (OSError, ValueError, KeyError, IndexError, EOFError, TypeError):
            continue
    return {}


def topocentric(calc, place, times, vectors, barycenter=None):
    """Translate light-time-corrected ICRF data to the site before aberration."""
    import numpy as np
    from skyfield.positionlib import Astrometric
    pos = Astrometric(np.asarray(vectors).T - place.at(times).position.au, t=times, center=place)
    pos.center_barycentric = (calc._earth + place).at(times) if barycenter is None else barycenter
    pos._ephemeris = calc._eph
    return pos


def directions(calc, place, times, key, barycenter=None):
    """Return apparent positions throughout a plan, with NaNs for uncovered dates."""
    import numpy as np
    from skyfield.positionlib import Apparent
    indices = []
    vectors = []
    for i, dt in enumerate(times.utc_datetime()):
        entry = at_time(dt, key).get(key)
        if entry is not None:
            indices.append(i)
            vectors.append(entry[0])
    if len(indices) == len(times):
        return topocentric(calc, place, times, vectors, barycenter).apparent()
    xyz = np.full((3, len(times)), np.nan)
    if indices:
        # Skyfield's light-time correction requires finite input for every date.
        subset = topocentric(calc, place, times[np.asarray(indices)], vectors).apparent()
        xyz[:,indices] = subset.xyz.au
    return Apparent(xyz, t=times, center=place)


def update_year(year):
    start = date(year, 1, 1)
    download_snapshot(start, date(year + 1, 1, 1))
    return f"已保存 {year} 年的 15 个小天体星历"
