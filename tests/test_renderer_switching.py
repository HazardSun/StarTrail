from datetime import datetime, timezone

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPointF, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.config import config
from app.core import background_worker
from app.views.sky_view import SkyView
from app.widgets.gl_hybrid_chart import GLHybridChart
from app.widgets.sky_scene import SceneSnapshot, SkyScene
from app.widgets.star_chart import StarChart


@pytest.fixture(scope="session")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def jobs(monkeypatch):
    pending = []

    def submit(target, on_finished=None, on_error=None, **kwargs):
        pending.append((target, on_finished, on_error))

    monkeypatch.setattr(background_worker, "run_scene_background", submit)
    monkeypatch.setattr(background_worker, "run_in_background", lambda *a, **k: None)
    return pending


@pytest.fixture
def view(qt_app, jobs, monkeypatch):
    monkeypatch.setattr(config, "save", lambda: None)
    config.pro_settings.update(gl_renderer=False, sky_projection="pano")
    result = SkyView()
    result.star_chart.resize(900, 700)
    return result


def pump(app):
    app.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_explicit_3d_restores_even_when_gl_was_disabled(view, jobs):
    old = view.star_chart
    old.set_look_direction(40, 225)
    old._view_scale = 1.8
    old.set_look_direction(40, 225)
    old._stars = [{"name": "anchor", "altitude": 40, "azimuth": 225}]
    old._aircraft = [{"icao": "test"}]
    old._satellites = [{"norad": 25544}]
    old.set_show("constellations", False)
    old.set_camera_fov({"show": True, "fov_h_deg": 2, "fov_v_deg": 1})
    old._fov_center = QPointF(8, 9)
    view._restore_3d_view()
    new = view.star_chart
    assert isinstance(new, GLHybridChart)
    assert new._stars is old._stars
    assert new._aircraft is old._aircraft
    assert new._satellites is old._satellites
    assert new._camera_fov == old._camera_fov
    assert new._fov_center == old._fov_center
    assert not new._show_constellations
    assert new._view_scale == 1.8
    assert new._upload_pending
    assert new.view_center() == pytest.approx({"altitude": 40, "azimuth": 225})
    assert old._retired
    assert not any(t.isActive() for t in old.findChildren(QTimer))
    assert config.pro_settings["gl_renderer"]
    assert config.pro_settings["sky_projection"] == "zenith"
    assert "已开启" in view.view_3d_btn.text()


def test_projection_roundtrip_is_not_a_gl_failure(view):
    view._restore_3d_view()
    view.star_chart.set_look_direction(50, 210)
    view.star_chart._view_scale = 2
    view.projection_combo.setCurrentIndex(view.projection_combo.findData("pano"))
    assert isinstance(view.star_chart, StarChart)
    assert not view._gl_failed
    assert view.star_chart.view_center() == pytest.approx({"altitude": 50, "azimuth": 210})
    view.projection_combo.setCurrentIndex(view.projection_combo.findData("zenith"))
    assert isinstance(view.star_chart, GLHybridChart)
    assert view.star_chart.view_center() == pytest.approx({"altitude": 50, "azimuth": 210})
    assert view.star_chart._view_scale == 2


def test_time_simulation_then_now_restores_3d(view, qt_app):
    view._restore_3d_view()
    view._on_play_pause()
    assert isinstance(view.star_chart, StarChart)
    assert view.star_chart.is_simulating()
    assert not view._gl_failed
    view._on_now_clicked()
    pump(qt_app)
    assert isinstance(view.star_chart, GLHybridChart)
    assert view.time_label.text() == "实时"


def test_paused_speed_selection_is_used_on_resume(view):
    view._on_play_pause()
    view._on_play_pause()
    assert view.star_chart.sim_speed() == 0
    view.speed_combo.setCurrentIndex(view.speed_combo.findData(60))
    assert view.star_chart.sim_speed() == 0
    view._on_play_pause()
    assert view.star_chart.sim_speed() == 60


