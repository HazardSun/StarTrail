import math
import time
from unittest.mock import Mock

import pytest

from app.api import adsb_api, weather_api
from app.config import config


def state(icao="abc123", lat=10.0, lon=180.0):
    return [icao, "TEST", "", None, None, lon, lat, 10000, False, 200, 90, 0]


@pytest.fixture(autouse=True)
def aircraft_cache(monkeypatch):
    for key, value in (("AIRCRAFT_CACHE", []), ("AIRCRAFT_CACHE_KEY", None),
                       ("AIRCRAFT_CACHE_TIME", 0), ("AIRCRAFT_STATUS", "idle"),
                       ("AIRCRAFT_REG_CACHE", {})):
        monkeypatch.setattr(adsb_api, key, value)


@pytest.mark.parametrize("observer_lon", [-180, -179.5, 179.5, 180])
def test_dateline_query_merges_both_halves(monkeypatch, observer_lon):
    config.latitude, config.longitude = 10, observer_lon
    first = state("abc001", lon=179.95)
    second = state("abc002", lon=-179.95)
    query = Mock(side_effect=[{"states": [first]}, {"states": [second, first]}])
    monkeypatch.setattr(adsb_api, "cached_get", query)
    assert [a["icao"] for a in adsb_api.fetch_aircraft()] == ["abc001", "abc002"]
    bounds = [call.kwargs["params"] for call in query.call_args_list]
    assert len(bounds) == 2
    for box in bounds:
        assert -180 <= box["lomin"] < box["lomax"] <= 180
    assert sum(b["lomax"] - b["lomin"] for b in bounds) == pytest.approx(4)
    assert min(b["lomin"] for b in bounds) == -180
    assert max(b["lomax"] for b in bounds) == 180


@pytest.mark.parametrize("lat", [-90, 89.7, 90])
def test_polar_bounds_are_valid(monkeypatch, lat):
    config.latitude, config.longitude = lat, -30
    query = Mock(return_value={"states": None})
    monkeypatch.setattr(adsb_api, "cached_get", query)
    assert adsb_api.fetch_aircraft() == []
    bounds = query.call_args.kwargs["params"]
    assert -90 <= bounds["lamin"] < bounds["lamax"] <= 90
    assert adsb_api.get_aircraft_status() == "empty"


def test_failed_dateline_half_is_retried(monkeypatch):
    config.latitude, config.longitude = 10, 180
    query = Mock(side_effect=[{"error": "timeout"}, {"states": [state()]},
                              {"states": None}, {"states": [state()]}])
    monkeypatch.setattr(adsb_api, "cached_get", query)
    assert len(adsb_api.fetch_aircraft()) == 1
    assert adsb_api.get_aircraft_status() == "error"
    assert len(adsb_api.fetch_aircraft()) == 1
    assert adsb_api.get_aircraft_status() == "ok"
    assert query.call_count == 4


def test_values_on_chart_are_finite(monkeypatch):
    config.latitude, config.longitude = 10, 20
    good = state(lat=10, lon=20)
    good[7] = "10000"
    states = [good]
    for index, value in ((5, 181), (6, 91), (7, math.inf), (9, math.nan),
                         (10, "NaN"), (11, 1e308)):
        row = state("bad" + str(index), lat=10, lon=20)
        row[index] = value
        states.append(row)
    monkeypatch.setattr(adsb_api, "cached_get", Mock(return_value={"states": states}))
    chart = adsb_api.fetch_aircraft()
    assert [row["icao"] for row in chart] == ["abc123"]
    assert chart[0]["altitude_ft"] == pytest.approx(32808)
    assert all(math.isfinite(v) for v in chart[0].values() if isinstance(v, float))


def test_callsign_does_not_identify_an_aircraft_model(monkeypatch):
    config.latitude, config.longitude = 10, 20
    row = state(lat=10, lon=20)
    row[1] = "KLM123"
    row[2] = "Netherlands"
    monkeypatch.setattr(adsb_api, "cached_get", Mock(return_value={"states": [row]}))
    chart = adsb_api.fetch_aircraft()
    assert "按呼号推测" in chart[0]["airline"]
    assert not chart[0]["model"]
    registry = {"mode_s": "ABC123", "registration": "TEST", "type": "777 36NER",
                "manufacturer": "Boeing", "icao_type": "B77W", "registered_owner": "Lessor"}
    query = Mock(return_value={"response": {"aircraft": registry}})
    monkeypatch.setattr(adsb_api, "cached_get", query)
    adsb_api.fetch_aircraft_registrations(chart)
    assert chart[0]["model"] == "Boeing 777 36NER"
    assert chart[0]["aircraft_type"] == "B77W"
    assert chart[0]["registered_owner"] == "Lessor"
    assert "按呼号推测" in chart[0]["airline"]
    other = [{"icao": "ABC123"}, {"icao": "abc122"}]
    adsb_api.apply_cached_aircraft_identities(other)
    assert other[0]["model"] == chart[0]["model"]
    assert other[1] == {"icao": "abc122"}
    query.assert_called_once()


