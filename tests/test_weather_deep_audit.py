from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from app.api import weather_api as api
from app.config import config
from app.core import background_worker
from app.views import forecast_view


@pytest.fixture
def view(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(forecast_view, "safe_single_shot", lambda *args: None)
    window = forecast_view.ForecastView()
    yield window
    app.processEvents()


def model_payload(timestamp):
    return {
        "current": {"time": timestamp, "cloud_cover": 0, "temperature_2m": 13.5,
                    "pressure_msl": 1011, "wind_speed_10m": 4, "weather_code": 0,
                    "visibility": 12000, "is_day": 1},
        "hourly": {"time": [timestamp + 1800], "precipitation_probability": [65],
                   "weather_code": [71], "precipitation": [1.25]},
    }


def test_free_model_contract_and_display(monkeypatch, view):
    now = datetime.now(timezone.utc).timestamp()
    fetch = Mock(return_value=model_payload(now))
    monkeypatch.setattr(api, "cached_get", fetch)
    weather, forecast = api.get_open_meteo_weather(48.86, 2.35)
    _, params = fetch.call_args.args
    assert params["wind_speed_unit"] == "ms"
    assert params["timeformat"] == "unixtime"
    assert not any(key in params for key in ("appid", "apikey"))
    view._apply_weather(weather)
    view._apply_forecast(forecast)
    assert view.condition_labels["温度"].text() == "13.5°C"
    assert view.condition_labels["能见度"].text() == "12.0 km"
    assert view.condition_labels["风速"].text() == "4 m/s"
    assert view.condition_labels["湿度"].text() == "--"
    assert "Open-Meteo 模型" in view.weather_source.text()
    rain = view._precip_labels["2小时"].text()
    assert "雪" in rain and "65%" in rain and "1.2mm" in rain
    assert api.get_weather(api_key="") == {"error": "no_key"}
    assert api.get_forecast(api_key="") == {"error": "no_key"}


def test_coverage_and_missing_cloud_are_visible(view):
    view._apply_weather({"clouds": {"all": float("nan")}, "main": {"temp": 11}})
    assert view.condition_labels["云量"].text() == "--"
    assert view.condition_labels["温度"].text() == "11°C"
    assert view.gauge.isHidden() and view.score_bar.isHidden()
    assert "缺测" in view.rating_label.text()
    assert api.has_cloud_observation({"clouds": {"all": 0}})
    view._apply_forecast({"list": []})
    assert all(lbl.text() == "暂无预报" for lbl in view._precip_labels.values())
    view._apply_weather({"clouds": {"all": 0}})
    assert not view.gauge.isHidden() and not view.score_bar.isHidden()


def test_current_score_uses_only_observation_interval(view):
    stamp = datetime(2026, 11, 18, 10, 30, tzinfo=timezone.utc)
    forecast = {"interval_hours": 1, "list": [
        {"dt": stamp.timestamp() - 1800, "pop": 1},
        {"dt": stamp.timestamp() + 1800, "pop": 0.1},
        {"dt": stamp.timestamp() + 5400, "pop": 0.9},
    ]}
    view._forecast_cache_key = forecast_view._weather_key()
    view._forecast_cache = forecast
    view._apply_weather({"clouds": {"all": 0}}, env={"time": stamp, "sun_alt": 40})
    assert view._breakdown_widgets["降水"]["val"].text() == "10%"
    assert "太阳尚高" in view.rating_label.text()
    assert "逐小时" in view.advice_label.text()
    assert api.current_precipitation_probability(forecast, stamp.timestamp() + 86400) is None


def test_site_switch_starts_new_request_and_discards_late_result(view, monkeypatch):
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append((fn, on_finished, on_error)))
    weather = {"clouds": {"all": 0}, "main": {"temp": 23}}
    view.on_show()
    view._update_weather()
    old = jobs[-1]
    view._apply_weather(weather)
    config.latitude, config.longitude, config.city_name = 48.86, 2.35, "巴黎"
    view.on_show()
    assert view.condition_labels["温度"].text() == "--"
    assert "巴黎" in view.location_detail.text()
    view._update_weather()
    newer = jobs[-1]
    assert newer is not old
    newer[1]((weather, {"list": []}, None, {}))
    old[2](OSError("timeout"))
    old[1](({"error": "timeout"}, None, None, {}))
    assert view.condition_labels["温度"].text() == "23°C"


