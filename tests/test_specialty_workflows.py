import csv
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog
from skyfield.api import EarthSatellite, load, wgs84

from app.api import minor_ephemeris, specialty
from app.api.astronomy_api import SkyCalculator, sky
from app.config import config
from app.views.specialty_view import SpecialtyView, lunar_disk
from app.core import background_worker


WHEN = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


def local_sky(monkeypatch):
    s = SkyCalculator()
    monkeypatch.setattr(s, "_locate_eph_path", lambda: str(ROOT / "de421.bsp"))
    monkeypatch.setattr(config, "latitude", 51.4779)
    monkeypatch.setattr(config, "longitude", 0)
    return s


def test_five_bodies_against_independent_off_grid_horizons_observer_ephemeris(monkeypatch):
    # Independent JPL Horizons OBSERVER quantity 1,4,9 at Greenwich, UT noon.
    # The bundled table only has geocentre midnight samples.
    reference = {
        "1;": (116.179016603,25.360040832,312.899724636,0.241997311,7.807),
        "4;": (15.250266480,-4.216812339,56.100695320,-28.697332680,7.174),
        "DES=1P;CAP;NOFRAG;": (124.957445518,2.569553439,293.357152926,-14.486294936,25.549),
        "DES=2P;CAP;NOFRAG;": (342.976391629,9.041941372,75.835643057,0.532115977,16.482),
        "DES=67P;CAP;NOFRAG;": (267.012831298,-26.110618932,157.426496599,9.356737868,21.200),
    }
    s = local_sky(monkeypatch)
    actual = {r["horizons"]:r for r in s.get_minor_bodies(WHEN)}
    assert len(actual) == 15
    assert sum(r["type"] == "comet" for r in actual.values()) == 3
    for key, (ra,dec,az,alt,mag) in reference.items():
        r = actual[key]
        assert r["ra"]*15 == pytest.approx(ra, abs=1/3600)
        assert r["dec"] == pytest.approx(dec, abs=1/3600)
        assert r["azimuth"] == pytest.approx(az, abs=4/3600)
        assert r["altitude"] == pytest.approx(alt, abs=4/3600)
        assert r["mag"] == pytest.approx(mag, abs=.015)
    assert not s.get_minor_bodies(WHEN.replace(year=2032))