def test_dome_gpu_failure_keeps_pointing_selection_and_simulation(view, qt_app, monkeypatch):
    from app.views.sky_view import QGuiApplication
    from app.widgets.gpu_sky_chart import GpuSkyChart

    # Exercise the failure and replacement path even on a headless Qt backend.
    monkeypatch.setattr(QGuiApplication, "platformName", lambda: "windows")
    config.pro_settings["gl_renderer"] = True
    view.projection_combo.setCurrentIndex(view.projection_combo.findData("dome"))
    gpu = view.star_chart
    assert isinstance(gpu, GpuSkyChart)
    when = datetime(2026, 11, 24, 18, tzinfo=timezone.utc)
    gpu.set_simulation_time(when)
    gpu._view_scale = 2.4
    gpu.set_look_direction(-15, 307)
    gpu._toggle_selection({"type": "star", "name": "天狼星"})
    gpu.set_show("constellations", False)
    view._on_step_time(60)
    assert view.star_chart is gpu
    simulated_time = gpu.current_time()

    gpu.gl_init_failed.emit()
    pump(qt_app)
    raster = view.star_chart
    assert isinstance(raster, StarChart) and view._gl_failed
    assert raster.projection() == "dome"
    assert raster.current_time() == simulated_time
    assert raster.view_center() == pytest.approx({"altitude": -15, "azimuth": 307})
    assert raster._view_scale == 2.4
    assert raster._selected_obj["name"] == "天狼星" and not raster._show_constellations
    view._maybe_restore_gl()
    assert view.star_chart is raster


def test_fps_tracks_completed_frames_and_expires_when_idle(monkeypatch):
    from app.widgets import sky_chart_mixin
    from types import SimpleNamespace

    clock = [50.]
    monkeypatch.setattr(sky_chart_mixin, "time", SimpleNamespace(perf_counter=lambda: clock[0]))
    chart = sky_chart_mixin.SkyChartMixin()
    for _ in range(12):
        chart._frame_drawn = True
        chart.record_swap()
        chart.record_swap()
        clock[0] += .025
    assert chart.recent_fps() == pytest.approx(40)
    assert len(chart._frame_times) == 12
    clock[0] += 1
    assert chart.recent_fps() == 0


def test_real_failure_blocks_auto_retry_but_not_explicit_retry(view, qt_app):
    view._restore_3d_view()
    view.star_chart.gl_init_failed.emit()
    pump(qt_app)
    assert isinstance(view.star_chart, StarChart)
    assert view._gl_failed
    assert "失败" in view.view_3d_btn.toolTip()
    view._maybe_restore_gl()
    assert isinstance(view.star_chart, StarChart)
    view._restore_3d_view()
    assert isinstance(view.star_chart, GLHybridChart)
    assert not view._gl_failed


def test_visible_gl_without_a_valid_context_falls_back(view, qt_app, monkeypatch):
    monkeypatch.setattr(GLHybridChart, "isValid", lambda self: False)
    view._restore_3d_view()
    pump(qt_app)
    assert isinstance(view.star_chart, GLHybridChart)
    assert not view._gl_failed

    # 走 Qt 的实际显示与绘制流程，包括 Qt 跳过 initializeGL 的情况。
    view.show()
    assert QTest.qWaitForWindowExposed(view)
    pump(qt_app)
    pump(qt_app)
    assert isinstance(view.star_chart, StarChart)
    assert view._gl_failed
    assert view.star_chart.projection() == "zenith"
    assert "失败" in view.view_3d_btn.toolTip()


def test_3d_creation_failure_applies_selected_projection(view, monkeypatch):
    from app.widgets import gl_hybrid_chart

    class UnavailableGLChart(GLHybridChart):
        def __init__(self, *args, **kwargs):
            raise RuntimeError("OpenGL unavailable")

    monkeypatch.setattr(gl_hybrid_chart, "GLHybridChart", UnavailableGLChart)
    assert view.star_chart.projection() == "pano"
    view._restore_3d_view()
    assert isinstance(view.star_chart, StarChart)
    assert view._gl_failed
    assert view.star_chart.projection() == view.projection_combo.currentData() == "zenith"
    assert config.pro_settings["sky_projection"] == "zenith"


def test_delayed_failure_from_old_chart_does_not_replace_new_chart(view, qt_app):
    view._restore_3d_view()
    old_gl = view.star_chart
    old_gl.gl_init_failed.emit()
    view._ensure_2d_chart()
    view._restore_3d_view()
    current = view.star_chart
    old_gl.gl_init_failed.emit()
    pump(qt_app)
    assert view.star_chart is current
    assert not view._gl_failed


