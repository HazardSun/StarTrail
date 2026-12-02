from datetime import datetime, timedelta, timezone

import pytest

from app.api import glow_forecast as glow


EVENT = datetime(2026, 11, 25, 7, 30, tzinfo=timezone(timedelta(hours=8)))
START = int(EVENT.replace(minute=0).timestamp())


def forecast_rows():
    rows = []
    for i in range(4):
        row = {
            "hourly_units": dict(glow._UNITS),
            "hourly": {"time": [START, START + 3600], "cloud_cover_low": [10, 10],
                       "cloud_cover_mid": [50, 50], "cloud_cover_high": [30, 30],
                       "visibility": [18000, 18000], "precipitation_probability": [95, 10]},
        }
        if i:
            row["location_id"] = i
        rows.append(row)
    return rows


def run(monkeypatch, rows, event=EVENT):
    monkeypatch.setattr(glow, "cached_get", lambda *args, **kwargs: rows)
    return glow.forecast_glow(30, 120, event, 270)


def test_batch_matches_points_by_id_and_utc_across_midnight(monkeypatch):
    calls = []
    rows = list(reversed(forecast_rows()))
    def get(url, params, **kwargs):
        calls.append(params)
        return rows
    monkeypatch.setattr(glow, "cached_get", get)
    assert glow.forecast_glow(30, 120, EVENT, 270).level == "高"
    [params] = calls
    assert params["start_hour"] == "2026-11-24T23:00"
    assert params["end_hour"] == "2026-11-25T00:00"
    assert len(params["latitude"].split(",")) == 4
    lons = list(map(float, params["longitude"].split(",")))
    assert lons[0] == 120 and lons == sorted(lons, reverse=True)
    rows[2]["hourly"]["cloud_cover_low"] = [85, 85]
    rows[1]["hourly"]["cloud_cover_low"] = [85, 85]
    assert glow.forecast_glow(30, 120, EVENT, 270).level == "低"


def test_time_interpolation_and_exact_time(monkeypatch):
    rows = forecast_rows()
    # 原顺序倒置，23:00 的能见度低；23:30 的线性估值为 11500 米。
    for r in rows:
        r["hourly"]["visibility"] = [3000, 20000]
        for array in r["hourly"].values():
            array.reverse()
    assert run(monkeypatch, rows).level == "高"
    assert run(monkeypatch, rows, EVENT.replace(minute=0)).level == "低"
    rows[0]["hourly"]["cloud_cover_mid"][0] = None
    assert run(monkeypatch, rows).level == "资料不足"
    assert run(monkeypatch, rows, EVENT.replace(minute=0)).level == "低"


def test_absence_units_and_local_precipitation(monkeypatch):
    rows = forecast_rows()
    rows[0]["hourly"]["precipitation_probability"] = [0, 90]
    assert run(monkeypatch, rows).level == "低"
    rows[0]["hourly"]["precipitation_probability"] = [0, None]
    assert run(monkeypatch, rows).level == "中"
    assert "缺测" in run(monkeypatch, rows).reason
    rows[1]["hourly_units"]["cloud_cover_high"] = "okta"
    assert run(monkeypatch, rows).level == "资料不足"
    assert run(monkeypatch, forecast_rows()[:2]).level == "资料不足"


@pytest.mark.parametrize("invalid", [False, -1, 101, float("nan"), None])
def test_bad_cloud_data_is_never_clear_sky(monkeypatch, invalid):
    rows = forecast_rows()
    rows[3]["hourly"]["cloud_cover_low"][0] = invalid
    assert run(monkeypatch, rows).level == "资料不足"


def test_clear_sky_and_sparse_low_cloud(monkeypatch):
    rows = forecast_rows()
    for row in rows:
        for field in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"):
            row["hourly"][field] = [0, 0]
    assert run(monkeypatch, rows).level == "低"
    rows[0]["hourly"]["cloud_cover_low"] = [25, 25]
    assert run(monkeypatch, rows).level == "中"


def test_distant_clouds_and_sample_details(monkeypatch):
    rows = forecast_rows()
    rows[2]["hourly"]["cloud_cover_mid"] = [92, 92]
    rows[3]["hourly"]["cloud_cover_mid"] = [86, 86]
    result = run(monkeypatch, rows)
    assert result.level == "中" and "远处中云密集" in result.reason
    assert "60 km　10% / 92% / 30%" in result.details
    assert "120 km　10% / 86% / 30%" in result.details
    assert "本地能见度 18.0 km · 小时降水概率 10%" in result.details
    rows[2]["hourly"]["cloud_cover_mid"] = [None, None]
    rows[3]["hourly"]["cloud_cover_mid"] = [None, None]
    result = run(monkeypatch, rows)
    assert result.level == "中" and "远处中云资料不全" in result.reason
    assert "60 km　10% / — / 30%" in result.details


def test_fast_changing_clouds_avoid_false_precision_between_hours(monkeypatch):
    rows = forecast_rows()
    rows[0]["hourly"]["cloud_cover_high"] = [0, 90]
    result = run(monkeypatch, rows)
    assert result.level == "中" and "整点云量变化大" in result.reason
    assert "0 km（观测点）　10% / 50% / 45%" in result.details
    assert run(monkeypatch, rows, EVENT.replace(minute=0)).level == "高"


def test_data_failures(monkeypatch):
    with pytest.raises(ValueError, match="暂不可用"):
        run(monkeypatch, {"error": "timeout"})
    rows = forecast_rows()
    rows[3]["location_id"] = 1
    with pytest.raises(ValueError, match="位置编号"):
        run(monkeypatch, rows)
    rows = forecast_rows()
    rows[0]["hourly"]["time"] = [START, START]
    with pytest.raises(ValueError, match="有效时刻"):
        run(monkeypatch, rows)
    rows[0]["hourly"]["time"] = [START - 3600, START + 7200]
    assert run(monkeypatch, rows).level == "资料不足"


def test_date_line_and_high_latitude():
    points = glow._sample_points(0, 179.9, 90)
    assert points[-1][0] == pytest.approx(0)
    assert points[-1][1] == pytest.approx(-179.0208, abs=0.001)
    assert glow._sample_points(90, 170, 0)[-1][0] == pytest.approx(88.9208, abs=0.001)
    with pytest.raises(ValueError):
        glow.forecast_glow(30, 120, EVENT.replace(tzinfo=None), 90)
    with pytest.raises(ValueError):
        glow.forecast_glow(95, 120, EVENT, 90)
