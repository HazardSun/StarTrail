from collections import Counter
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QScrollArea

from app.api.observing_plan import TargetNight, schedule_targets
from app.api.observing_sites import ObservingSite, site_timezone
from app.config import config


SITE = ObservingSite("奥斯陆市区观测点", 59.91, 10.75, 25, "Europe/Oslo")
DAY = date(2026, 10, 24)
BASE = datetime(2026, 10, 24, 19, tzinfo=timezone.utc)
BEFORE = datetime(2026, 9, 1, tzinfo=timezone.utc)


def row(name, flags, wet=(), unknown=(), *, start=BASE, site=SITE):
    tz = site_timezone(site.zone)
    edges = [(start + timedelta(minutes=10 * i)).astimezone(tz) for i in range(len(flags) + 1)]
    geom = list(map(bool, flags))
    usable = [g and i not in wet and i not in unknown for i, g in enumerate(geom)]
    return TargetNight(site, DAY, {"id": name, "name": name}, edges, [45] * len(flags), [0] * len(flags),
                       geom, usable, [g and i in unknown for i, g in enumerate(geom)], [],
                       40, Counter(), "天文黑夜")


def test_allocates_flexible_target_around_narrow_slot_and_explains_all_omissions():
    rows = [row("flex", [1] * 6), row("early", [1, 1, 1, 0, 0, 0]),
            row("fragmented", [1, 0, 1, 0, 1, 0]), row("weather", [1] * 6, wet=range(6)),
            row("unknown", [1] * 6, unknown=range(6)), row("lost", [1] * 6)]
    plan = schedule_targets(rows, {"flex": 25, "early": 30, "fragmented": 20}, as_of=BEFORE)[0]
    assert [(s.target["id"], s.start.timestamp() - BASE.timestamp(), s.end.timestamp() - s.start.timestamp())
            for s in plan.slots] == [("early", 0, 1800), ("flex", 1800, 1500)]
    reasons = {t["id"]: reason for t, reason in plan.unassigned}
    assert "10 分钟" in reasons["fragmented"] and "天气未通过" in reasons["weather"]
    assert "待确认" in reasons["unknown"] and "其他目标" in reasons["lost"]
    assert plan.exact and not plan.retrospective


def test_each_site_night_is_independent_and_geometry_is_explicit():
    smoky = row("M31", [1] * 4, wet=range(4))
    other_site = replace(SITE, name="第二站点")
    other_night = replace(smoky, day=DAY + timedelta(days=1),
                          edges=[(t.astimezone(timezone.utc) + timedelta(days=1)).astimezone(t.tzinfo)
                                 for t in smoky.edges])
    plans = schedule_targets([smoky, replace(smoky, site=other_site), other_night],
                             {"M31": 22}, "geometry", as_of=BEFORE)
    assert len(plans) == 3 and all(len(p.slots) == 1 for p in plans)
    assert all(p.slots[0].end.timestamp() - p.slots[0].start.timestamp() == 1320 for p in plans)
    with pytest.raises(ValueError):
        schedule_targets([smoky], {"M31": 0}, as_of=BEFORE)


def test_dst_fold_preserves_elapsed_time_and_current_night_skips_elapsed_minutes():
    start = datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc)
    rows = [row("a", [1] * 9, start=start), row("b", [1] * 9, start=start)]
    schedule = schedule_targets(rows, {"a": 40, "b": 45}, as_of=start+timedelta(minutes=3, seconds=22))[0]
    assert len(schedule.slots) == 2
    first, second = schedule.slots
    assert first.start.timestamp() == (start + timedelta(minutes=4)).timestamp()
    assert first.end.timestamp() <= second.start.timestamp()
    assert first.start.utcoffset() != first.end.utcoffset()
    past = schedule_targets(rows, {}, as_of=start + timedelta(days=10))[0]
    assert past.retrospective and past.slots


def test_large_list_schedule_fits_limits_without_overlap():
    rows = [row(f"target{i}", [1] * 6) for i in range(20)]
    plan = schedule_targets(rows, {r.target["id"]: 9 for r in rows}, as_of=BEFORE)[0]
    assert not plan.exact and len(plan.slots) == 6
    assert len(plan.unassigned) == 14
    assert all(a.end <= b.start for a, b in zip(plan.slots, plan.slots[1:]))


def test_workbench_duration_mode_and_scrollable_results(monkeypatch):
    from app.widgets import observing_planner as ui
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(config, "save", lambda: None)
    monkeypatch.setattr(ui, "run_in_background", lambda fn, on_finished, on_error: on_finished(fn()))
    rows = [row("窄天区目标", [1, 1, 1, 0, 0, 0]), row("宽天区目标", [1] * 6, unknown=range(6))]
    scroll = QScrollArea()
    scroll.resize(860, 620)
    scroll.setWidgetResizable(True)
    w = ui.ObservingPlanner()
    scroll.setWidget(w)
    scroll.show()
    app.processEvents()
    w.set_targets([r.target for r in rows])
    w.results = rows
    w._invalidate_schedule()
    scroll.ensureWidgetVisible(w.result_tabs.tabBar())
    w.result_tabs.setCurrentIndex(1)
    app.processEvents()
    w.duration_target.setCurrentIndex(1)
    w.duration_value.setValue(20)
    w.schedule_mode.setCurrentIndex(1)
    w.make_schedule.click()
    assert w.schedule_table.rowCount() == 2
    assert [w.schedule_table.item(i, 4).text() for i in range(2)] == ["窄天区目标", "宽天区目标"]
    assert "仅几何" in w.schedule_status.text()
    w.duration_target.setCurrentIndex(0)
    assert w.duration_value.value() == 30
    w.duration_target.setCurrentIndex(1)
    assert w.duration_value.value() == 20
    for control in (w.duration_value, w.schedule_mode, w.make_schedule, w.schedule_alert, w.schedule_table):
        scroll.ensureWidgetVisible(control)
        app.processEvents()
        assert control.isVisible()
        center = control.mapTo(scroll.viewport(), control.rect().center())
        assert scroll.viewport().rect().contains(center)
    assert scroll.horizontalScrollBar().maximum() == 0
    assert w.schedule_table.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
    w.schedule_mode.setCurrentIndex(0)
    assert w.schedule_table.rowCount() == 0
    w.make_schedule.click()
    assert "天气待确认" in w.schedule_table.item(1, 5).text()
