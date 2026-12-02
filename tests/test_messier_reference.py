"""Messier cross-identifications from OpenNGC 4e2398a2 and its addendum.

The M102 identification follows NASA's Hubble Messier Catalog (NGC 5866).
"""
import json
from pathlib import Path

import pytest

from app.api.observing_catalog import get_catalog


# Primary object for each M number, in catalog order. Independent of the builder.
PRIMARY = """
NGC1952 NGC7089 NGC5272 NGC6121 NGC5904 NGC6405 NGC6475 NGC6523 NGC6333 NGC6254
NGC6705 NGC6218 NGC6205 NGC6402 NGC7078 NGC6611 NGC6618 NGC6613 NGC6273 NGC6514
NGC6531 NGC6656 NGC6494 IC4715 IC4725 NGC6694 NGC6853 NGC6626 NGC6913 NGC7099
NGC0224 NGC0221 NGC0598 NGC1039 NGC2168 NGC1960 NGC2099 NGC1912 NGC7092 M040
NGC2287 NGC1976 NGC1982 NGC2632 Mel022 NGC2437 NGC2422 NGC2548 NGC4472 NGC2323
NGC5194 NGC7654 NGC5024 NGC6715 NGC6809 NGC6779 NGC6720 NGC4579 NGC4621 NGC4649
NGC4303 NGC6266 NGC5055 NGC4826 NGC3623 NGC3627 NGC2682 NGC4590 NGC6637 NGC6681
NGC6838 NGC6981 NGC6994 NGC0628 NGC6864 NGC0650 NGC1068 NGC2068 NGC1904 NGC6093
NGC3031 NGC3034 NGC5236 NGC4374 NGC4382 NGC4406 NGC4486 NGC4501 NGC4552 NGC4569
NGC4548 NGC6341 NGC2447 NGC4736 NGC3351 NGC3368 NGC3587 NGC4192 NGC4254 NGC4321
NGC5457 NGC5866 NGC0581 NGC4594 NGC3379 NGC4258 NGC6171 NGC3556 NGC3992 NGC0205
""".split()


def test_all_messier_objects_resolve_uniquely_from_both_designations():
    catalog = get_catalog()
    assert len(PRIMARY) == 110
    for number, primary in enumerate(PRIMARY, 1):
        rows = catalog.search(f"M {number}")
        assert [r["id"] for r in rows] == [f"M{number:03d}"], number
        assert rows == catalog.search(primary), primary


@pytest.mark.parametrize("alias,expected,ra,dec", [
    ("Crab Nebula", "M001", 83.63321, 22.01447),
    ("Small Sgr Star Cloud", "M024", 274.23383, -18.51456),
    ("IC 4725", "M025", 277.94488, -19.11494),
    ("WNC 4", "M040", 185.56708, 58.08444),
    ("Melotte 22", "M045", 56.86917, 24.10528),
    ("Pleiades", "M045", 56.86917, 24.10528),
    ("NGC5866", "M102", 226.62292, 55.76322),
])
def test_finder_targets_match_reference_directions(alias, expected, ra, dec):
    row, = get_catalog().search(alias)
    assert row["id"] == expected
    assert row["ra_deg"] == pytest.approx(ra, abs=0.00002)
    assert row["dec_deg"] == pytest.approx(dec, abs=0.00002)


def test_catalog_retains_independent_objects_and_physical_classes():
    path = Path(__file__).resolve().parents[1] / "data" / "dso_catalog.json"
    entries = json.loads(path.read_bytes())
    rows = {r["id"]:r for r in entries}
    assert len(rows) == len(entries)
    assert {k for k in rows if k.startswith("M")} == {f"M{i:03d}" for i in range(1, 111)}
    assert rows["NGC1954"]["type"] == rows["NGC4725"]["type"] == "星系"
    assert rows["NGC1432"]["cat"] == "nebula" and rows["NGC6603"]["type"] == "疏散星团"
    assert rows["M002"]["type"] == "球状星团" and rows["M002"]["cat"] == "cluster"
    assert rows["M024"]["type"] == "银河恒星云" and rows["M040"]["type"] == "光学双星"
    assert rows["M025"]["dist_ly"] == 2000
    assert rows["IC0418"]["dist_ly"] == rows["IC1276"]["dist_ly"] == 0
    assert "争议" in rows["M102"]["desc"] and rows["M101"]["ra"] != rows["M102"]["ra"]
