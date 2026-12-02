import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import monotonic

import numpy as np
import pytest
import requests
from PySide6.QtWidgets import QApplication, QMessageBox

from app.api.alpaca_mount import AlpacaMount, MountError
from app.api.observing_image import (
    ReferenceMatcher,
    open_solved_image,
    registered_marks,
)
from app.config import config
from app.views.equipment_view import EquipmentView

_original_request = requests.Session.request


@pytest.fixture
def qt():
    return QApplication.instance() or QApplication([])


def test_actual_camera_sampling_and_renderer_rotation(qt):
    from app.widgets.camera_sim import CameraPanel
    from app.widgets.gl_hybrid_chart import GLHybridChart
    from app.widgets.star_chart import StarChart

    panel = CameraPanel()
    panel.pixels_w.setValue(0)
    panel.pixels_h.setValue(0)
    assert "填入" in panel.res_label.text()
    panel.pixels_w.setValue(6000)
    panel.pixels_h.setValue(4000)
    panel.focal.setValue(50)
    assert "24.75" in panel.res_label.text()
    panel.mode_combo.setCurrentIndex(1)
    restored = CameraPanel()
    assert restored.pixels_w.value() == 6000 and restored.pixels_h.value() == 4000
    panel.mode_combo.setCurrentIndex(0)
    for chart in (GLHybridChart(), StarChart()):
        chart.resize(800, 600)
        if isinstance(chart, GLHybridChart):
            chart._setup_view(800, 600)
            path = lambda chart=chart: chart._sensor_path(800, 600)
        else:
            chart.set_projection("equidistant")
            path = chart._sensor_path
        chart.set_look_direction(60, 180)
        if isinstance(chart, GLHybridChart):
            chart._setup_view(800, 600)
        panel.rotation.setValue(0)
        chart.set_camera_fov(panel.current_params())
        first = path().boundingRect()
        panel.rotation.setValue(90)
        chart.set_camera_fov(panel.current_params())
        second = path().boundingRect()
        assert first.width() > second.width()
        assert first.height() < second.height()


def test_calibration_staleness_reset_and_per_port(qt, monkeypatch):
    from app.api.device_pointing import SerialPointingSource
    from app.views import settings_view
    from app.views.settings_view import SettingsView

    monkeypatch.setattr(SerialPointingSource, "available_ports", staticmethod(list))
    view = SettingsView()
    view.pointing_port.setCurrentText("SAMPLE")
    received = []
    view.pointing_changed.connect(lambda a, z: received.append((a, z)))
    view._on_pointing_status("已连接 SAMPLE")
    view._on_device_pointing(20, 355)
    view.ref_alt.setValue(22)
    view.ref_az.setValue(3)
    view._align_pointing()
    assert received[-1] == (22, 3)
    monkeypatch.setattr(settings_view, "monotonic", lambda: monotonic() + 10)
    view._watch_pointing()
    assert "已过期" in view.pointing_status.text()
    view._align_pointing()
    assert "最近" in view.pointing_status.text()
    assert config.pro_settings["pointing_offsets"]["SAMPLE"] == [2, 8]
    view._align_pointing(reset=True)
    assert "SAMPLE" not in config.pro_settings["pointing_offsets"]


@pytest.fixture
def solved(tmp_path):
    import cv2
    from astropy.io import fits
    from astropy.wcs import WCS

    rng = np.random.default_rng(52)
    raster = rng.normal(10, 1, (480, 640)).astype(np.float32)
    for _ in range(900):
        p = tuple(rng.integers([2, 2], [638, 478]).tolist())
        cv2.circle(raster, p, int(rng.integers(1, 5)), float(rng.integers(30, 230)), -1)
    wcs = WCS(naxis=2)
    wcs.wcs.crpix = [320.5, 240.5]
    wcs.wcs.cdelt = [-0.01, 0.01]
    wcs.wcs.crval = [101.287215, -16.716116]
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    filename = tmp_path / "reference.fits"
    fits.writeto(filename, raster, wcs.to_header())
    return open_solved_image(filename)


