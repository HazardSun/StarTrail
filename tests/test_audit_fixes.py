# -*- coding: utf-8 -*-
"""Regression tests covering all fixes from the v1.5.1 audit."""
import gzip
import json
import math
import os
import sqlite3
import sys
import threading
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
import requests

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QHideEvent, QImage, QMouseEvent, QPaintEvent, QPainter, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget  # noqa: E402

from app.config import config  # noqa: E402


@pytest.fixture
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def restore_config():
    snap = (
        config.mode,
        config.latitude,
        config.longitude,
        config.city_name,
        config.utc_offset_minutes,
        config.light_pollution,
        config.device_index,
        dict(config.pro_settings),
        dict(config.api_keys),
    )
    try:
        yield
    finally:
        (
            config.mode,
            config.latitude,
            config.longitude,
            config.city_name,
            config.utc_offset_minutes,
            config.light_pollution,
            config.device_index,
            pro,
            keys,
        ) = snap
        config.pro_settings.clear()
        config.pro_settings.update(pro)
        config.api_keys.clear()
        config.api_keys.update(keys)


# =====================================================================
# Step 1: Chart, Projection & OpenGL Renderer
# =====================================================================

def test_circular_projection_east_left_west_right_and_pano():
    from app.widgets import sky_lines, sky_projection as sp

    cx, cy, r = 500.0, 400.0, 200.0
    for key in sp.CIRCULAR_KEYS:
        east = sp.project(key, 0.0, 90.0, cx, cy, r)
        west = sp.project(key, 0.0, 270.0, cx, cy, r)
        assert east.x() < cx and math.isclose(east.x(), cx - r, abs_tol=1e-6)
        assert west.x() > cx and math.isclose(west.x(), cx + r, abs_tol=1e-6)
        back_e = sp.unproject(key, east.x(), east.y(), cx, cy, r)
        back_w = sp.unproject(key, west.x(), west.y(), cx, cy, r)
        assert back_e is not None and math.isclose(back_e["azimuth"], 90.0, abs_tol=1e-4)
        assert back_w is not None and math.isclose(back_w["azimuth"], 270.0, abs_tol=1e-4)
        vecs = sky_lines.horizontal_vectors([0.0, 0.0], [90.0, 270.0])
        mx, my, valid = sky_lines.project_map(vecs, key, cx, cy, r, 30.0, 180.0)
        assert bool(valid[0]) and bool(valid[1])
        assert mx[0] == pytest.approx(east.x(), abs=1e-6)
        assert mx[1] == pytest.approx(west.x(), abs=1e-6)

    pano_east = sp.project("pano", 0.0, 90.0, cx, cy, r)
    assert pano_east.x() == pytest.approx(cx + r / 2.0, abs=1e-6)
    assert sp.unproject("pano", cx, cy - r * 0.6, cx, cy, r) is None
    pano_mid = sp.unproject("pano", cx, cy, cx, cy, r)
    assert pano_mid is not None
    assert pano_mid["altitude"] == pytest.approx(45.0, abs=1e-6)


def test_drag_dome_zenith_singularity_stays_smooth():
    from app.widgets import sky_projection as sp

    cx, cy, focal = 450.0, 350.0, 300.0
    anchor = {"altitude": 89.8, "azimuth": 10.0}
    start = QPointF(cx, cy)
    end = QPointF(cx + 120.0, cy + 5.0)
    pitch, az = sp.drag_dome(anchor, 89.9, 10.0, start, end, cx, cy, focal)
    assert math.isfinite(pitch) and -90.0 <= pitch <= 90.0
    assert math.isfinite(az) and 0.0 <= az < 360.0
    assert abs(((az - 10.0 + 180.0) % 360.0) - 180.0) < 40.0


