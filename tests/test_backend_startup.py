from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event
import time
from unittest.mock import Mock

import numpy as np
import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from app.api import astronomy_api as aa, client, npu_enhancer, stargazing_forecast
from app.core import background_worker
from app.core.shutdown import set_shutting_down


def test_shutdown_wakes_retry_after_and_rejects_new_network_attempts(monkeypatch):
    waiting = Event()
    wait = client.wait_for_shutdown

    def track_wait(delay):
        assert delay == 3600
        waiting.set()
        return wait(delay)

    monkeypatch.setattr(client, "wait_for_shutdown", track_wait)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(client._ShutdownRetry().sleep, Mock(headers={"Retry-After": "3600"}))
        try:
            assert waiting.wait(2)
        finally:
            set_shutting_down(True)
        with pytest.raises(client.requests.RequestException, match="shutting down"):
            future.result(timeout=2)
    attempt = Mock()
    monkeypatch.setattr(client.HTTPAdapter, "send", attempt)
    for session in (client.get_session(), client.get_direct_session(), client.get_wiki_session()):
        with pytest.raises(client.requests.RequestException, match="shutting down"):
            session.get_adapter("https://").send(Mock())
    attempt.assert_not_called()


@pytest.mark.parametrize("failure", [client.requests.ConnectionError("offline"), 429, 503])
def test_tle_outage_does_not_retry_every_satellite_or_overwrite_cache(tmp_path, monkeypatch, failure):
    calc = aa.SkyCalculator()
    calc._tle_file = tmp_path / "tle.json"
    session = Mock()
    if isinstance(failure, Exception):
        session.get.side_effect = failure
    else:
        session.get.return_value.status_code = failure
    monkeypatch.setattr(aa, "get_session", lambda: session)
    assert calc._fetch_tle() == {}
    session.get.assert_called_once()
    assert not calc._tle_file.exists()


@pytest.mark.parametrize("closing", [False, True])
def test_tle_missing_from_group_falls_back_until_shutdown(tmp_path, monkeypatch, closing):
    calc = aa.SkyCalculator()
    calc._tle_file = tmp_path / "tle.json"
    calc.SATELLITE_CATALOG = [(25544, "ISS")]
    session = Mock()

    def get(url, timeout):
        if "GROUP=visual" in url:
            if closing:
                set_shutting_down(True)
            return Mock(status_code=200, text="No GP data found")
        assert "CATNR=25544" in url
        return Mock(status_code=200, text="ISS\n1 25544U\n2 25544 ")

    session.get.side_effect = get
    monkeypatch.setattr(aa, "get_session", lambda: session)
    satellites = calc._fetch_tle()
    assert (25544 in satellites) is not closing
    assert session.get.call_count == (1 if closing else 2)
    assert calc._tle_file.exists() is not closing


def test_tle_outage_midway_preserves_existing_file(tmp_path, monkeypatch):
    calc = aa.SkyCalculator()
    calc._tle_file = tmp_path / "tle.json"
    old = {55555: ("old", "1 55555", "2 55555")}
    calc._save_tle_local(old, 1.0)
    original = calc._tle_file.read_bytes()
    calc.SATELLITE_CATALOG = [(25544, "ISS"), (55555, "old"), (22222, "missing")]
    session = Mock()
    session.get.side_effect = [Mock(status_code=200, text="ISS\n1 25544U\n2 25544"),
                               client.requests.ConnectionError("offline")]
    monkeypatch.setattr(aa, "get_session", lambda: session)
    assert set(calc._fetch_tle()) == {25544, 55555}
    assert session.get.call_count == 2
    assert calc._tle_file.read_bytes() == original
    assert calc._tle_cache_time == 1.0


def test_display_subset_matches_all_data_and_checks_source(tmp_path, monkeypatch):
    packaged = aa._packaged_star_tiers()
    expected = aa._derive_device_star_tiers()
    assert packaged == expected
    assert all(a is b for a, b in zip(packaged["肉眼"], packaged["大型望远镜"]))
    shutil.copy(aa.DATA_DIR / "hyg_display.json", tmp_path)
    (tmp_path / aa.HYG_STARS_FILE).write_text('[{"m":1,"n":"替换的星表"}]', encoding="utf-8")
    for key, value in (("DATA_DIR", tmp_path), ("_HYG_LOADED", False), ("_STAR_TIERS", None),
                       ("HYG_ROWS", []), ("HYG_BY_MAG", [])):
        monkeypatch.setattr(aa, key, value)
    assert aa._stars_for_limit(5.5, device_name="肉眼") == [{"m": 1, "n": "替换的星表"}]