def test_solved_image_catalogue_registration_and_missing_frame(qt, solved):
    import cv2

    image = solved
    assert image.center == pytest.approx((101.287215, -16.716116))
    mark = image.marks([("Sirius", *image.center)])[0]
    assert mark[1:] == pytest.approx((319.5, 239.5), abs=0.005)
    assert any(abs(x - 319.5) < 0.005 for _, x, y in image.stars)
    matcher = ReferenceMatcher(image)
    t = np.array([[1.0, 0, 10], [0, 1.0, 8]])
    frame = cv2.warpAffine(image.pixels, t, (640, 480))
    sol = matcher.register(frame)
    assert sol is not None and sol[2] >= 12 and sol[3] < 1.8
    mapped = registered_marks([mark], sol, frame.shape)
    assert mapped[0][1:] == pytest.approx((329.5, 247.5), abs=1)
    mirrored = cv2.flip(frame, 1)
    mirror_solution = matcher.register(mirrored)
    assert mirror_solution is not None
    projected = registered_marks([mark], mirror_solution, frame.shape)
    assert projected[0][1:] == pytest.approx((639 - 329.5, 247.5), abs=1)
    assert matcher.register(np.zeros_like(frame)) is None
    view = EquipmentView()
    view.image = image
    view.set_target("Sirius", *image.center)
    assert "目标在画面内" in view.photo_status.text()
    assert view.save_image.isEnabled()
    view.set_target("other", 20, 2)
    assert "目标在画面外" in view.photo_status.text()


def test_camera_raw_capture_releases_and_never_overlays_on_blank(monkeypatch, solved):
    import cv2

    from app.api.live_sky_camera import capture_camera

    state = {"lock": threading.Lock(), "stop": threading.Event(), "target": [("target", 200, 200)]}

    class FakeCamera:
        released = False

        def isOpened(self):
            return True

        def read(self):
            state["stop"].set()
            return True, np.zeros((480, 640, 3), dtype=np.uint8)

        def release(self):
            self.released = True

    cam = FakeCamera()
    monkeypatch.setattr(cv2, "VideoCapture", lambda index: cam)
    capture_camera(0, solved, state)
    assert cam.released and state["latest"][1:3] == ([], [])
    assert "等待配准" in state["latest"][3]


def test_real_fits_preview_denoise_keeps_wcs_marks_and_original(qt, solved, tmp_path, monkeypatch):
    from time import sleep
    from app.api import npu_enhancer
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QFileDialog

    source = solved.pixels.copy()
    original_file = (tmp_path / solved.filename).read_bytes()
    workers = []
    real_enhance = npu_enhancer.enhance_frame

    def traced(frame):
        workers.append(threading.get_ident())
        return real_enhance(frame)

    monkeypatch.setattr(npu_enhancer, "enhance_frame", traced)
    view = EquipmentView()
    view.image = solved
    view.show()
    view.set_target("Sirius", *solved.center)
    assert not workers and not view.denoise.isChecked()
    raw = view.canvas.source.toImage()
    view.denoise.setChecked(True)
    deadline = monotonic() + 15
    while view._denoise_busy and monotonic() < deadline:
        qt.processEvents()
        sleep(.005)
    assert len(workers) == 1 and workers[0] != threading.get_ident()
    enhanced = view.canvas.source.toImage()
    assert enhanced != raw and enhanced.size() == raw.size()
    assert (view._enhanced_pixels[:, :, 0] != source).any()
    assert enhanced.pixelColor(325, 240).name() == "#ffb650"
    assert raw.pixelColor(325, 240) == enhanced.pixelColor(325, 240)
    view._picked(.4, .3)
    assert (view.ra.value(), view.dec.value()) == pytest.approx(solved.sky_at(.4, .3), abs=1e-6)
    assert not view._denoise_busy and len(workers) == 1
    assert np.array_equal(solved.pixels, source)
    assert (tmp_path / solved.filename).read_bytes() == original_file

    displayed = view.canvas.source.toImage()
    def select_file(*args):
        # A modal file dialog processes events, including toggles/new frames.
        view.denoise.setChecked(False)
        return str(tmp_path / "shown.png"), "PNG"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", select_file)
    view._save_png()
    assert QImage(str(tmp_path / "shown.png")).convertToFormat(displayed.format()) == displayed


