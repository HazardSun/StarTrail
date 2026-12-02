"""Offline J2000 catalog search and tangent-plane finder charts."""
import math
import re
import threading
import unicodedata

import numpy as np

from app.api import astronomy_api as aa
from app.config import config


def normalize(value):
    value = unicodedata.normalize("NFKC", str(value)).casefold().strip()
    value = re.sub(r"\b(m|mel|ngc|ic|hip|hd|pgc|ugc)\s*0*(\d+)", r"\1\2", value)
    return re.sub(r"\s+", "", value)


def coordinates(text):
    parts = text.strip().replace("，", ",").split(",")
    if len(parts) != 2:
        return None
    def angle(s, is_ra):
        s = s.strip()
        if ":" not in s:
            return float(s)
        match = re.fullmatch(r"([+-]?)(\d+):(\d{1,2})(?::(\d{1,2}(?:\.\d+)?))?", s)
        if match is None:
            raise ValueError
        sign, degrees, minutes, seconds = match.groups()
        h, m = int(degrees), int(minutes)
        sec = float(seconds or 0)
        if not (0 <= m < 60 and 0 <= sec < 60):
            raise ValueError
        return (-1 if sign == "-" else 1) * (h + m / 60 + sec / 3600) * (15 if is_ra else 1)
    try:
        ra, dec = angle(parts[0], True), angle(parts[1], False)
    except (ValueError, OverflowError):
        return None
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        return None
    return {"id": f"coord:{ra:.8f},{dec:.8f}", "name": text.strip(), "type": "自定坐标",
            "ra_deg": ra, "dec_deg": dec, "mag": None}


def target_position(row, at, latitude=None, longitude=None):
    """Return reference-axis RA/Dec in degrees and the site's altitude/azimuth."""
    latitude = config.latitude if latitude is None else latitude
    longitude = config.longitude if longitude is None else longitude
    if row.get("ephemeris_key"):
        if not aa.sky._ensure_loaded():
            return None
        try:
            t = aa.sky._ts.from_datetime(aa.to_utc(at))
            site = aa._sf_wgs84.latlon(latitude, longitude)
            key = row["ephemeris_key"]
            if key.startswith("horizons:"):
                from app.api.minor_ephemeris import at_time, topocentric
                command = key.removeprefix("horizons:")
                sample = at_time(aa.to_utc(at), command).get(command)
                if sample is None:
                    return None
                position = topocentric(aa.sky, site, t, sample[0])
            else:
                position = (aa.sky._earth + site).at(t).observe(aa.sky._eph[key])
            ra, dec, _ = position.radec()
            apparent = position.apparent()
            alt, az, _ = apparent.altaz()
            return ra.hours*15, dec.degrees, alt.degrees, az.degrees
        except (KeyError, ValueError):
            return None
    ra, dec = row["ra_deg"], row["dec_deg"]
    rd = aa.precess_j2000(ra, dec, at)
    pos = aa.radec_to_altaz(rd[0]/15, rd[1], latitude, longitude, at)
    return ra, dec, pos.alt_deg, pos.az_deg


def sky_basis(ra_deg, dec_deg):
    a, d = np.radians([ra_deg, dec_deg])
    return np.array([[np.cos(d)*np.cos(a), np.cos(d)*np.sin(a), np.sin(d)],
                     [-np.sin(a), np.cos(a), 0],
                     [-np.sin(d)*np.cos(a), -np.sin(d)*np.sin(a), np.cos(d)]])


def sky_direction(vector):
    x, y, z = vector
    return math.degrees(math.atan2(y, x)) % 360, math.degrees(math.atan2(z, math.hypot(x, y)))


def separation(first, second):
    a, b = (sky_basis(*p)[0] for p in (first, second))
    return math.degrees(math.atan2(np.linalg.norm(np.cross(a, b)), np.dot(a, b)))


def minor_target(body):
    key = body["horizons"]
    number = key.removeprefix("DES=").split(";")[0]
    return {"id": "minor:" + number, "name": body["name"],
            "type": "彗星" if body["type"] == "comet" else "小行星",
            "ra_deg": None, "dec_deg": None, "mag": None, "ephemeris_key": "horizons:" + key}


def specialty_target(row, variable):
    key = ("GCVS " + row["name"]) if variable else ("WDS " + row["wds"])
    return dict(id=key, name=row["name"], ra_deg=row["ra"], dec_deg=row["dec"],
                type="变星" if variable else "双星")