@pytest.mark.parametrize("lat,lon", [(39.9, 116.4), (-33., -70.), (90., 0.)])
def test_batched_visibility_agrees_with_scalar_at_different_sites(lat, lon):
    at = datetime(2031, 7, 8, 14, 20, 10, tzinfo=timezone.utc)
    rows = [{"ra": angle, "dec": dec} for angle in (0, 90, 180, 359.99)
            for dec in (-89.999, -1, 0, 25, 89.999)]
    lst = aa._approx_lst(lat, lon, at)
    for obj, date_ra, alt, az in aa._dso_positions(rows, at, lat, lon, lst):
        ra, dec = aa.precess_j2000(obj["ra"], obj["dec"], at)
        pos = aa.radec_to_altaz(ra/15, dec, lat, lon, at)
        assert (date_ra, alt) == pytest.approx((ra, pos.alt_deg), abs=1e-8)
        assert (az - pos.az_deg + 180.) % 360. - 180. == pytest.approx(0., abs=1e-8)


def test_enhancer_stats_leave_runtime_unloaded_and_first_use_is_serialized(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    check = ("import sys; from app.api.npu_enhancer import get_stats; get_stats(); "
             "assert 'onnxruntime' not in sys.modules")
    subprocess.run([sys.executable, "-B", "-c", check], cwd=root, check=True)
    calls = []
    def load(provider):
        calls.append(1)
        time.sleep(.02)
        return None
    monkeypatch.setattr(npu_enhancer, "_sessions", {})
    monkeypatch.setattr(npu_enhancer, "_load_model", load)
    with ThreadPoolExecutor(max_workers=3) as executor:
        waiters = [executor.submit(npu_enhancer._ensure_model, npu_enhancer._CPU_PROVIDER) for _ in range(3)]
        for waiter in waiters:
            waiter.result()
    assert len(calls) == 1


def test_cpu_denoiser_matches_reference_between_strips():
    img = np.random.default_rng(407).integers(0, 256, size=(69, 9, 3), dtype=np.uint8)
    actual = npu_enhancer._bilateral_filter_np(img)
    expected = img.copy()
    kernel = np.exp(-np.array([[2, 1, 2], [1, 0, 1], [2, 1, 2]], dtype=np.float32)/2)
    for y, x in np.ndindex(67, 7):
        patch = img[y:y+3, x:x+3].astype(np.float32)
        weights = kernel * np.exp(-np.sum((patch-patch[1, 1])**2, axis=2) / 1800)
        expected[y+1, x+1] = np.sum(patch*(weights / weights.sum())[:, :, None], axis=(0, 1))
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1)
    np.testing.assert_array_equal(actual[[0, -1]], img[[0, -1]])


def test_upscaled_transparency_uses_nearest_source_pixel(monkeypatch):
    monkeypatch.setattr(npu_enhancer, "_sessions", {npu_enhancer._CPU_PROVIDER: None})
    image = np.zeros((2, 2, 4), dtype=np.uint8)
    image[:, 1, 3] = 255
    output = npu_enhancer.enhance_frame(image, scale=2)
    np.testing.assert_array_equal(output[0, :, 3], [0, 0, 255, 255])


def test_overlapping_weather_requests_share_result_and_retry_after_failure(monkeypatch):
    weather = stargazing_forecast
    monkeypatch.setattr(weather, "_HOURLY_CACHE", {})
    entered, joined, release = Event(), Event(), Event()
    calls = []
    class Request(Future):
        def result(self, *args, **kwargs):
            joined.set()
            return super().result(*args, **kwargs)
    monkeypatch.setattr(weather, "Future", Request)
    def fetch(*args):
        calls.append(args)
        entered.set()
        assert release.wait(3)
        if len(calls) == 1:
            return [{"sample": i} for i in range(36)]
        return []
    monkeypatch.setattr(weather, "_fetch_hourly_rows", fetch)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(weather.get_hourly_forecast, 30., 120., 6)
        assert entered.wait(3)
        second = pool.submit(weather.get_hourly_forecast, 30., 120., 24)
        assert joined.wait(3)
        release.set()
        a, b = first.result(), second.result()
    assert len(calls) == 1 and len(a) == 6 and len(b) == 24
    a[0]["sample"] = 1000
    assert b[0]["sample"] == 0
    assert weather.get_hourly_forecast(32., 120., 24) == []
    assert weather.get_hourly_forecast(32., 120., 24) == []
    assert len(calls) == 3


def test_worker_originated_job_delivers_callback_on_gui_thread():
    app = QApplication.instance() or QApplication([])
    callbacks = []
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(background_worker.run_in_background, lambda: 7,
                    lambda value: callbacks.append((value, QThread.currentThread()))).result()
    deadline = time.monotonic() + 3
    while not callbacks and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.001)
    assert callbacks == [(7, app.thread())]