def test_provider_selection_and_observation_reference(view, monkeypatch):
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append(fn))
    stamp = datetime(2026, 11, 18, 8, 30, tzinfo=timezone.utc)
    free = Mock(return_value=({"clouds": {"all": 0}, "dt": stamp.timestamp()}, {"list": []}))
    monkeypatch.setattr(forecast_view, "get_open_meteo_weather", free)
    paid = Mock(return_value={"clouds": {"all": 0}, "dt": stamp.timestamp()})
    monkeypatch.setattr(forecast_view, "get_weather", paid)
    monkeypatch.setattr(forecast_view, "get_forecast", Mock(return_value={"list": []}))
    monkeypatch.setattr(forecast_view, "get_air_pollution", Mock(return_value={"pm2_5": 10}))
    sun = Mock(return_value={"altitude": 20})
    monkeypatch.setattr(forecast_view.sky, "get_sun_position", sun)
    monkeypatch.setattr(forecast_view.sky, "get_moon_position", Mock(return_value={}))
    monkeypatch.setattr(forecast_view.sky, "get_moon_phase", Mock(return_value={}))
    view._update_weather()
    _, _, air, env = jobs.pop()()
    free.assert_called_once_with(config.latitude, config.longitude)
    paid.assert_not_called()
    assert air is None and env["time"] == stamp
    assert sun.call_args.args[0] == stamp
    config.api_keys["openweather"] = "fixture"
    view._update_weather()
    assert jobs.pop()()[2] == {"pm2_5": 10}
    paid.assert_called_once()


def test_missing_model_current_does_not_discard_hourly(monkeypatch):
    payload = model_payload(1795000000)
    payload["current"] = None
    monkeypatch.setattr(api, "cached_get", Mock(return_value=payload))
    weather, forecast = api.get_open_meteo_weather(0, 0)
    assert weather["error"] == "parse_error"
    assert forecast["list"][0]["pop"] == 0.65


def test_failed_optional_provider_uses_model_for_only_missing_product(view, monkeypatch):
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append(fn))
    config.api_keys["openweather"] = "fixture"
    paid_forecast = {"list": [{"pop": .2}]}
    model_weather = {"source":"Open-Meteo 模型", "clouds":{"all": 35}}
    monkeypatch.setattr(forecast_view, "get_weather", lambda **_: {"error":"http_401"})
    monkeypatch.setattr(forecast_view, "get_forecast", lambda **_: paid_forecast)
    monkeypatch.setattr(forecast_view, "get_air_pollution", lambda **_: None)
    monkeypatch.setattr(forecast_view, "get_open_meteo_weather",
                        lambda *args: (model_weather, {"list":[{"pop": .9}]}))
    view._update_weather()
    weather, forecast, _, _ = jobs.pop()()
    assert weather is model_weather and forecast is paid_forecast


@pytest.mark.parametrize("fast,seconds,due", [(False, 599, False), (False, 600, True),
                                              (True, 299, False), (True, 300, True),
                                              (False, 8 * 3600, True), (False, -30, True)])
def test_visible_forecast_refreshes_after_elapsed_wall_time(view, monkeypatch, fast, seconds, due):
    config.pro_settings["auto_refresh"] = fast
    clock = Mock(return_value=10000)
    monkeypatch.setattr(forecast_view, "time", SimpleNamespace(time=clock))
    view.on_show()
    refresh = Mock()
    monkeypatch.setattr(view, "on_show", refresh)
    clock.return_value += seconds
    view._check_date()
    assert refresh.called is due


def test_foreground_failure_recovers_and_old_completion_is_ignored(view, monkeypatch):
    from PySide6.QtCore import Qt
    clock = Mock(return_value=10000)
    monkeypatch.setattr(forecast_view, "time", SimpleNamespace(time=clock))
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append((on_finished, on_error)))
    view.on_show()
    view._update_weather()
    jobs[0][1](OSError("offline"))
    assert view._weather_retry
    monkeypatch.setattr(view, "isVisible", lambda: True)
    monkeypatch.setattr(view, "on_show", view._update_weather)
    view._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert len(jobs) == 2
    clock.return_value += 7200
    view._on_app_state(Qt.ApplicationState.ApplicationActive)
    assert len(jobs) == 3
    jobs[2][0](({"clouds": {"all": 11}}, {"list": []}, None, {}))
    jobs[1][0](({"clouds": {"all": 99}}, {"list": []}, None, {}))
    assert not view._weather_retry
    assert view.condition_labels["云量"].text() == "11%"


def test_light_pollution_recomputes_score_using_cached_weather(view, monkeypatch):
    import time
    config.light_pollution = "城市"
    view.on_show()
    view._weather_cache_key = forecast_view._weather_key()
    view._weather_cache = {"clouds": {"all": 10}}
    view._weather_cache_time = time.time()
    view._env_cache = {"sun_alt": -40}
    submit = Mock(side_effect=AssertionError("raw observations are still fresh"))
    monkeypatch.setattr(background_worker, "run_in_background", submit)
    view._update_weather()
    old_score = view.gauge._value
    config.light_pollution = "暗空区"
    monkeypatch.setattr(forecast_view, "safe_single_shot", lambda ms, fn: view._update_weather())
    view._check_date()
    assert view.gauge._value == old_score + 25
    submit.assert_not_called()