def test_gl_hybrid_chart_handedness_fov_drag_lst_sats_and_retire(qt_app, restore_config, monkeypatch):
    from app.widgets.gl_hybrid_chart import GLHybridChart
    from app.widgets.gl_shaders import SKYBOX_FRAGMENT_SHADER

    chart = GLHybridChart()
    try:
        chart.resize(900, 700)
        chart.guide_goto(30.0, 180.0)
        chart._setup_view(900, 700)
        p_east = chart._w2s(30.0, 150.0, 900, 700)
        p_west = chart._w2s(30.0, 210.0, 900, 700)
        assert p_east is not None and p_west is not None
        assert p_east.x() < 450.0
        assert p_west.x() > 450.0

        chart.set_camera_fov({"fov_h_deg": 10.0, "fov_v_deg": 7.0, "show": True, "circular": False})
        chart._fov_center = QPointF(25.0, -15.0)
        assert chart._fov_rect(900, 700) == chart._sensor_path(900, 700).boundingRect()

        # Drag >5px and return to start should not toggle selection.
        star = {"name": "Sirius", "type": "star", "sx": 450.0, "sy": 350.0, "altitude": 30.0, "azimuth": 180.0}
        chart._hit_stars = [star]
        chart._press = QPointF(450.0, 350.0)
        chart._pan_moved = False
        chart._pan_sx = chart._rot_z
        chart._pan_sy = chart._rot_x
        move1 = QMouseEvent(QEvent.Type.MouseMove, QPointF(470.0, 350.0), QPointF(470.0, 350.0),
                            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        chart.mouseMoveEvent(move1)
        assert chart._pan_moved is True
        rel = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(450.0, 350.0), QPointF(450.0, 350.0),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        chart.mouseReleaseEvent(rel)
        assert chart._selected_obj is None

        # Snapshot LST tracking
        chart._scene_observed_at = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
        chart._scene_longitude = 120.0
        lst1 = chart._approx_lst()
        chart._scene_longitude = 0.0
        lst2 = chart._approx_lst()
        assert abs(((lst1 - lst2) % 24.0) - 8.0) < 1e-4

        # Satellites hidden in beginner mode
        config.mode = "beginner"
        chart._satellites = [{"name": "ISS", "altitude": 45.0, "azimuth": 180.0, "mag": 0.0}]
        chart._hit_sats.clear()
        img = QImage(900, 700, QImage.Format.Format_ARGB32)
        painter = QPainter(img)
        try:
            chart._ov_sats(painter, 900, 700)
        finally:
            painter.end()
        assert chart._hit_sats == []

        called = []
        monkeypatch.setattr(chart, "_release_gl", lambda **kw: called.append(kw))
        chart.retire()
        assert len(called) == 1
    finally:
        chart.deleteLater()

    assert "uSunDir" in SKYBOX_FRAGMENT_SHADER
    assert "clamp(" in SKYBOX_FRAGMENT_SHADER
    assert "c001" in SKYBOX_FRAGMENT_SHADER
    assert "smoothstep(-16.0, -6.0, uSunAltitude)" in SKYBOX_FRAGMENT_SHADER


def test_star_chart_zoom_fov_close_button_mag0_dso_sim_and_zero_paint(qt_app, restore_config):
    from app.widgets.star_chart import StarChart

    chart = StarChart()
    try:
        chart.resize(800, 600)
        chart.set_projection("zenith")
        chart._view_scale = 1.0
        chart._view_offset = QPointF(40.0, -20.0)
        we = QWheelEvent(
            QPointF(400, 300), QPointF(400, 300), QPointF(0, 0).toPoint(), QPointF(0, 120).toPoint(),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False
        )
        chart.wheelEvent(we)
        assert chart._view_offset.x() == pytest.approx(40.0 * chart._view_scale, abs=1e-4)
        assert chart._view_offset.y() == pytest.approx(-20.0 * chart._view_scale, abs=1e-4)

        chart.set_camera_fov({"fov_h_deg": 5.0, "fov_v_deg": 4.0, "circular": False})
        assert chart._get_fov_rect() is not None

        # Info panel close button clears _selected_obj
        chart._selected_obj = {"name": "M31", "type": "dso", "altitude": 45.0, "azimuth": 180.0}
        img = QImage(800, 600, QImage.Format.Format_ARGB32)
        p = QPainter(img)
        try:
            chart._draw_info_panel(p, 400, 300, 200)
        finally:
            p.end()
        assert not chart._info_close_rect.isEmpty()
        center = chart._info_close_rect.center()
        chart.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, center, center,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        ))
        chart._is_panning = False
        chart.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, center, center,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier
        ))
        assert chart._selected_obj is None

        # Hover info includes mag == 0.0
        drawn_texts = []
        chart._hovered_obj = {"name": "Vega", "type": "star", "mag": 0.0, "altitude": 50.0, "azimuth": 90.0, "sx": 100, "sy": 100}
        img2 = QImage(800, 600, QImage.Format.Format_ARGB32)
        p2 = QPainter(img2)
        orig_draw_text = p2.drawText
        try:
            class _CapturePainter(QPainter):
                def drawText(self, *args, **kwargs):
                    if len(args) >= 3 and isinstance(args[2], str):
                        drawn_texts.append(args[2])
                    return super().drawText(*args, **kwargs)
            p2.end()
            cp = _CapturePainter(img2)
            try:
                chart._draw_hover_info(cp)
            finally:
                cp.end()
        finally:
            if p2.isActive():
                p2.end()
        assert any("0.0" in t for t in drawn_texts)

        # "other" DSO visibility
        config.mode = "professional"
        config.pro_settings["show_dso"] = True
        config.pro_settings["dso_max_mag"] = 99
        config.pro_settings["dso_min_alt"] = 0
        chart._show_dso = True
        chart._show_dso_nebula = False
        chart._show_dso_cluster = False
        chart._show_dso_galaxy = False
        assert chart.dso_matches_filters({"type": "Other", "mag": 5.0}, {"altitude": 30.0}) is False
        chart._show_dso_galaxy = True
        assert chart.dso_matches_filters({"type": "Other", "mag": 5.0}, {"altitude": 30.0}) is True

        # current_time() re-localizes when utc_offset_minutes changes
        config.utc_offset_minutes = 480
        chart.set_simulation_time(datetime(2026, 6, 1, 12, 0, 0))
        config.utc_offset_minutes = 0
        assert chart.current_time().hour == 4

        # Zero-sized paint does not raise
        chart.resize(0, 0)
        chart.paintEvent(QPaintEvent(QRect(0, 0, 0, 0)))
    finally:
        chart.deleteLater()


