from datetime import datetime, timedelta, timezone

import pytest
from PySide6.QtWidgets import QApplication

from app.api.glow_events import GlowEvent
from app.api.glow_forecast import GlowForecast
from app.config import config
from app.widgets import glow_card


@pytest.fixture
def forecast_card(monkeypatch):
    app = QApplication.instance() or QApplication([])
    card = glow_card.GlowCard()
    clock = [datetime(2026, 11, 24, 8, 0, tzinfo=timezone(timedelta(hours=8)))]
    monkeypatch.setattr(glow_card, "site_now", lambda: clock[0])
    jobs = []
    monkeypatch.setattr(glow_card.background_worker, "run_in_background",
                        lambda fn, on_finished, on_error: jobs.append((fn, on_finished, on_error)))
    yield card, clock, jobs
    app.processEvents()


def test_active_sunrise_local_time_partial_failure_and_rollover(forecast_card, monkeypatch):
    card, clock, jobs = forecast_card
    rises = [clock[0] - timedelta(minutes=10), clock[0] + timedelta(hours=24)]
    sets = clock[0] + timedelta(hours=10)

    def events(lat, lon, start):
        rise = next(t for t in rises if t >= start)
        return {"sunrise": GlowEvent("sunrise", rise.astimezone(timezone.utc), 105),
                "sunset": GlowEvent("sunset", sets, 241)}

    def assess(lat, lon, time, azimuth):
        if azimuth == 241:
            raise OSError("offline")
        return GlowForecast("高", "预计可见中高云。", "观测点低云 10%")

    monkeypatch.setattr(glow_card, "next_glow_events", events)
    monkeypatch.setattr(glow_card, "forecast_glow", assess)
    card.refresh()
    card.refresh()
    assert len(jobs) == 1
    fetch, done, _ = jobs.pop()
    done(fetch())
    rise_title, rise_text = card.rows["sunrise"]
    assert "观赏潜力高" in rise_title.text()
    assert "11-24 07:50 日出" in rise_text.text()
    assert "07:30–08:10" in rise_text.text() and "东方（105°）" in rise_text.text()
    assert "观测点低云 10%" in rise_text.toolTip()
    assert "资料不足" in card.rows["sunset"][0].text() and "11-24 18:00 日落" in card.rows["sunset"][1].text()
    assert not card.retry.isHidden()
    card.retry.click()
    fetch, done, _ = jobs.pop()
    done(fetch())
    clock[0] += timedelta(minutes=10)
    card.refresh()
    fetch, done, _ = jobs.pop()
    done(fetch())
    assert "11-25 08:00 日出" in rise_text.text()


def test_site_change_late_result_polar_and_retry(forecast_card):
    card, clock, jobs = forecast_card
    card.refresh()
    old = jobs.pop()
    config.latitude += 1
    card.refresh()
    current = jobs.pop()
    current[2](RuntimeError())
    assert not card.retry.isHidden() and "暂时无法" in card.rows["sunset"][1].text()
    old[1]({"sunrise": (None, None), "sunset": (None, None)})
    assert "暂时无法" in card.rows["sunrise"][1].text()
    card.retry.click()
    jobs.pop()[1]({"sunrise": (None, None), "sunset": (None, None)})
    assert "没有日出" in card.rows["sunrise"][1].text()
    assert "没有日落" in card.rows["sunset"][1].text()
    assert card.retry.isHidden()
    card.refresh()
    assert not jobs


def test_window_across_local_midnight():
    tz = timezone(timedelta(hours=2))
    event = GlowEvent("sunrise", datetime(2026, 6, 3, 22, 5, tzinfo=timezone.utc), 8)
    text = glow_card._event_detail("sunrise", event, tz)
    assert "06-04 00:05 日出" in text and "06-03 23:45–06-04 00:25" in text