@pytest.mark.parametrize("chart_type", [StarChart, GLHybridChart])
def test_retired_chart_cannot_publish_worker_results(chart_type, qt_app, jobs):
    scene = SkyScene()
    chart = chart_type(scene=scene)
    chart.refresh()
    done = jobs[-1][1]
    chart.retire()
    done(SceneSnapshot(stars=[{"name": "stale"}]))
    assert not scene.stars
    chart.refresh()
    assert len(jobs) == 1


@pytest.mark.parametrize("chart_type", [StarChart, GLHybridChart])
def test_superseded_scene_is_discarded_and_latest_request_is_run(chart_type, qt_app, jobs):
    chart = chart_type()
    chart._refresh_async(datetime(2026, 1, 1, tzinfo=timezone.utc))
    chart._refresh_async(datetime(2026, 1, 2, tzinfo=timezone.utc))
    assert len(jobs) == 1
    jobs[0][1](SceneSnapshot(stars=[{"name": "stale"}]))
    assert not chart._stars
    assert len(jobs) == 2
    jobs[1][1](SceneSnapshot(stars=[{"name": "latest"}]))
    assert chart._stars[0]["name"] == "latest"


@pytest.mark.parametrize("chart_type", [StarChart, GLHybridChart])
def test_retired_chart_cannot_publish_network_results(chart_type, qt_app, jobs):
    scene = SkyScene()
    chart = chart_type(scene=scene)
    chart.retire()
    chart._on_network_done(([{"norad": 1}], [{"icao": "old"}]))
    assert scene.satellites == []
    assert scene.aircraft == []


@pytest.mark.parametrize("chart_type", [StarChart, GLHybridChart])
def test_scene_reused_across_startup_and_short_page_visits(chart_type, qt_app, jobs):
    chart = chart_type()
    chart.refresh()
    chart.ensure_fresh()
    if isinstance(chart, StarChart):
        chart._deferred_init()
    assert len(jobs) == 1
    jobs[0][1](SceneSnapshot(stars=[{"name": "first"}]))
    chart.ensure_fresh()
    assert len(jobs) == 1 and chart._stars[0]["name"] == "first"
    config.longitude += 1
    chart.ensure_fresh()
    assert len(jobs) == 2


@pytest.mark.parametrize("chart_type", [StarChart, GLHybridChart])
def test_network_fetches_follow_observer_and_ignore_old_answers(chart_type, qt_app, jobs, monkeypatch):
    callbacks = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda target, on_finished, on_error: callbacks.append(on_finished))
    config.mode = "professional"
    chart = chart_type()
    chart.refresh()
    chart._refresh_network()
    chart._refresh_network()
    assert len(callbacks) == 1
    chart._on_network_done(([{"norad": 1}], [{"icao": "a"}]))
    config.latitude += 10
    chart.ensure_fresh()
    assert len(callbacks) == 2 and not chart._satellites and not chart._aircraft
    callbacks[0](([{"norad": 2}], [{"icao": "b"}]))
    assert not chart._satellites and not chart._aircraft
    callbacks[1](([{"norad": 3}], [{"icao": "c"}]))
    assert chart._satellites == [{"norad": 3}] and chart._aircraft == [{"icao": "c"}]


def test_slow_simulation_frame_can_finish(qt_app, jobs):
    chart = StarChart()
    chart.set_time_speed(600)
    chart._sim_last_tick -= 1
    chart._sim_last_refresh -= 2
    before = chart.current_time()
    chart._tick()
    assert chart.current_time() > before
    jobs[0][1](SceneSnapshot(stars=[{"name": "slow frame"}]))
    assert chart._stars == [{"name": "slow frame"}] and len(jobs) == 1


def test_navigation_discards_old_deferred_show(qt_app, jobs, monkeypatch):
    from app import main_window
    from app.views import calendar_view, forecast_view

    pending, visits = [], []
    monkeypatch.setattr(main_window, "safe_single_shot", lambda ms, fn: pending.append(fn))
    monkeypatch.setattr(calendar_view.CalendarView, "on_show", lambda self: visits.append("calendar"))
    monkeypatch.setattr(forecast_view.ForecastView, "on_show", lambda self: visits.append("forecast"))
    window = main_window.MainWindow()
    pending.clear()
    window._switch_view("calendar")
    window._switch_view("forecast")
    pending[0]()
    assert not visits and not window.loading.isHidden()
    pending[1]()
    assert visits == ["forecast"] and window.loading.isHidden()
    window._switch_view("missing")
    assert window._current_key == "forecast" and window.nav_buttons["forecast"].isChecked()