# =====================================================================
# Step 2: Network, Proxy, External APIs, ADS-B, Weather, Glow, NPU, Monitor
# =====================================================================

def test_proxy_normalization_merge_and_fallback_latency(monkeypatch):
    from app.api import client

    assert client._ensure_proxy_scheme("socks://127.0.0.1:7891", "http") == "socks5h://127.0.0.1:7891"
    p = {}
    client._merge_proxy_string(p, "http=127.0.0.1:7890;https=127.0.0.1:7890;socks=127.0.0.1:7891")
    assert p == {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    p2 = {}
    client._merge_proxy_string(p2, "socks=127.0.0.1:7891")
    assert p2 == {"http": "socks5h://127.0.0.1:7891", "https": "socks5h://127.0.0.1:7891"}

    latencies = []
    monkeypatch.setattr(client, "_report_latency", latencies.append)

    class DeadProxySess:
        proxies = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
        def get(self, *a, **kw):
            raise requests.exceptions.ConnectionError("proxy down")
        def post(self, *a, **kw):
            raise requests.exceptions.ConnectionError("proxy down")

    ok_resp = Mock(status_code=200)
    ok_resp.json.return_value = {"ok": True}

    class DirectSess:
        proxies = {}
        def get(self, *a, **kw):
            return ok_resp
        def post(self, *a, **kw):
            return ok_resp

    monkeypatch.setattr(client, "get_session", lambda: DeadProxySess())
    monkeypatch.setattr(client, "get_direct_session", lambda: DirectSess())
    res_get = client._request_get("https://example.com/a", None, 5, None, None)
    res_post = client.post_json("https://example.com/b", {"x": 1}, timeout=5)
    assert res_get == {"ok": True}
    assert res_post == {"ok": True}
    assert all(x >= 0 for x in latencies) and len(latencies) == 2

    # get_with_fallback falls back on ValueError when dict proxies are configured
    class BadSchemeSess:
        proxies = {"http": "socks://127.0.0.1:7891"}
        def get(self, *a, **kw):
            raise ValueError("Unable to determine SOCKS version")

    monkeypatch.setattr(client, "get_session", lambda: BadSchemeSess())
    assert client.get_with_fallback("https://example.com/c") is ok_resp

    # Mock session with non-dict proxies attribute must NOT fall back to get_direct_session
    mock_sess = Mock()
    mock_sess.get.side_effect = requests.exceptions.ConnectionError("no network")
    direct_called = []
    monkeypatch.setattr(client, "get_direct_session", lambda: direct_called.append(True) or DirectSess())
    with pytest.raises(requests.exceptions.ConnectionError):
        client.get_with_fallback("https://example.com/d", session=mock_sess)
    assert direct_called == []


def test_wiki_camera_adsb_flight_links_weather_glow_npu_monitor(monkeypatch, restore_config):
    from app.api import adsb_api, flight_links, glow_forecast, live_sky_camera, npu_enhancer, system_monitor, weather_api, wiki_api
    from app.widgets.body_detail_panel import BodyDetailPanel, aircraft_detail_rows

    assert wiki_api._summary_url("en", "C/2020 F3").endswith("/C%2F2020_F3")
    assert wiki_api._build_ok({"type": "disambiguation", "extract": "Multiple meanings"}, "en", "Bar") is None

    # Monochrome camera frame support
    import cv2
    state = {"lock": threading.Lock(), "stop": threading.Event(), "target": []}
    class MonoCam:
        def isOpened(self):
            return True
        def read(self):
            state["stop"].set()
            return True, np.full((60, 80), 128, dtype=np.uint8)
        def release(self):
            pass
    monkeypatch.setattr(cv2, "VideoCapture", lambda idx: MonoCam())
    live_sky_camera.capture_camera(0, None, state)
    assert state["latest"][0] is not None and state["latest"][0].shape == (60, 80, 3)

    # ADS-B & FlightLinks & BodyDetailPanel
    assert adsb_api.ICAO_TYPE_NAMES["AJ27"] == "中国商飞 ARJ21"
    assert adsb_api._lookup_aircraft("CI123")[0] == "中华航空"
    assert adsb_api._lookup_aircraft("CIX123") == (None, None)
    st = adsb_api._aircraft_from_state(
        ["a1b2c3", "CCA123", "China", None, None, 116.4, 39.9, 10000.0, False, 210.0, None, None],
        adsb_api._geodetic_to_ecef(39.9, 116.4, 0), 39.9, 116.4
    )
    assert st["heading"] is None and st["vert_rate_fpm"] is None

    assert flight_links.ICAO_TO_IATA["JDL"] == "JG"
    assert flight_links.ICAO_TO_IATA["LKE"] == "8L"
    assert flight_links.ICAO_TO_IATA["CBJ"] == "JD"
    assert flight_links.ICAO_TO_IATA["GDC"] == "CN"
    assert flight_links.ICAO_TO_IATA["TTW"] == "IT"
    assert flight_links.ICAO_TO_IATA["SJX"] == "JX"
    assert flight_links.ICAO_TO_IATA["GFA"] == "GF"
    assert flight_links.ICAO_TO_IATA["AHY"] == "J2"
    assert flight_links.ICAO_TO_IATA["TGW"] == "TR"
    for removed in ("GWL", "AZQ", "SLK", "MNA"):
        assert removed not in flight_links.ICAO_TO_IATA

    rows = dict(aircraft_detail_rows({"icao": "abcdef", "registered_owner": "OwnerAir"}))
    assert rows["航空公司"] == "OwnerAir"

    # BodyDetailPanel ZZZZ skip & button restoration
    QApplication.instance() or QApplication([])
    monkeypatch.setattr("app.core.background_worker.run_in_background", lambda *a, **kw: None)
    panel = BodyDetailPanel({"name": "ABCD", "type": "aircraft", "altitude": 25.0, "azimuth": 100.0, "aircraft_type": "ZZZZ"})
    try:
        panel.show()
        assert panel._search_term() == ""
        panel._render({"ok": False})
        assert "搜索" in panel._open_btn.text()
        panel._render({"ok": True, "extract": "desc", "page_url": "https://en.wikipedia.org/wiki/Moon", "lang": "en"})
        assert panel._open_btn.text() == "在维基百科阅读完整条目  ›"
    finally:
        panel.close()
        panel.deleteLater()

    # Weather
    assert weather_api.wind_direction(None) == "北风"
    assert weather_api.wind_direction(-45) == "西北风"
    assert weather_api.wind_direction(405) == "东北风"
    assert weather_api.calc_dew_point(20, 150) == weather_api.calc_dew_point(20, 100)
    _, _, _, bps = weather_api.calc_stargazing_index(
        {"clouds": {"all": 0}, "visibility": 10000, "main": {"temp": 20, "humidity": 150}, "wind": {"speed": 1}}
    )
    assert ("露点差", "--", "0") in bps

    # Glow heavy low cloud precedence
    samples = [
        {"cloud_cover_mid": 0, "cloud_cover_high": 0, "cloud_cover_low": c,
         "visibility": 20000, "precipitation_probability": 0}
        for c in (40, 75, 10, 10)
    ]
    assert glow_forecast._assess(samples)[0] == "低"

    # NPU AsyncEnhancer reset on exception or shutdown
    enh = npu_enhancer.AsyncEnhancer()
    monkeypatch.setattr("app.core.background_worker.run_in_background", Mock(side_effect=RuntimeError("pool dead")))
    monkeypatch.setattr("app.core.shutdown.is_shutting_down", lambda: False)
    with pytest.raises(RuntimeError):
        enh.submit(np.zeros((8, 8, 3), dtype=np.uint8), 1.0, lambda r: None)
    assert enh._in_flight is False

    assert isinstance(system_monitor._VULKAN_LOCK, type(threading.Lock()))
    assert isinstance(system_monitor._GPU_QUERY_TIME, float) and isinstance(system_monitor._VULKAN_QUERY_TIME, float)


# =====================================================================
# Step 3: Astronomy, Ephemeris, Twilight, Alpaca, Observing Backend
# =====================================================================

def test_astronomy_moon_eclipse_events_sun_twilight_sat(restore_config, monkeypatch):
    from app.api import event_engine, twilight
    from app.api.astronomy_api import SkyCalculator, approximate_sun_altitude

    calc = SkyCalculator()
    assert calc._ensure_loaded(), "de421.bsp required for astronomy checks"

    # 2026 Full Moons classified as 满月
    from skyfield import almanac
    t0 = calc._ts.utc(2026, 1, 1)
    t1 = calc._ts.utc(2027, 1, 1)
    times, phases = almanac.find_discrete(t0, t1, almanac.moon_phases(calc._eph))
    full_moons = [ti.utc_datetime() for ti, ph in zip(times, phases) if ph == 2]
    assert len(full_moons) == 13
    for fm in full_moons:
        assert calc.get_moon_phase(fm)["name"] == "满月"

    # Non-consecutive _moon_new_times gap (>35d) falls back instead of bogus interpolation
    c2 = SkyCalculator()
    monkeypatch.setattr(c2, "_ensure_loaded", lambda: False)
    c2._moon_new_times["t"] = [
        datetime(2026, 1, 19, tzinfo=timezone.utc),
        datetime(2026, 4, 17, tzinfo=timezone.utc),
    ]
    res_gap = c2.get_moon_phase(datetime(2026, 3, 1, tzinfo=timezone.utc))
    assert res_gap["approximate"] is True

    # precompute_moon_phases works on fresh instance without prior _ensure_loaded call
    c3 = SkyCalculator()
    assert len(c3.precompute_moon_phases(2026)) >= 24

    # Solar eclipses 2032-05-09 & 1966-05-20 are annular (日环食)
    e2032 = calc._compute_solar_eclipses(2032, timezone.utc, 39.9, 116.4)
    assert any(ev["date"] == "2032-05-09" and "日环食" in ev["title"] for ev in e2032)
    e1966 = calc._compute_solar_eclipses(1966, timezone.utc, 39.9, 116.4)
    assert any(ev["date"] == "1966-05-20" and "日环食" in ev["title"] for ev in e1966)

    # get_all_events includes next year solar terms & precompute_events preserves past months
    dec_now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr("app.api.astronomy_api.site_now", lambda: dec_now)
    calc._dynamic_event_cache = None
    all_ev = calc.get_all_events()
    assert any(e["date"].startswith("2027-01-") and e["type"] == "节气" for e in all_ev)
    calc.precompute_events(days=30)
    dec_all = calc.get_all_events()
    assert any(e["date"].startswith("2026-01-") or e["date"].startswith("2026-02-") for e in dec_all)

    # Pole day 81 guard
    config.latitude = 90.0
    monkeypatch.setattr(calc, "_ensure_loaded", lambda: False)
    sun_pole = calc.get_sun_times(datetime(2026, 3, 22, 12, 0))
    assert sun_pole.get("polar") is True and sun_pole["sunrise"] == "--:--"

    # twilight out-of-range fallback
    bad_calc = SkyCalculator()
    monkeypatch.setattr(bad_calc, "_ensure_loaded", lambda: True)
    bad_calc._ts = types.SimpleNamespace(from_datetime=Mock(side_effect=ValueError("out of range")))
    spans, approx = twilight.dark_intervals(bad_calc, 39.9, 116.4, datetime(2026, 10, 20).date(), timezone.utc)
    assert approx is True and isinstance(spans, list)

    # Pre-1970 satellite passes do not raise OSError
    calc._tle_cache = {25544: ("ISS", "1 25544U 98067A   26293.50000000  .00010000  00000-0  18000-3 0  9991",
                               "2 25544  51.6400 100.0000 0005000  50.0000  30.0000 15.50000000100000")}
    calc._tle_cache_time = 9e18
    assert calc.predict_satellite_passes(25544, datetime(1965, 5, 1, 12, 0, tzinfo=timezone.utc)) == []

    # Conjunction detail wording
    ev_conj = event_engine.compute_planetary_events(from_date=datetime(2026, 1, 1, tzinfo=timezone.utc), days=365)
    conj_rows = [e for e in ev_conj if e["title"].endswith("合日")]
    if conj_rows:
        assert all("黄经相同" in e["detail"] for e in conj_rows)


def test_minor_ephemeris_alpaca_catalog_sites_reminders(tmp_path, restore_config, monkeypatch):
    from app import config as settings
    from app.api import minor_ephemeris, observing_catalog
    from app.api.alpaca_mount import AlpacaMount, MountError
    from app.api.observing_reminders import Reminder, ReminderStore
    from app.api.observing_sites import ObservingSite
    from app.widgets.observing_reminders import ReminderService

    # minor_ephemeris Jan 1 00:00 UTC year-1 fallback
    monkeypatch.setattr(settings, "CONFIG_DIR", tmp_path)
    gz_path = tmp_path / "minor_horizons_2025.json.gz"
    with gzip.open(gz_path, "wt", encoding="utf-8") as f:
        json.dump({
            "start": "2025-12-31", "end": "2026-01-02",
            "objects": {"1;": [[10.0, 20.0, 2.0, 7.5], [10.5, 20.1, 2.0, 7.5], [11.0, 20.2, 2.0, 7.5]]},
        }, f)
    res = minor_ephemeris.at_time(datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc), only="1;")
    assert "1;" in res

    # AlpacaMount validation & connect rollback preservation & ephemeris slew
    with pytest.raises(ValueError):
        AlpacaMount("http://:secret@127.0.0.1:11111")

    mount = AlpacaMount("http://127.0.0.1:11111")
    def fake_call(method, member, **fields):
        if method == "GET" and member == "connected":
            return False
        if method == "PUT" and member == "connected" and fields.get("Connected") == "false":
            raise requests.exceptions.ConnectionError("disconnect cleanup failed")
        return None
    monkeypatch.setattr(mount, "call", fake_call)
    monkeypatch.setattr(mount, "read", Mock(side_effect=MountError("original read failure")))
    with pytest.raises(MountError, match="original read failure"):
        mount.connect()

    # Slew with ra_deg=None & ephemeris_key reaches target_position
    def slew_call(method, member, **fields):
        return {
            "canslewasync": True, "atpark": False, "slewing": False, "tracking": True,
            "sitelatitude": 39.9, "sitelongitude": 116.4, "equatorialsystem": 2,
        }[member]
    monkeypatch.setattr(mount, "call", slew_call)
    with monkeypatch.context() as m:
        m.setattr("app.api.observing_catalog.target_position", lambda *a, **kw: None)
        with pytest.raises(MountError, match="站心星历"):
            mount.slew(None, None, threading.Event(), ephemeris_key="mars")

    # observing_catalog naive datetime
    tp = observing_catalog.target_position({"id": "moon", "ephemeris_key": "moon"}, datetime(2026, 6, 1, 22, 0))
    assert tp is not None and len(tp) == 4

    # ObservingSite.current sanitizes long/blank city names
    config.city_name = "长" * 120
    site = ObservingSite.current()
    assert len(site.name) == 100
    config.city_name = "   "
    assert ObservingSite.current().name == "当前观测点"

    # ReminderStore conflict resets delivered=0
    store = ReminderStore(tmp_path / "rem.sqlite3")
    now_utc = datetime.now(timezone.utc)
    start = now_utc - timedelta(minutes=5)
    end = now_utc + timedelta(minutes=30)
    store.add("SiteA", "M31", "仙女座大星系", start, end, "UTC", "优")
    assert len(store.claim_due(now_utc.timestamp())) == 1
    assert store.pending(now_utc.timestamp()) == []
    store.add("SiteA", "M31", "仙女座大星系", start, end + timedelta(minutes=15), "UTC", "优")
    assert len(store.pending(now_utc.timestamp())) == 1

    # ReminderService poll guards & bad timezone isolation
    QApplication.instance() or QApplication([])
    win = QWidget()
    svc = ReminderService(win)
    try:
        svc.timer.stop()
        monkeypatch.setattr(svc.store, "claim_due", Mock(side_effect=AssertionError("should not query")))
        monkeypatch.setattr("app.core.shutdown.is_shutting_down", lambda: True)
        svc.poll()
        monkeypatch.setattr("app.core.shutdown.is_shutting_down", lambda: False)
        svc.poll(Qt.ApplicationState.ApplicationInactive)

        monkeypatch.setattr(QDialog, "show", lambda self: None)
        alerts = [
            Reminder(1, "Site1", "M31", 1700000000.0, 1700003600.0, "Bad/Zone", "优"),
            Reminder(2, "Site1", "M42", 1700000000.0, 1700003600.0, "UTC", "良"),
        ]
        svc.notify(alerts)
        dlg = win.findChild(QDialog)
        assert dlg is not None
        labels = [lb.text() for lb in dlg.findChildren(QLabel)]
        assert len(labels) == 2 and "M31" in labels[0] and "M42" in labels[1]
    finally:
        svc.timer.stop()
        win.close()
        win.deleteLater()


