import math
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from app.api import cloud_map as api
from app.config import config
from app.core import background_worker
from app.widgets.cloud_map import CloudMapCard


START = datetime(2026, 11, 18, 23, tzinfo=timezone.utc)


def distance(a, b):
    lat, lat2 = math.radians(a[0]), math.radians(b[0])
    h = math.sin((lat2 - lat) / 2)**2
    h += math.cos(lat) * math.cos(lat2) * math.sin(math.radians(b[1] - a[1]) / 2)**2
    return 2 * api.EARTH_RADIUS_KM * math.asin(math.sqrt(h))


@pytest.mark.parametrize("lat,lon", [(52.52, 13.41), (12, 179.99), (-74, -179.99),
                                    (89.99, 120), (90, 90), (-90, 180)])
def test_geographic_grid_scale_and_viewport_bounds(lat, lon):
    points = api.sample_points(lat, lon)
    assert len(set(points)) == len(points) == 25
    assert points[12] == (lat, lon)
    for i, p in enumerate(points):
        assert -90 <= p[0] <= 90 and -180 <= p[1] <= 180
        expected = math.hypot(i // 5 - 2, i % 5 - 2) * 25
        assert distance((lat, lon), p) == pytest.approx(expected, abs=1e-7)
    if (lat, lon) == (12, 179.99):
        assert points[13][1] < -179
    q = parse_qs(urlparse(api.worldview_url(lat, lon, date(2026, 1, 2))).query)
    west, south, east, north = map(float, q["v"][0].split(","))
    assert -180 <= west <= lon <= east <= 180 and west < east
    assert -90 <= south <= lat <= north <= 90 and south < north
    assert q["p"] == ["geographic"] and q["t"] == ["2026-01-02-T00:00:00Z"]


def test_batch_aligns_location_id_and_utc_hour_and_preserves_holes(monkeypatch):
    a = int(START.timestamp())
    body = [
        {"location_id": 2, "hourly_units": {"cloud_cover": "%"},
         "hourly": {"time": [a + 3600, a], "cloud_cover": [16, 100]}},
        {"hourly_units": {"cloud_cover": "%"},
         "hourly": {"time": [a, a + 3600, a + 7200], "cloud_cover": [0, None, -4]}},
        {"location_id": 3, "hourly_units": {"cloud_cover": "oktas"},
         "hourly": {"time": [a], "cloud_cover": [4]}},
    ]
    session = Mock()
    session.get.return_value.json.return_value = body
    monkeypatch.setattr(api, "get_session", lambda: session)
    data = api.fetch_cloud_map(0, 179.99, START.astimezone(timezone(timedelta(hours=8))))
    params = session.get.call_args.kwargs["params"]
    assert params["start_hour"] == "2026-11-18T23:00" and params["end_hour"] == "2026-11-19T05:00"
    assert len(params["latitude"].split(",")) == len(params["longitude"].split(",")) == 25
    assert data.frames[0][:4] == (0, None, 100, None)
    assert data.frames[1][:4] == (None, None, 16, None)
    assert data.frames[2] == (None,) * 25
    session.get.return_value.json.return_value = []
    with pytest.raises(ValueError, match="无有效云量"):
        api.fetch_cloud_map(0, 0, START)


def test_card_hours_failure_retry_and_location_change(monkeypatch):
    app = QApplication.instance() or QApplication([])
    jobs = []
    monkeypatch.setattr(background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append((on_finished, on_error)))
    card = CloudMapCard()
    config.latitude, config.longitude = 12, 13
    card.refresh()
    card.refresh()
    assert len(jobs) == 1
    config.longitude = 14
    card.refresh()
    jobs[1][1](OSError())
    assert "暂不可用" in card.status.text() and not card.retry.isHidden()
    card.retry.click()
    assert len(jobs) == 3
    frames = ((0,) * 25, (100,) * 24 + (None,))
    current = api.CloudMap(api.sample_points(12, 14), (START, START + timedelta(hours=1)), frames)
    jobs[2][0](current)
    jobs[0][1](OSError())
    assert "25/25" in card.status.text() and card.cells[12].text() == "0%"
    card.hour.setCurrentIndex(1)
    assert card.cells[12].text() == "100%" and card.cells[24].text() == "—"
    assert "24/25" in card.status.text()
    config.utc_offset_minutes = -420
    card.refresh()
    assert len(jobs) == 3 and card.hour.currentIndex() == 1
    assert "-0700" in card.hour.currentText()
    app.processEvents()
