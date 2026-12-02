"""观测点下一场朝霞与晚霞的观赏条件。"""
from datetime import timedelta, timezone

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton
from shiboken6 import isValid

from app.api.glow_events import next_glow_events
from app.api.glow_forecast import GlowForecast, forecast_glow
from app.config import config
from app.core import background_worker
from app.core.time_utils import site_now
from app.theme import Theme
from app.widgets.glass_card import GlassCard


_EVENTS = {"sunrise": ("朝霞", "日出"), "sunset": ("晚霞", "日落")}
_DIRECTIONS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
_MARGIN = timedelta(minutes=20)


def _fetch(lat, lon, now):
    # 搜索略早于当前的事件，日出或日落之后仍能查看本场的观察窗口。
    start = (now.astimezone(timezone.utc) - _MARGIN + timedelta(microseconds=1)).astimezone(now.tzinfo)
    events = next_glow_events(lat, lon, start)
    results = {}
    for kind, event in events.items():
        forecast = None
        if event is not None:
            try:
                forecast = forecast_glow(lat, lon, event.time, event.azimuth)
            except Exception:
                forecast = GlowForecast("资料不足", "暂时无法取得此时段的分层天气预报。")
        results[kind] = event, forecast
    return results


def _event_detail(kind, event, tz):
    instant = event.time.astimezone(timezone.utc)
    local = instant.astimezone(tz)
    start, end = (t.astimezone(tz) for t in (instant - _MARGIN, instant + _MARGIN))
    fmt = "%H:%M" if start.date() == end.date() else "%m-%d %H:%M"
    if start.utcoffset() != end.utcoffset():
        fmt += " %z"
    az = round(event.azimuth) % 360
    direction = _DIRECTIONS[int((event.azimuth + 22.5) // 45) % 8]
    return (f"{local:%m-%d %H:%M} {_EVENTS[kind][1]} · 太阳在{direction}方（{az}°）"
            f"\n建议留意 {start.strftime(fmt)}–{end.strftime(fmt)}")


class GlowCard(GlassCard):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.set_title("朝霞与晚霞 · 火烧云预报")
        self.rows = {}
        for kind, (name, _) in _EVENTS.items():
            heading = QLabel(name)
            heading.setFont(Theme.font(15, bold=True))
            details = QLabel("正在等待预报…")
            details.setTextFormat(Qt.TextFormat.PlainText)
            details.setWordWrap(True)
            self.content_layout().addWidget(heading)
            self.content_layout().addWidget(details)
            self.rows[kind] = heading, details
        self.retry = QPushButton("重新获取火烧云预报")
        self.retry.clicked.connect(lambda: self.refresh(force=True))
        self.retry.hide()
        self.content_layout().addWidget(self.retry)
        credit = QLabel('观测点当地时间 · <a href="https://open-meteo.com/">Open-Meteo</a> 分层预报'
                        ' · 观赏潜力按条件分级，实际霞色随云况变化。')
        credit.setFont(Theme.caption())
        credit.setOpenExternalLinks(True)
        credit.setWordWrap(True)
        self.content_layout().addWidget(credit)
        self._site = self._request = None
        self._checked = self._expires = 0.0

    def refresh(self, force=False):
        if not isValid(self):
            return
        now = site_now()
        stamp = now.timestamp()
        site = (config.latitude, config.longitude, now.tzinfo)
        if site == self._site:
            if self._request is not None or (not force and self._checked <= stamp < self._expires):
                return
        self._site = site
        token = self._request = object()
        self._checked = self._expires = stamp
        for kind, (heading, details) in self.rows.items():
            heading.setText(_EVENTS[kind][0])
            details.setText("正在获取预报…")
            details.setToolTip("")
        self.retry.hide()

        def current():
            if not isValid(self) or self._request is not token:
                return False
            self._request = None
            return site == (config.latitude, config.longitude, site_now().tzinfo)

        def ready(results):
            if not current():
                return
            ends = [event.time.timestamp() + _MARGIN.total_seconds()
                    for event, _ in results.values() if event is not None]
            if ends and min(ends) <= site_now().timestamp():
                self.refresh(force=True)
                return
            retry = False
            for kind, (event, forecast) in results.items():
                heading, details = self.rows[kind]
                name, crossing = _EVENTS[kind]
                if event is None:
                    details.setText(f"预报时段内没有{crossing}。")
                    continue
                level = forecast.level
                summary = "资料不足" if level == "资料不足" else f"观赏潜力{level}"
                heading.setText(f"{name} · {summary}")
                details.setText(_event_detail(kind, event, now.tzinfo) + "\n" + forecast.reason)
                details.setToolTip(forecast.details)
                retry |= level == "资料不足"
            self.retry.setVisible(retry)
            self._expires = min([stamp + (300 if retry else 1800), *ends])

        def failed(_error):
            if current():
                for _, details in self.rows.values():
                    details.setText("暂时无法取得日出日落资料。")
                self.retry.show()
                self._expires = stamp + 300

        background_worker.run_in_background(lambda: _fetch(*site[:2], now),
                                            on_finished=ready, on_error=failed)