def test_snapshot_update_is_atomic_and_missing_magnitudes_remain_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(minor_ephemeris.settings, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(minor_ephemeris, "COMMANDS", ("1;",))
    start = date(2032,1,1)
    jd = start.toordinal()+1721424.5
    rows = [[jd+i,"","",ra,0,"n.a.","",2.] for i,ra in enumerate((359,1))]
    monkeypatch.setattr(minor_ephemeris, "horizon_rows", lambda *args:rows)
    path = minor_ephemeris.download_snapshot(start,start+timedelta(days=1))
    vector, mag = minor_ephemeris.at_time(datetime(2032,1,1,12,tzinfo=timezone.utc))["1;"]
    assert vector[0] > 1.9 and abs(vector[1]) < 1e-9 and mag is None
    before = path.read_bytes()
    rows.pop()
    with pytest.raises(ValueError, match="不完整"):
        minor_ephemeris.download_snapshot(start,start+timedelta(days=1))
    assert path.read_bytes() == before


def test_lunar_frame_planet_diameters_and_jovian_observation(monkeypatch):
    s = local_sky(monkeypatch)
    monkeypatch.setattr(specialty, "sky", s)
    data = specialty.terrain(WHEN)
    assert len(data[3]) == 4 and -1.6 < data[1] < -1.4 and 11 < data[2] < 11.3
    assert all(-90 <= sun <= 90 and -90 <= earth <= 90 for _,sun,earth,_ in data[3])
    app = QApplication.instance() or QApplication([])
    assert app and not lunar_disk(data).isNull()
    planets = {r["name"]:r for r in s.get_planet_positions(WHEN)}
    assert 37 < planets["木星"]["diameter_arcsec"] < 40
    assert not planets["金星"]["magnitude_approx"]
    assert planets["金星"]["magnitude"] < -4.6
    events = specialty.jupiter_day(WHEN.date())
    assert ["501","u",450,520] in events and ["501","O",585,665] in events
    assert specialty.jupiter_day(date(2040,1,1)) is None


def test_online_jupiter_distinguishes_quiet_day_from_missing_and_keeps_good_cache(tmp_path,monkeypatch):
    day = date(2040,1,1)
    monkeypatch.setattr(specialty.settings, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(specialty, "fetch_jupiter", lambda *_:{day.isoformat():[]})
    assert specialty.jupiter_day(day,True) == []
    def offline(*_):
        raise OSError("offline")
    monkeypatch.setattr(specialty,"fetch_jupiter",offline)
    with pytest.raises(OSError):
        specialty.jupiter_day(day,True)
    assert specialty.jupiter_day(day) == []


def test_tle_freshness_and_optical_pass_definition(monkeypatch):
    s = local_sky(monkeypatch)
    tle=("ISS","1 25544U 98067A   26293.66080995  .00008635  00000+0  16489-3 0  9997",
         "2 25544  51.6326  39.1774 0006750 287.9320  72.0932 15.48959761591200")
    monkeypatch.setattr(s,"_fetch_tle",lambda:{25544:tle})
    monkeypatch.setattr(config,"utc_offset_minutes",0)
    assert not s.predict_satellite_passes(25544,WHEN)
    start = WHEN.replace(month=10,day=21,hour=0)
    passes = s.predict_satellite_passes(25544,start)
    assert passes and all(type(p["optical_candidate"]) is bool for p in passes)
    # Compare the actual sky at 1 minute intervals within each rounded pass.
    sat = EarthSatellite(tle[1],tle[2],tle[0],s._ts)
    site = wgs84.latlon(config.latitude,config.longitude)
    for event in passes:
        rise=datetime.fromisoformat(event["date"]+"T"+event["start"]).replace(tzinfo=timezone.utc)
        instants=[rise+timedelta(minutes=i) for i in range(1,math.ceil(event["duration_min"]))]
        if not instants:
            continue
        t=s._ts.from_datetimes(instants)
        possible=sat.at(t).is_sunlit(s._eph) & ((s._earth+site).at(t).observe(s._eph["sun"]).apparent().altaz()[0].degrees < -6)
        if possible.any():
            assert event["optical_candidate"]


def test_specialty_target_actions_and_comparison_csv(tmp_path,monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(background_worker,"run_in_background",lambda *a,**k:None)
    widget = SpecialtyView()
    assert widget.tabs.count() == 6 and set(widget.pages) == {0}
    assert widget.tabs.widget(3).widget() is None
    captured = []
    widget.target_requested.connect(captured.append)
    widget.tabs.setCurrentIndex(2)
    widget._send_target(False)
    assert "WDS" in captured[-1]["id"] and "位置角" in widget.texts[2].text()
    widget.tabs.setCurrentIndex(3)
    chart = widget.chart
    assert set(widget.pages) == {0, 2, 3}
    widget.variable.setCurrentIndex(1)
    widget._send_target(True)
    assert captured[-1]["id"] == "GCVS U Cep" and 0 < captured[-1]["ra_deg"] < 360
    assert widget.faint.count() > 2
    widget.bright.setCurrentIndex(2)
    widget.faint.setCurrentIndex(0)
    assert not widget.save_button.isEnabled()
    widget.faint.setCurrentIndex(widget.faint.count()-1)
    widget.refresh()
    assert widget.bright.currentIndex()==2 and widget.save_button.isEnabled()
    dest=tmp_path / "sample.csv"
    monkeypatch.setattr(QFileDialog,"getSaveFileName",lambda *a:(str(dest),"csv"))
    widget.save_button.click()
    row=next(csv.DictReader(dest.read_text(encoding="utf-8-sig").splitlines()))
    assert row["target"]=="U Cep" and row["vsp_chart"] and row["method"]=="visual" and row["bright_auid"]
    assert float(row["bright_v"]) < float(row["visual_mag"]) < float(row["faint_v"])
    widget.tabs.setCurrentIndex(0)
    widget.tabs.setCurrentIndex(3)
    assert widget.chart is chart and widget.bright.currentIndex() == 2
    widget.close()


def test_minor_catalog_coverage_multiple_sites_and_moving_plan(monkeypatch):
    from app.api.observing_catalog import get_catalog, target_position
    from app.api.observing_plan import plan_night
    from app.api.observing_sites import ObservingSite
    s = local_sky(monkeypatch)
    from app.api import astronomy_api
    monkeypatch.setattr(astronomy_api, "sky", s)
    catalog = get_catalog()
    movers = [r for r in catalog.rows if (r.get("ephemeris_key") or "").startswith("horizons:")]
    assert len(movers) == 15
    target = catalog.search("Ceres")[0]
    assert target == catalog.search("谷神星")[0] == catalog.search("(1)")[0]
    assert catalog.search("67P")[0]["type"] == "彗星"
    start = target_position(target, WHEN)
    later = target_position(target, WHEN+timedelta(days=7))
    assert start and later and abs(start[1]-later[1]) > .3
    fixed = dict(target, ephemeris_key=None, ra_deg=start[0], dec_deg=start[1])
    sites = [ObservingSite("Greenwich", 51.4779, 0, 0, "UTC+00:00"),
             ObservingSite("Sydney", -33.86, 151.20, 0, "UTC+11:00")]
    heights = []
    for site in sites:
        moving, static = plan_night(site, WHEN.date()+timedelta(days=7), [target,fixed], [], calculator=s)
        assert moving.transit and moving.moon_min is not None
        assert max(abs(a-b) for a,b in zip(moving.altitude,static.altitude)) > .3
        heights.append(moving.altitude[0])
    assert abs(heights[0]-heights[1]) > 30
    missing, good = plan_night(sites[0], date(2034,1,1), [target,fixed], [], calculator=s)
    assert not any(missing.geometric) and all(math.isnan(a) for a in missing.altitude)
    assert any("星历" in reason for reason in missing.reasons) and any(good.geometric)
    boundary = plan_night(sites[0], date(2028,12,31), [target], [], calculator=s)[0]
    assert any(map(math.isnan,boundary.altitude)) and any(map(math.isfinite,boundary.altitude))


def test_specialty_buttons_deliver_targets_to_workbench_at_narrow_width(monkeypatch, tmp_path):
    from app.main_window import MainWindow
    from app.views import observing_view
    from app.api.observing_journal import Journal
    from PySide6.QtWidgets import QPushButton, QScrollArea
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(observing_view,"Journal",lambda:Journal(tmp_path/"targets.db"))
    window = MainWindow()
    for tab, prefix in ((2,"WDS "), (3,"GCVS "), (4,"minor:")):
        window.nav_buttons["specialty"].click()
        view = window.stacked.currentWidget()
        view.resize(380,340)
        view.tabs.setCurrentIndex(tab)
        page = view.tabs.currentWidget()
        assert isinstance(page, QScrollArea) and page.widgetResizable()
        button = next(b for b in page.findChildren(QPushButton) if b.text() == "加入观测工作台")
        button.click()
        workbench = window.stacked.currentWidget()
        assert isinstance(workbench, observing_view.ObservingView)
        rows = workbench.journal.targets(workbench.sessions.currentData())
        assert any(r["id"].startswith(prefix) for r in rows)
    assert any(r.get("ephemeris_key") == "horizons:1;" for r in workbench.planner.targets)
    window.close()