@pytest.mark.parametrize("primary", [
    {"error": "http_error", "code": 404}, {"error": "timeout"},
    {"response": {"aircraft": {"mode_s": "999999", "type": "Wrong aircraft"}}},
    {"response": {"aircraft": {"mode_s": "40621d", "registration": "G-STBC", "type": "N/A"}}},
    {},
])
def test_aircraft_identity_falls_back_to_exact_hexdb_record(monkeypatch, primary):
    record = {"hex": "40621D", "registration": "G-STBC", "type": "Boeing 777 36NER",
              "manufacturer": "Boeing", "icao_type_code": "B77W"}
    query = Mock(side_effect=[primary, record])
    monkeypatch.setattr(adsb_api, "cached_get", query)
    info = adsb_api.lookup_aircraft_identity(" 40621D ")
    assert info["aircraft_model"] == "Boeing 777 36NER"
    assert info["identity_source"] == "HexDB"
    assert info["identity_status"] == "ok"
    assert info["registration"] == "G-STBC"
    assert [c.args[0] for c in query.call_args_list] == [
        "https://api.adsbdb.com/v0/aircraft/40621d", "https://hexdb.io/api/v2/aircraft/40621d"]
    info.clear()
    assert adsb_api.lookup_aircraft_identity("40621d")["aircraft_type"] == "B77W"
    assert query.call_count == 2


@pytest.mark.parametrize(("registration", "expected_code"), [("G-STBC", "B77W"), ("DIFFERENT", None)])
def test_partial_registry_type_follows_the_same_registration(monkeypatch, registration, expected_code):
    primary = {"response": {"aircraft": {"mode_s": "40621d", "registration": "G-STBC", "icao_type": "B77W"}}}
    secondary = {"hex": "40621D", "registration": registration, "type": "777 36NER", "manufacturer": "Boeing"}
    monkeypatch.setattr(adsb_api, "cached_get", Mock(side_effect=[primary, secondary]))
    identity = adsb_api.lookup_aircraft_identity("40621D")
    assert identity["model"] == "Boeing 777 36NER"
    assert identity.get("aircraft_type") == expected_code


@pytest.mark.parametrize(("primary", "secondary", "status"), [
    ({"error": "http_error", "code": 404}, {"error": "http_error", "code": 404}, "not_found"),
    ({"error": "http_error", "code": 404}, {"error": "http_error", "code": 503}, "unavailable"),
    (OSError("network unavailable"), {"error": "timeout"}, "unavailable"),
    ({"response": {"aircraft": {}}}, {"hex": "999999", "type": "wrong"}, "unavailable"),
])
def test_unknown_and_unavailable_aircraft_can_be_retried(monkeypatch, primary, secondary, status):
    query = Mock(side_effect=[primary, secondary, {"response": {"aircraft": {
        "mode_s": "ABC123", "type": "737-800", "manufacturer": "Boeing"}}}])
    monkeypatch.setattr(adsb_api, "cached_get", query)
    now = [10]
    monkeypatch.setattr(adsb_api.time, "monotonic", lambda: now[0])
    assert adsb_api.lookup_aircraft_identity("abc123") == {"identity_status": status}
    assert adsb_api.lookup_aircraft_identity("ABC123") == {"identity_status": status}
    assert query.call_count == 2
    now[0] += 301
    assert adsb_api.lookup_aircraft_identity("abc123")["model"] == "Boeing 737-800"


@pytest.mark.parametrize("placeholder", ["Unknown", "未知", "----"])
def test_designator_without_registration_is_usable_and_invalid_addresses_are_local(monkeypatch, placeholder):
    query = Mock(side_effect=[
        {"response": {"aircraft": {"mode_s": "ABC123", "icao_type": "B738",
                                   "manufacturer": "Boeing", "type": placeholder}}},
        {"error": "http_error", "code": 404},
    ])
    monkeypatch.setattr(adsb_api, "cached_get", query)
    for bad in ("~abc123", "abcdef01", "KLM123", None, " ", "abc/12"):
        assert adsb_api.lookup_aircraft_identity(bad) == {"identity_status": "not_found"}
    query.assert_not_called()
    result = adsb_api.lookup_aircraft_identity("abc123")
    assert result == {"identity_source": "ADSBDB", "identity_status": "ok", "aircraft_type": "B738"}


def test_rain_uses_only_valid_future_entries_in_requested_window():
    now = time.time()
    stale = {"dt": now - 7200, "pop": 1, "weather": [{"main": "Snow"}]}
    future = {"dt": now + 14400, "pop": "0.7", "rain": {"3h": 2}, "snow": None}
    beyond = {"dt": now + 28 * 3600, "pop": 1}
    result = weather_api.check_precipitation({"list": [stale, beyond, None, future]})
    assert result == {"has_precip": True, "prob": 70, "desc": "有降雨 (70%) 2.0mm"}
    assert weather_api.check_precipitation({"list": [stale]})["desc"] == "暂无预报"


def test_malformed_conditions_do_not_invent_clean_air(monkeypatch):
    reply = {"list": [{"components": {"pm2_5": "nan", "pm10": 18.0}}]}
    monkeypatch.setattr(weather_api, "cached_get", Mock(return_value=reply))
    assert weather_api.get_air_pollution(api_key="fixture") == {"pm10": 18.0}
    conditions = {"rain": {"1h": None}, "main": {"temp": "10", "humidity": "50"}}
    _, _, _, items = weather_api.calc_stargazing_index(conditions, pop=float("nan"))
    assert next(row[1] for row in items if row[0] == "大气透明度") == "未获取"
    assert weather_api.calc_dew_point(-243.12, 55) is None
