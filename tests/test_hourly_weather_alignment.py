from datetime import datetime, timedelta, timezone

from app.api import astronomy_api, atmosphere_api, client
from app.api import stargazing_forecast as hourly
from app.config import config


START = datetime(2026, 8, 10, 12, tzinfo=timezone.utc)


def sample(i=0, cloud=10):
    return {"time": START + timedelta(hours=i), "cloud": cloud, "wind_ms": 2,
            "gust_ms": 3, "humidity": 50, "temp_c": 18, "dew_c": 2,
            "visibility_m": 12000, "pop": 0, "cloud_low": None,
            "cloud_mid": None, "cloud_high": None}


def test_hourly_contract_uses_metres_per_second_and_preserves_missing_fields(monkeypatch):
    calls = []
    def reply(url, params, **kwargs):
        calls.append(params)
        return {"hourly": {"time": [START.timestamp(), None, (START + timedelta(hours=1)).timestamp()],
                           "cloud_cover": [0, 20, 102], "wind_speed_10m": [3, 4, False],
                           "visibility": [-50], "temperature_2m": [float("nan")]}}
    monkeypatch.setattr(client, "cached_get", reply)
    monkeypatch.setattr(hourly, "_HOURLY_CACHE", {})
    result = hourly.get_hourly_forecast(52, 13, 6)
    assert calls[0]["wind_speed_unit"] == "ms" and calls[0]["timeformat"] == "unixtime"
    assert result[0]["time"] == START and result[0]["cloud"] == 0 and result[0]["wind_ms"] == 3
    assert result[0]["visibility_m"] is result[0]["temp_c"] is None
    assert result[1]["cloud"] is result[1]["wind_ms"] is None
    result[0]["cloud"] = 95
    assert hourly.get_hourly_forecast(52, 13, 24)[0]["cloud"] == 0 and len(calls) == 1


def test_interval_ending_fields_align_by_time_across_gaps(monkeypatch):
    offsets = [1, 0, 3, 4]
    data = {"hourly": {"time": [(START + timedelta(hours=i)).timestamp() for i in offsets],
                       "cloud_cover": [45, 12, 3, 4], "wind_speed_10m": [5, 2, 3, 4],
                       "precipitation_probability": [100, 0, 70, 60],
                       "wind_gusts_10m": [14, 3, 10, 11]}}
    requests = []
    def reply(url, params, **_):
        requests.append(params["forecast_hours"])
        return data
    monkeypatch.setattr(client, "cached_get", reply)
    monkeypatch.setattr(hourly, "_HOURLY_CACHE", {})
    rows = hourly.get_hourly_forecast(12, 45, 36)
    assert requests == [37]
    assert [r["cloud"] for r in rows] == [12, 45, 3, 4]
    assert [r["pop"] for r in rows] == [100, None, 60, None]
    assert [r["gust_ms"] for r in rows] == [14, None, 11, None]
    picked = hourly.forecast_at(rows, START + timedelta(minutes=35))
    assert picked["pop"] == 100 and hourly.hourly_weather(picked)["wind"] == {"speed": 2, "gust": 14}


def test_current_and_future_precipitation_obey_interval_boundaries(monkeypatch):
    from app.api import weather_api
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START
    monkeypatch.setattr(weather_api, "datetime", Clock)
    start = START.timestamp()
    model = {"interval_hours": 1, "list": [{"dt": start, "pop": .95},
                                            {"dt": start + 3600, "pop": .2}]}
    assert weather_api.current_precipitation_probability(model, start) == .2
    assert weather_api.check_precipitation(model, 1)["prob"] == 20
    forecast = {"list": [{"dt": start + 3 * 3600, "pop": .85, "rain": {"3h": 4}},
                         {"dt": start + 5 * 3600, "pop": .99}]}
    result = weather_api.check_precipitation(forecast, 2)
    assert result["has_precip"] and result["prob"] == 85
    assert "4.0mm" in result["desc"] and "完整预报时段" in result["desc"]


def test_dry_forecast_needs_continuous_coverage(monkeypatch):
    from app.api import weather_api
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return START
    monkeypatch.setattr(weather_api, "datetime", Clock)
    def span(*hours):
        rows = [{"dt": START.timestamp() + h * 3600, "pop": 0} for h in hours]
        return weather_api.check_precipitation({"interval_hours": 1, "list": rows}, 3)
    assert span(3, 1, 2)["desc"] == "无降水"
    assert span(1, 3)["partial"] and "待确认" in span(1, 3)["desc"]
    assert span(1, 2, 2)["partial"]