def test_camera_denoise_coalesces_frames_and_discards_hidden_or_old_sources(qt, monkeypatch):
    from app.core import background_worker

    jobs = []
    def schedule(work, on_finished, on_error):
        jobs.append(on_finished)
    monkeypatch.setattr(background_worker, "run_scene_background", schedule)
    view = EquipmentView()
    view.show()
    view.denoise.setChecked(True)
    state = dict(lock=threading.Lock(), stop=threading.Event(), last_frame=monotonic())
    view._camera = state

    def submit(value):
        frame = np.full((32, 40, 3), value, dtype=np.uint8)
        state["latest"] = frame, [], [], str(value)
        view._tick()
        return frame

    first = submit(10)
    for value in range(20, 50):
        last = submit(value)
    assert len(jobs) == 1 and state["latest"][0] is last
    jobs.pop()(first + 1)
    assert view.canvas.source.toImage().pixelColor(2, 3).red() == 11
    assert len(jobs) == 1 and view._preview_frame[0] is last
    assert view.photo_status.text() == "10"
    jobs.pop()(last + 1)
    assert view.canvas.source.toImage().pixelColor(2, 3).red() == 50
    assert view.photo_status.text() == "49"

    stale = submit(60)
    assert len(jobs) == 1
    view.hide()
    assert state["stop"].is_set() and view.canvas.source is None
    view.show()
    next_frame = np.full_like(stale, 90)
    view._preview(next_frame, [], [])
    jobs.pop()(stale + 1)
    assert len(jobs) == 1 and view.canvas.source.toImage().pixelColor(2, 3).red() == 90
    view.shutdown()
    before = view.canvas.source
    jobs.pop()(next_frame + 1)
    assert view.canvas.source is before


def test_alpaca_real_http_read_slew_abort_and_blocked_target(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    from astropy.time import Time
    from astropy.utils import iers

    with iers.conf.set_temp("auto_download", False):
        zenith_ra = Time.now().sidereal_time("mean", longitude=0).deg
    values = {
        "connected": True,
        "altitude": 54.2,
        "azimuth": 95,
        "slewing": False,
        "canslewasync": True,
        "tracking": True,
        "atpark": False,
        "sitelatitude": 45,
        "sitelongitude": 0,
        "equatorialsystem": 2,
    }
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def handle_call(self):
            path = urlsplit(self.path)
            assert path.path.startswith("/api/v1/telescope/2/")
            member = path.path.split("/")[-1]
            fields = parse_qs(
                path.query
                if self.command == "GET"
                else self.rfile.read(int(self.headers["Content-Length"])).decode()
            )
            calls.append((self.command, member, fields))
            payload = json.dumps(
                {
                    "Value": values.get(member),
                    "ErrorNumber": 0,
                    "ClientTransactionID": int(fields["ClientTransactionID"][0]),
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_PUT = handle_call

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        localhost = f"http://127.0.0.1:{server.server_port}"

        def local_only(session, method, url, **kwargs):
            assert url.startswith(localhost + "/")
            return _original_request(session, method, url, **kwargs)

        monkeypatch.setattr(requests.Session, "request", local_only)
        m = AlpacaMount(localhost, 2)
        assert m.connect() == (54.2, 95, False)
        token = threading.Event()
        m.slew(zenith_ra, 45, token)

        def moves():
            return [fields for _, name, fields in calls if name == "slewtocoordinatesasync"]

        assert len(moves()) == 1 and 0 <= float(moves()[0]["RightAscension"][0]) < 24
        m.abort()
        assert calls[-1][1] == "abortslew"
        token.set()
        with pytest.raises(MountError, match="取消"):
            m.slew(zenith_ra, 45, token)
        with pytest.raises(MountError, match="地平线"):
            m.slew((zenith_ra + 180) % 360, -45, threading.Event())
        assert len(moves()) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_target_handoff_does_not_move_or_open_camera(qt, monkeypatch):
    from unittest.mock import Mock

    view = EquipmentView()
    mount = Mock()
    view.mount = mount
    view.go.setEnabled(True)
    view.set_target("target", 22, 33)
    assert view._camera is None and not mount.mock_calls
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.No)
    view._goto()
    assert not mount.mock_calls