class Catalog:
    def __init__(self):
        aa._load_hyg_stars()
        aa._load_dso()
        self.rows = []
        self.keys = []
        self.exact = {}

        def index(keys):
            i = len(self.keys)
            for key in keys:
                self.exact.setdefault(key, []).append(i)
            self.keys.append("\0".join(keys))

        def add(key, name, kind, ra, dec, mag, aliases, **extra):
            self.rows.append(dict(id=key, name=name, type=kind, ra_deg=ra, dec_deg=dec,
                                  mag=mag if mag is not None and mag < 99 else None, **extra))
            names = dict.fromkeys(normalize(s) for s in (key, name, *aliases) if s)
            index(names)
        for obj in aa.DSO_CATALOG:
            aliases = re.findall(r"(?:Mel|M|NGC|IC)\s*\d+[A-Z]?", obj["name"])
            aliases.extend(obj.get("common", "").split(","))
            aliases.extend(obj.get("ids", "").split(","))
            if obj["id"] == "M031":
                aliases.append("仙女座大星系")
            elif obj["id"] == "M040":
                aliases.append("WNC 4")
            elif obj["id"] == "M045":
                aliases.extend(("Melotte 22", "七姊妹星团"))
            add(obj["id"], obj.get("cn") or obj["name"], obj["type"], obj["ra"], obj["dec"],
                obj.get("mag"), aliases, size=obj.get("size"), surface=obj.get("surf_br"))
        for label, key in (("太阳","sun"),("月亮","moon"),("水星","mercury"),("金星","venus"),
                           ("火星","mars"),("木星","jupiter barycenter"),("土星","saturn barycenter"),
                           ("天王星","uranus barycenter"),("海王星","neptune barycenter")):
            add("solar:"+key, label, "太阳系天体", None, None, None, [key.split()[0]], ephemeris_key=key)
        aa.sky._load_minor_bodies()
        for body in aa.sky._MINOR_BODIES:
            key = body.get("horizons")
            if not key:
                continue
            name = body["name"]
            cn, designation = name.split(" ", 1)
            target = minor_target(body)
            number = target["id"].split(":")[1]
            aliases = [cn, designation, number, "(" + number + ")", designation.split()[-1],
                       designation.split("/")[-1]]
            add(target["id"], name, target["type"], None, None, None, aliases,
                ephemeris_key=target["ephemeris_key"])
        from app.api.specialty import catalog as specialty_catalog
        for section in ("double", "variable"):
            for row in specialty_catalog()[section]:
                target = specialty_target(row, section == "variable")
                aliases = [row.get("wds")] + row["name"].split() if section == "double" else []
                add(target["id"], target["name"], target["type"], target["ra_deg"],
                    target["dec_deg"], None, aliases)
        self.star_start = len(self.rows)
        for i, star in enumerate(aa.HYG_ROWS):
            hip = f"HIP {star['hip']}" if star.get("hip") else ""
            hd = f"HD {star['hd']}" if star.get("hd") else ""
            name = star["n"]
            key = hip or f"HYG@{star['ra']:.6f},{star['dec']:.6f}:{i}"
            label = name if name != "?" else hd or key
            mag = star["m"]
            self.rows.append(dict(id=key, name=label, type="恒星", ra_deg=star["ra"],
                                  dec_deg=star["dec"], mag=mag if mag is not None and mag < 99 else None))
            # Most HYG labels are already their HIP identifier. Build these known
            # numeric aliases directly; only free-text names need Unicode/regex normalization.
            hip_key = f"hip{star['hip']}" if isinstance(star.get("hip"), int) and hip else normalize(key)
            keys = {hip_key: None}
            if hd:
                hd_key = f"hd{star['hd']}" if isinstance(star["hd"], int) else normalize(hd)
                keys[hd_key] = None
            if label != key and label != hd:
                keys[normalize(label)] = None
            for alias in (star.get("e"), *star.get("aliases", ())):
                if alias:
                    keys[normalize(alias)] = None
            index(keys)
        stars = aa.HYG_ROWS
        a = np.radians([s["ra"] for s in stars])
        d = np.radians([s["dec"] for s in stars])
        self.vectors = np.column_stack((np.cos(d)*np.cos(a), np.cos(d)*np.sin(a), np.sin(d)))
        self.mag = np.array([s["m"] for s in stars])

    def search(self, text, limit=80):
        coord = coordinates(text)
        if coord:
            return [coord]
        q = normalize(text)
        if not q:
            return [self.rows[i] for k in ("m31","m42","m45","m13","sirius","vega")
                    for i in self.exact.get(k, [])][:limit]
        indices = self.exact.get(q)
        if indices:
            return [self.rows[i] for i in indices[:limit]]
        matches = []
        if "\0" in q:
            return []
        for i, names in enumerate(self.keys):
            if q in names:
                matches.append(self.rows[i])
                if len(matches) >= limit:
                    break
        return matches

    def field(self, ra, dec, limit_x, limit_y):
        # Tangent-plane distances, west to the right, north up.
        basis = sky_basis(ra, dec)
        depth = np.einsum("ij,j->i", self.vectors, basis[0])
        idx = np.flatnonzero(depth >= 1 / math.sqrt(1 + limit_x**2 + limit_y**2))
        x = -(self.vectors[idx] @ basis[1]) / depth[idx]
        y = -(self.vectors[idx] @ basis[2]) / depth[idx]
        inside = (np.abs(x) <= limit_x) & (np.abs(y) <= limit_y)
        return idx[inside], x[inside], y[inside]


_catalog = None
_lock = threading.Lock()


def get_catalog():
    global _catalog
    with _lock:
        if _catalog is None:
            _catalog = Catalog()
        return _catalog
