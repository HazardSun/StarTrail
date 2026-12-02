from datetime import timedelta, timezone
from threading import Event

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from app.api.alpaca_mount import AlpacaMount, MountError
from app.api.astronomy_api import SkyCalculator
from app.api.observing_catalog import coordinates
from app.api.observing_image import open_solved_image
from app.views.equipment_view import EquipmentView


def test_swapped_celestial_axes_keep_detector_pixels(tmp_path):
    from astropy.io import fits
    from astropy.wcs import WCS

    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["DEC--TAN", "RA---TAN"]
    wcs.wcs.crval = [25, 111]
    wcs.wcs.crpix = [55.5, 175.5]
    wcs.wcs.cdelt = [.05, -.04]
    path = tmp_path / "lat-first.fits"
    fits.writeto(path, np.zeros((350, 110)), wcs.to_header())
    image = open_solved_image(path)
    assert image.center == pytest.approx((111, 25))
    assert image.sky_at(.5, .5) == pytest.approx((111, 25))
    assert image.marks([("中心", 111, 25)])[0][1:] == pytest.approx((54.5, 174.5))


def test_invalid_wcs_click_preserves_target_and_camera_stop_clears_raw_frame(tmp_path):
    from astropy.io import fits
    from astropy.wcs import WCS
    from PySide6.QtGui import QPixmap

    app = QApplication.instance() or QApplication([])
    wcs = WCS(naxis=2)
    wcs.wcs.ctype = ["RA---SIN", "DEC--SIN"]
    wcs.wcs.crval = [150, 25]
    wcs.wcs.crpix = [50.5, 50.5]
    wcs.wcs.cdelt = [-2, 2]
    path = tmp_path / "projection-edge.fits"
    fits.writeto(path, np.ones((100,100)), wcs.to_header())
    view = EquipmentView()
    view.image = open_solved_image(path)
    view.set_target("prior", 150, 25, "moon")
    view._picked(.01,.01)
    assert "有效天区" in view.photo_status.text()
    assert (view.ra.value(), view.dec.value(), view._ephemeris_key) == (150,25,"moon")
    view.image = None
    view._camera = {"stop":Event()}
    view._latest_pixmap = QPixmap(20,20)
    view.canvas.show_frame(view._latest_pixmap)
    view.save_image.setEnabled(True)
    view._stop_camera()
    assert view.canvas.source is None and view._latest_pixmap is None
    assert not view.save_image.isEnabled()
    assert app is not None


def test_driver_state_must_be_explicit_and_shutdown_only_aborts_own_submission(monkeypatch):
    mount = AlpacaMount("http://127.0.0.1")
    calls = []
    def call(method, key):
        calls.append(key)
        return {"connected":True,"altitude":60,"azimuth":90,"slewing":None}.get(key)
    monkeypatch.setattr(mount, "call", call)
    with pytest.raises(MountError, match="运动状态"):
        mount.read()
    token = Event()
    mount.abort(submitted=token)
    assert "abortslew" not in calls
    mount._submitted = token
    mount.abort(submitted=token)
    mount.abort(submitted=token)
    assert calls.count("abortslew") == 1


def test_eclipse_after_moonrise_and_before_moonset():
    # Observed at Felixstowe on 7 September 2025 (OASI expedition):
    # global maximum 18:11 UTC, totality ended 18:52 UTC after moonrise.
    calc = SkyCalculator()
    assert calc._ensure_loaded()
    spring, autumn = calc._compute_lunar_eclipses(2025, timezone.utc, 51.96, 1.35)
    assert spring["local_phase"] == "偏食阶段"
    assert autumn["visible_local"] and autumn["local_phase"] == "全食阶段"
    assert "18:52" in autumn["detail"]


def test_tle_window_is_clipped_on_both_edges(monkeypatch):
    from skyfield.api import EarthSatellite, load

    tle = ("ISS", "1 25544U 98067A   26293.66080995  .00008635  00000+0  16489-3 0  9997",
           "2 25544  51.6316 245.8067 0003741  92.7705 267.3746 15.48388310539818")
    calc = SkyCalculator()
    monkeypatch.setattr(calc,"_fetch_tle",lambda:{25544:tle})
    ts = load.timescale()
    epoch = EarthSatellite(*tle[1:], tle[0], ts).epoch.utc_datetime()
    bounds = []
    def empty(self, observer, t0, t1, altitude_degrees):
        bounds.append((t0.utc_datetime(),t1.utc_datetime()))
        return [], []
    monkeypatch.setattr(EarthSatellite,"find_events",empty)
    calc.predict_satellite_passes(25544, epoch - timedelta(days=14,minutes=30))
    calc.predict_satellite_passes(25544, epoch + timedelta(days=13,hours=23))
    assert len(bounds) == 2
    assert abs((bounds[0][0] - epoch + timedelta(days=14)).total_seconds()) < .001
    assert abs((bounds[1][1] - epoch - timedelta(days=14)).total_seconds()) < .001


def test_invalid_sexagesimal_signs_do_not_resolve_to_real_targets():
    assert coordinates("++14:10:10, --38:00:00") is None
    assert coordinates("14:10:-05, +38:00:00") is None
    assert coordinates("14:10:10.5, -38:00:00")["dec_deg"] == -38


def test_chinese_names_and_aliases_resolve_to_the_catalogued_hip():
    from app.api.observing_catalog import get_catalog

    catalog = get_catalog()
    for name, hip in (("毕宿五",21421), ("大角星",69673), ("尾宿八",85927),
                      ("心宿二",80763), ("氐宿三",76333), ("牛郎星",97649), ("河鼓二",97649),
                      ("天津九",102488), ("轸宿一",59803), ("王良一",746), ("火鸟六",2081),
                      ("参宿六",27366), ("觜宿三",26366), ("北斗一",54061), ("织女一",91262)):
        assert [r["id"] for r in catalog.search(name) if r["type"] == "恒星"] == [f"HIP {hip}"]
    assert catalog.search("Albireo B")[0]["id"] == "HIP 95951"
    assert {r["id"] for r in catalog.search("天枢")} == {"HIP 54061","HIP 62572"}


def test_ar_match_rejects_descriptors_collapsed_onto_one_pixel():
    import cv2
    from types import SimpleNamespace
    from app.api.observing_image import ReferenceMatcher

    ref = np.float32([(x, y) for y in range(40, 430, 55) for x in range(40, 620, 55)])
    # Unique descriptors but all 88 frame positions land inside a single seeing disk.
    frame = ref * .002 + 100
    reference_keys = [cv2.KeyPoint(float(x), float(y), 3) for x, y in ref]
    frame_keys = [cv2.KeyPoint(float(x), float(y), 3) for x, y in frame]
    desc = np.random.default_rng(17).integers(0,256,(len(ref),32),np.uint8)
    pixels = np.zeros((480,640),np.uint8)
    matcher = ReferenceMatcher(SimpleNamespace(pixels=pixels))
    assert matcher._solve(reference_keys, desc, frame_keys, desc, 0, pixels.size) is None
