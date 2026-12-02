"""Refresh the small WDS, GCVS, AAVSO VSP, and IAU/USGS observing samples."""
import csv
import json
import re
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parents[1] / "data" / "specialty_catalog.json"
VIZIER = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"


def catalog(table, field, designation, columns):
    for host in (VIZIER, "https://vizier.u-strasbg.fr/viz-bin/asu-tsv",
                 "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"):
        response = requests.get(host, params={"-source": table, field: designation,
                                "-out": ",".join(columns), "-out.max": "100"}, timeout=15)
        lines = [line for line in response.text.splitlines() if line and not line.startswith("#")]
        if lines and lines[0].startswith(columns[0] + "\t"):
            rows = list(csv.DictReader([lines[0], *lines[3:]], delimiter="\t"))
            if rows:
                return [{k: v.strip() for k, v in row.items()} for row in rows]
    raise ValueError("VizieR returned no records for " + designation)


def angle(raw, hours=False):
    a, m, s = map(float, raw.replace(":", " ").split())
    return (-1 if raw.startswith("-") else 1) * (abs(a) + m / 60 + s / 3600) * (15 if hours else 1)


def build():
    result = {"sources": {"double": "USNO Washington Double Star Catalog via VizieR B/wds/wds",
                          "variable": "GCVS 5.1 via VizieR B/gcvs/gcvs_cat · AAVSO VSP comparison sequence",
                          "moon": "IAU/USGS Gazetteer of Planetary Nomenclature"},
              "double": [], "variable": [], "moon": []}
    for name, wds in (("辇道增七 Albireo", "19307+2758"), ("开阳 Mizar", "13239+5456"),
                      ("东上相 Porrima", "12417-0127")):
        cols = "WDS Disc Comp Obs2 pa2 sep2 mag1 mag2 RAJ2000 DEJ2000".split()
        rows = catalog("B/wds/wds", "WDS", wds, cols)
        row = next(r for r in rows if r["Comp"] == "AB" and float(r["sep2"]) > 0)
        result["double"].append(dict(name=name, wds=wds, pair=row["Disc"] + " AB",
                                     epoch=int(row["Obs2"]), pa=int(row["pa2"]), sep=float(row["sep2"]),
                                     mags=[float(row["mag1"]), float(row["mag2"])],
                                     ra=angle(row["RAJ2000"], True), dec=angle(row["DEJ2000"])))
    for name in ("RR Lyr", "U Cep", "T Cep"):
        cols = "GCVS VarType Period Epoch RAJ2000 DEJ2000".split()
        row = catalog("B/gcvs/gcvs_cat", "GCVS", name, cols)[0]
        response = requests.get("https://app.aavso.org/vsp/api/chart/", params=dict(
            star=name, fov=120, maglimit=13, format="json"), timeout=25)
        response.raise_for_status()
        vsp = response.json()
        comparison = []
        for star in vsp["photometry"]:
            band = next((b for b in star["bands"] if b["band"] == "V" and b["mag"] is not None), None)
            if band:
                comparison.append(dict(id=star["auid"], ra=angle(star["ra"], True), dec=angle(star["dec"]),
                                       v=band["mag"], label=star["label"]))
        result["variable"].append(dict(name=name, type=row["VarType"], period=float(row["Period"]),
                                       ra=angle(vsp["ra"], True), dec=angle(vsp["dec"]),
                                       fov=vsp["fov"], chart=vsp["chartid"], comparison=comparison))
    for name, id_ in (("第谷 Tycho",6163), ("哥白尼 Copernicus",1296),
                      ("柏拉图 Plato",4757), ("阿里斯塔克 Aristarchus",380)):
        response = requests.get(f"https://planetarynames.wr.usgs.gov/Feature/{id_}", timeout=20)
        response.raise_for_status()
        def number(label):
            return float(re.search(label + r"</th>\s*<td>\s*(-?[0-9.]+)", response.text)[1])
        result["moon"].append(dict(name=name, id=id_, lat=number("Center Latitude"),
                                   lon=number("Center Longitude"), diameter=number("Diameter")))
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    build()