def test_overlapping_or_missing_cloud_layers_do_not_invent_an_overcast_sky():
    from app.api.weather_api import calc_stargazing_index
    weather = {"clouds": {"all": 60}, "cloud_low": 60, "cloud_mid": 60, "cloud_high": 60}
    score, _, _, breakdown = calc_stargazing_index(weather, light_pollution=0)
    assert score == 75 and not any(key == "云量封顶" for key, _, _ in breakdown)
    weather["cloud_high"] = None
    score, _, _, breakdown = calc_stargazing_index(weather, light_pollution=0)
    assert score == 75 and ("云量", "60%", "25") in breakdown


def test_hourly_score_uses_one_light_penalty_and_cannot_recommend_a_missing_hour(monkeypatch):
    config.light_pollution = "城市"
    monkeypatch.setattr(hourly, "get_hourly_forecast", lambda *args: [sample(), sample(1, None)])
    dark = lambda t: (-30, -15, None)
    pristine, missing = hourly.build_hourly_index(0, 0, 2, bortle=1, sun_moon=dark)
    city = hourly.build_hourly_index(0, 0, 2, bortle=8, sun_moon=dark)[0]
    assert pristine["score"] == 100 and city["score"] == 72
    assert pristine["best"] and missing["score"] is None and not missing["best"]
    assert astronomy_api.approximate_sun_altitude(89, 0, START) > 0
    assert astronomy_api.approximate_sun_altitude(-89, 0, START) < -6


def test_batched_sky_matches_individual_samples_and_offline_site(monkeypatch):
    import pytest
    sky = astronomy_api.sky
    times = [START + timedelta(hours=i) for i in range(36)]
    site = (config.latitude, config.longitude)
    for moment, (sun, moon, phase) in zip(times, hourly._hourly_ephemeris(*site, times), strict=True):
        assert sun == pytest.approx(sky.get_sun_position(moment)["altitude"], abs=1e-7)
        position = sky.get_moon_position(moment)
        assert moon == pytest.approx(position["altitude"], abs=1e-7)
        assert phase == position["phase"]
    monkeypatch.setattr(sky, "_ensure_loaded", lambda: False)
    north = hourly._hourly_ephemeris(89, 0, times[:1])[0]
    south = hourly._hourly_ephemeris(-89, 0, times[:1])[0]
    assert north[0] > 0 > south[0]
    assert north[1] != south[1] and north[2] == south[2]


def test_atmosphere_shows_model_values_and_gaps(monkeypatch):
    config.api_keys["openweather"] = ""
    monkeypatch.setattr(atmosphere_api, "site_now", lambda: START + timedelta(minutes=53))
    rows = [sample(), sample(1, None), sample(2, 98)]
    monkeypatch.setattr(hourly, "get_hourly_forecast", lambda *a, **k: rows)
    result = atmosphere_api.get_atmosphere_forecast()
    assert "Open-Meteo" in result["current"]["source"] and result["current"]["cloud_pct"] == 10
    points = [h["seeing"] for h in result["hourly"]]
    assert len(points) == 6 and points[0] < points[2] and points[1] is None
    assert points[3:] == [None] * 3
    rows.clear()
    assert atmosphere_api.get_atmosphere_forecast() == {"current": None, "hourly": []}


def test_guide_rates_the_target_hour(monkeypatch):
    # 北京白天 12:00 的指南，目标为当晚 22:00 (UTC 14:00)。
    monkeypatch.setattr(astronomy_api.sky, "get_moon_phase", lambda t: {"phase": 0})
    monkeypatch.setattr(astronomy_api.sky, "get_moon_position", lambda t: {"altitude": -10})
    monkeypatch.setattr(astronomy_api.sky, "get_planet_positions", lambda t: [])
    monkeypatch.setattr(astronomy_api.sky, "get_bright_stars_altaz", lambda *a, **k: [])
    rows = [sample(0, 99), sample(1, 60), sample(2, 3)]
    monkeypatch.setattr(hourly, "get_hourly_forecast", lambda *a, **k: rows)
    noon = START - timedelta(hours=8)
    guide = astronomy_api.get_tonight_guide(noon)
    assert guide["score_known"] and guide["conditions"]["cloud"]["value"] == "3%"
    assert guide["reference_time"].endswith("22:00")
    rows.pop()
    assert not astronomy_api.get_tonight_guide(noon)["score_known"]


def test_light_pollution_keeps_user_setting_without_raster(tmp_path, monkeypatch):
    sampler = hourly.LightPollutionSampler
    config.light_pollution = "乡村"
    monkeypatch.setattr(sampler, "GRID_PATH", tmp_path / "absent.bin")
    monkeypatch.setattr(sampler, "_cache", None)
    for lon in (-180, 120, 180):
        assert sampler.sample(45, lon) == {
            "bortle": None, "sqm": None, "label": "乡村", "approximate": True}