# =====================================================================
# Step 4: Views & Widgets
# =====================================================================

def test_views_and_widgets_audit_fixes(qt_app, tmp_path, restore_config, monkeypatch):
    from app.api.device_pointing import SerialPointingSource
    from app.views.equipment_view import EquipmentView
    from app.views.forecast_view import ForecastView
    from app.views.observing_view import ObservingView, utc_edit
    from app.views.settings_view import SettingsView
    from app.views.sky_view import SkyView
    from app.widgets.camera_sim import CameraPanel
    from app.widgets.gauge import StargazingIndexGauge
    from app.widgets.loading_overlay import LoadingOverlay

    # EquipmentView unreachable disconnect & config.save() OSError & shutdown render_reference=False
    ev = EquipmentView()
    try:
        ev.mount = Mock()
        ev._disconnect_error("timeout")
        assert ev.mount is None and ev.endpoint.isEnabled() and ev.device.isEnabled() and ev.link.isEnabled()

        pointed_calls = []
        with monkeypatch.context() as m:
            m.setattr(ev, "_pointed", lambda v: pointed_calls.append(v))
            m.setattr(config, "save", Mock(side_effect=OSError("read only")))
            captured = []
            m.setattr(ev, "_job", lambda fn, ok, err: captured.append((ok, err)))
            ev.endpoint.setText("http://127.0.0.1:11111")
            ev._toggle_mount()
            assert len(captured) == 1
            captured[0][0]((45.0, 180.0, False))
            assert pointed_calls == [(45.0, 180.0, False)]

        stop_args = []
        monkeypatch.setattr(ev, "_stop_camera", lambda render_reference=True: stop_args.append(render_reference))
        ev.shutdown()
        assert stop_args == [False]
    finally:
        ev.close()
        ev.deleteLater()

    # ObservingView on_show ready preservation & utc_edit zero seconds
    dt_edit = utc_edit()
    assert dt_edit.dateTime().time().second() == 0 and dt_edit.dateTime().time().msec() == 0
    dt_edit.deleteLater()

    monkeypatch.setattr("app.views.observing_view.run_in_background", lambda fn, on_finished, on_error: None)
    ov = ObservingView()
    try:
        queued_calls = []
        monkeypatch.setattr("app.views.observing_view.run_in_background",
                            lambda fn, on_finished, on_error: queued_calls.append((on_finished, on_error)))
        ov.on_show()
        ov.matches.addItem("自定义目标")
        ov.status.setText("自定义状态")
        queued_calls[0][0](ov.catalog or Mock())
        assert ov.matches.count() == 1 and ov.status.text() == "自定义状态"
    finally:
        ov.close()
        ov.deleteLater()

    # CameraPanel clamp & rot_val label
    config.pro_settings["camera_focal_mm"] = 5000
    config.pro_settings["fov_rotation_deg"] = 42
    cam = CameraPanel()
    try:
        assert cam.focal.value() == 2000
        assert cam.rot_val.text() == "42°"
    finally:
        cam.deleteLater()

    # SettingsView initial _light_desc & pointing port tracking
    config.light_pollution = "城市"
    monkeypatch.setattr(SerialPointingSource, "available_ports", staticmethod(list))
    sv = SettingsView()
    try:
        assert "Bortle 7-9" in sv._light_desc.text()
        sv._active_pointing_port = "COM5"
        sv.pointing_port.setCurrentText("COM9")
        config.pro_settings["pointing_offsets"] = {"COM5": [float("nan"), 1.0]}
        sv._raw_pointing = (100.0, 20.0, 30.0)
        sv._publish_calibrated()
        assert sv._active_pointing_port == "COM5"
        assert "COM5" in sv.pointing_status.text() and "有效读数" in sv.pointing_status.text()
    finally:
        sv.stop_pointing()
        sv.close()
        sv.deleteLater()

    # ForecastView AQI no-retry-storm & hidden no-retrigger
    config.api_keys["openweather"] = "owm_test_key"
    fv = ForecastView()
    try:
        jobs = []
        monkeypatch.setattr("app.core.background_worker.run_in_background",
                            lambda fn, on_finished, on_error: jobs.append((on_finished, on_error)))
        fv._update_weather()
        assert len(jobs) == 1
        jobs[0][0]((
            {"clouds": {"all": 10}, "visibility": 10000, "main": {"temp": 15, "humidity": 50}, "wind": {"speed": 2}},
            {"list": []},
            None,
            {"sun_alt": -25, "moon_alt": -20, "moon_phase": {"phase": 0.0, "name": "新月", "icon": "🌑", "illumination": "0%"}},
        ))
        assert fv._weather_retry is False

        # Hidden view key mismatch resets _last_refresh without scheduling new fetch
        jobs.clear()
        fv._weather_cache = None
        fv._weather_cache_time = 0
        fv.hide()
        fv._update_weather()
        old_cb = jobs[0][0]
        config.latitude += 1.0
        old_cb(({"error": "none"}, None, None, {}))
        assert fv._last_refresh == float("-inf")
    finally:
        fv.close()
        fv.deleteLater()

    # SkyView beginner mode camera FOV guard
    config.mode = "beginner"
    sv_sky = SkyView()
    try:
        cam_idx = next(i for i, d in enumerate(sv_sky.device_group.buttons()) if d.isEnabled() and i == 4)
        sv_sky._on_device_changed(cam_idx, sv_sky.device_group.button(cam_idx))
        assert sv_sky.star_chart._camera_fov is None
    finally:
        sv_sky.star_chart.retire()
        sv_sky.close()
        sv_sky.deleteLater()

    # StargazingIndexGauge thresholds 80 / 60 / 40
    g = StargazingIndexGauge(79)
    try:
        assert g._level_label() == "良好"
        g.setValue(80)
        assert g._level_label() == "优秀"
        g.setValue(59)
        assert g._level_label() == "一般"
        g.setValue(60)
        assert g._level_label() == "良好"
        g.setValue(39)
        assert g._level_label() == "较差"
        g.setValue(40)
        assert g._level_label() == "一般"
    finally:
        g.deleteLater()

    # LoadingOverlay resize & timer stop on hide
    host = QWidget()
    host.resize(300, 200)
    overlay = LoadingOverlay(host)
    try:
        host.show()
        overlay.show()
        qt_app.processEvents()
        assert overlay._timer.isActive()
        host.resize(450, 320)
        qt_app.processEvents()
        assert overlay.size() == host.size()
        overlay.hide()
        assert not overlay._timer.isActive()
        overlay.show()
        overlay.hideEvent(QHideEvent())
        assert not overlay._timer.isActive()
    finally:
        host.close()
        host.deleteLater()
