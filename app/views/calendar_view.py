import math
import re
from datetime import datetime, date, timedelta

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QFrame, QPushButton, QGridLayout, QScrollArea,
                               QSizePolicy, QTabBar)
from PySide6.QtCore import Qt, Signal, QRect, QRectF, QSize, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QFont, QFontMetrics
from shiboken6 import isValid

from app.theme import Theme
from app.config import config
from app.core.time_utils import site_now, site_tz
from app.api.astronomy_api import (sky, EVENT_TYPE_COLORS, get_solar_terms,
                                      get_hemisphere_label, get_visible_hemisphere,
                                      _enrich_static_event)
from app.api.location_api import get_nearby_sites
from app.widgets.ui_kit import SegmentedControl

def _site_today():
    return site_now().date()

def _calendar_context():
    return _site_today(), site_tz(), config.latitude, config.longitude


CELL_SIZE = 72
HEADER_HEIGHT = 36
WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


class CalendarCell(QWidget):
    """单日格子：日期 + 事件类型圆点 + 悬浮提示。"""
    clicked = Signal(int)

    def __init__(self, day, is_today, is_current_month, parent=None):
        super().__init__(parent)
        self.day = day
        self.is_today = is_today
        self.is_current_month = is_current_month
        self.is_selected = False
        self.events = []
        self._rendered = []
        self._extra = 0
        self._hover = False
        # 最小宽度 52：保证 7 列日历在 1100px 最小窗口下不被裁切
        self.setMinimumSize(52, 62)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

    def set_events(self, events):
        self.events = events or []
        self._rendered = []
        for e in self.events[:3]:
            detail = e.get("detail", "") or ""
            m = re.search(r"(?:食甚|朔|望)\s*(\d{1,2}:\d{2})", detail)
            self._rendered.append({
                "title": e["title"],
                "type": e["type"],
                "time": m.group(1) if m else None,
            })
        if self.events:
            tips = []
            for e in self.events[:6]:
                d = e.get("detail", "") or ""
                tips.append(f"· {e['title']}" + (f"｜{d[:40]}" if d else ""))
            self.setToolTip(f"{self.day}日\n" + "\n".join(tips))
        else:
            self.setToolTip("")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        r = 10

        # ── 背景（透明为主，不再填纯黑） ──
        if self.is_selected:
            # 选中态：极淡的 accent 底色 + 圆角
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(Theme.qcolor(Theme.ACCENT, 18)))
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), r, r)
        elif self._hover and self.is_current_month:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(Theme.qcolor(Theme.BG_ELEVATED)))
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), r, r)
        # else: 完全透明，透出容器背景

        # ── 选中描边 ──
        if self.is_selected:
            pen = QPen(Theme.qcolor(Theme.ACCENT, 140), 1.5)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), r, r)

        # ── 今日日期圆点标记（左侧小圆点，不挡数字） ──
        if self.is_today and not self.is_selected:
            dot_color = QColor(Theme.ACCENT)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(dot_color))
            painter.drawEllipse(QRectF(10, 10, 8, 8))

        # ── 日期数字 ──
        painter.setFont(Theme.font(14, bold=self.is_today or self.is_selected))
        if self.is_today or self.is_selected:
            painter.setPen(QPen(QColor(Theme.ACCENT)))
        else:
            c = Theme.TEXT_PRIMARY if self.is_current_month else Theme.TEXT_MUTED
            painter.setPen(QPen(QColor(c)))
        num_x = 24 if self.is_today and not self.is_selected else 12
        num_rect = QRectF(num_x, 7, 34, 22)
        painter.drawText(
            num_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            str(self.day),
        )

        # ── 事件文字行 ──
        if self._rendered:
            font = Theme.tiny()
            fm = QFontMetrics(font)
            line_h = 15
            max_w = rect.width() - 12
            line_y = 31
            avail = rect.height() - line_y - 3
            fit = max(0, int(avail // line_h))
            n_events = len(self._rendered)
            extra_total = len(self.events) - n_events
            if fit >= n_events and extra_total == 0:
                show_n, show_more = n_events, 0
            elif fit <= 0:
                show_n, show_more = 0, 0
            else:
                show_n = min(n_events, fit - 1)
                show_more = len(self.events) - show_n
                if show_more <= 0:
                    show_n, show_more = min(n_events, fit), 0

            for item in self._rendered[:show_n]:
                color = QColor(EVENT_TYPE_COLORS.get(item["type"], Theme.ACCENT))
                dot_r = 3
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(color))
                painter.drawEllipse(QRectF(14 - dot_r, line_y + line_h / 2 - dot_r,
                                           dot_r * 2, dot_r * 2))
                label = item["title"]
                if item["time"]:
                    label += f" {item['time']}"
                el = fm.elidedText(label, Qt.TextElideMode.ElideRight, int(max_w - 20))
                painter.setFont(font)
                painter.setPen(QPen(color))
                painter.drawText(
                    QRectF(20, line_y, max_w - 20, line_h),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    el,
                )
                line_y += line_h
            if show_more > 0:
                painter.setFont(font)
                painter.setPen(QPen(QColor(Theme.TEXT_MUTED)))
                painter.drawText(
                    QRectF(14, line_y, max_w, line_h),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    f"+{show_more} 更多",
                )
            elif fit == 0 and self.events:
                color = QColor(EVENT_TYPE_COLORS.get(self._rendered[0]["type"], Theme.ACCENT))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(color))
                painter.drawEllipse(QRectF(rect.width() - 16, 12, 7, 7))

        painter.end()

    def mousePressEvent(self, event):
        self.clicked.emit(self.day)

    def enterEvent(self, event):
        self._hover = True
        self.update()

    def leaveEvent(self, event):
        self._hover = False
        self.update()


class DayHeader(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(HEADER_HEIGHT)
        self.days = ["一", "二", "三", "四", "五", "六", "日"]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, QColor(Theme.BG_SECONDARY))

        painter.setFont(Theme.caption())
        cell_w = rect.width() / 7
        for i, d in enumerate(self.days):
            # 周一为第一列；周末(六、日)用警示色微提示
            is_weekend = i in (5, 6)
            c = Theme.WARNING if is_weekend else Theme.TEXT_MUTED
            painter.setPen(QPen(QColor(c), 1))
            painter.drawText(
                QRectF(i * cell_w, 0, cell_w, rect.height()),
                Qt.AlignmentFlag.AlignCenter, d,
            )

        painter.setPen(QPen(Theme.qcolor(Theme.DIVIDER, 60), 1))
        painter.drawLine(0, rect.height() - 1, rect.width(), rect.height() - 1)
        painter.end()


class EventCard(QWidget):
    """A calendar can contain hundreds of cards. Lay out text once per width."""
    clicked = Signal(dict)
    _text_flags = Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

    def __init__(self, event, color, show_hemi=False, day_tag=None, parent=None):
        super().__init__(parent)
        self._event = event
        self._color = QColor(color)
        self._layout_width = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        title, kind, detail = event["title"], event["type"], event.get("detail", "")
        day = event["date"] if day_tag is None else f"{event['date']}（{day_tag}日）"
        self._lines = [(title, Theme.font(15, bold=True), QColor(Theme.TEXT_PRIMARY)),
                       (f"{day}  ·  {kind}", Theme.caption(), QColor(Theme.TEXT_MUTED))]
        if detail:
            if kind in ("日食", "月食") and " · " in detail:
                detail = "\n".join("• " + part.strip().replace("→", "→\u200b")
                                   for part in detail.split(" · ") if part.strip())
            self._lines.append((detail, Theme.font(11), self._color if kind in ("日食", "月食")
                                else QColor(Theme.TEXT_SECONDARY)))
        self._badges = [(kind, Theme.caption(), self._color)]
        if show_hemi:
            hemi = get_hemisphere_label(title)
            hue = Theme.SUCCESS if hemi == get_visible_hemisphere(config.latitude) else Theme.WARNING
            self._badges.append((hemi, Theme.tiny(), QColor(hue)))
        self.setAccessibleName(f"{day} {title}")
        self.setAccessibleDescription(" · ".join([kind, detail, *(t for t, _, _ in self._badges[1:])]))

    def heightForWidth(self, width):
        if self._layout_width == width:
            return self._layout_height
        self._layout_width = width
        self._badge_rects = []
        self._text_rects = []
        right = width - 16
        y, badge_width = 14, 0
        for text, font, _ in self._badges:
            fm = QFontMetrics(font, self)
            bw, bh = fm.horizontalAdvance(text) + 18, fm.height() + 5
            self._badge_rects.append(QRect(right - bw, y, bw, bh))
            y += bh + 5
            badge_width = max(badge_width, bw)
        badge_bottom = y - 5
        tw = max(1, right - badge_width - 44)
        y = 14
        for text, font, _ in self._lines:
            fm = QFontMetrics(font, self)
            h = fm.boundingRect(QRect(0, 0, tw, 65535), self._text_flags, text).height()
            self._text_rects.append(QRect(32, y, tw, h))
            y += h + 4
        self._layout_height = max(badge_bottom, y - 4) + 14
        return self._layout_height

    def sizeHint(self):
        return QSize(260, self.heightForWidth(260))

    def paintEvent(self, event):
        self.heightForWidth(self.width())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Theme.qcolor(Theme.ACCENT if self.hasFocus() else Theme.CARD_BORDER))
        p.setBrush(Theme.qcolor(Theme.BG_CARD))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5),
                          Theme.CORNER_RADIUS_MD, Theme.CORNER_RADIUS_MD)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawRoundedRect(QRectF(16, 14, 4, max(1, self.height()-28)), 2, 2)
        for (text, font, color), box in zip(self._lines, self._text_rects):
            p.setFont(font)
            p.setPen(color)
            p.drawText(box, self._text_flags, text)
        for (text, font, color), box in zip(self._badges, self._badge_rects):
            fill = QColor(color)
            fill.setAlpha(27)
            border = QColor(color)
            border.setAlpha(64)
            p.setBrush(fill)
            p.setPen(border)
            p.drawRoundedRect(QRectF(box), 5, 5)
            p.setFont(font)
            p.setPen(color)
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._event)
        else:
            super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self._event)
        else:
            super().keyPressEvent(event)


class CalendarView(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("view")

        self._event_context = _calendar_context()
        self._event_generation = 0
        self._current_date = self._event_context[0]
        self._selected_day = self._current_date.day
        self._base_events = sky.get_all_events()
        self._all_events = self._base_events
        self._extra_year_events = {}
        self._base_year = self._current_date.year
        self._year_events_loading = set()
        self._moon = {}
        self._today_request_key = None
        self._today_generation = 0
        self._view_mode = "year"         # day | month | year | upcoming
        self._legend = None
        self._legend_layout = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._build_nav_bar(layout)
        self._compact_tabs = QTabBar()
        self._compact_tabs.addTab("月历")
        self._compact_tabs.addTab("天象日程")
        self._compact_tabs.setAccessibleName("日历显示内容")
        self._compact_tabs.setStyleSheet(Theme.observing_style())
        layout.addWidget(self._compact_tabs)

        # ── 左右双栏：左=日历网格+专业统计，右=天象日程面板（全高，不再被挤出屏幕） ──
        body = QWidget()
        body.setStyleSheet(f"background: {Theme.BG_PRIMARY};")
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        left = QWidget()
        self._month_panel = left
        left.setStyleSheet(f"background: {Theme.BG_PRIMARY};")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        self._build_calendar_layout(left_layout)
        self._build_pro_section(left_layout)
        body_layout.addWidget(left, 3)

        self._build_event_panel(body_layout)

        layout.addWidget(body, 1)
        self._compact_tabs.currentChanged.connect(self._arrange_panels)
        self._arrange_panels()

        # 功能C：后台计算今明两年日/月食（重计算，绝不阻塞主线程）
        self._eclipses_loading = True
        self._load_eclipses_async()
        self._date_timer = QTimer(self)
        self._date_timer.setInterval(60000)
        self._date_timer.timeout.connect(self._check_date)

    def _arrange_panels(self, *_):
        compact = self.width() < 850
        self._compact_tabs.setVisible(compact)
        self._month_panel.setVisible(not compact or self._compact_tabs.currentIndex() == 0)
        self.event_panel.setVisible(not compact or self._compact_tabs.currentIndex() == 1)
        self.event_panel.setMaximumWidth(16777215 if compact else 480)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "event_panel"):
            self._arrange_panels()

    def _merge_event_sources(self):
        # 预热结果会修订月相的日期。主目录覆盖的年份只使用其整年月相，
        # 即使浏览相邻年份的任务较迟回填，也不能把旧日期重新加入。
        moon_years = {e["date"][:4] for e in self._base_events if e["type"] == "月相"}
        events = {(e["date"], e["title"]): e
                  for year_events in self._extra_year_events.values()
                  for e in year_events
                  if e["type"] != "月相" or e["date"][:4] not in moon_years}
        events.update({(e["date"], e["title"]): e for e in self._base_events})
        self._all_events = sorted(events.values(), key=lambda e: e["date"])
        self._refresh_today_events()
        self._rebuild_legend()
        self._refresh_pro_stats()

    def _ensure_year_events(self, year):
        """按需后台生成非当前年份的节气/月相/日食/行星事件。"""
        if (year == self._base_year or year in self._extra_year_events
                or year in self._year_events_loading):
            return
        self._year_events_loading.add(year)
        generation = self._event_generation
        from app.core.background_worker import run_in_background

        def _compute():
            events = [{"date": d, "title": t, "type": e,
                       "detail": _enrich_static_event(t, e, d)}
                      for d, t, e in get_solar_terms(year)]
            try:
                events.extend(sky.precompute_moon_phases(year) or sky.get_moon_phase_events(year))
            except Exception:
                pass
            try:
                events.extend(sky.compute_eclipses(year))
            except Exception:
                pass
            # 非当前年份不在这里重算整年行星冲日/合月：Skyfield 全区间
            # 搜索可耗时数十秒，切换日历年份不应触发这种重任务。
            # 当前年份的动态事件已由 _load_eclipses_async 预计算并合并。
            return events

        def _on_done(events):
            if not isValid(self) or generation != self._event_generation:
                return
            self._year_events_loading.discard(year)
            self._extra_year_events[year] = events
            self._merge_event_sources()
            if self._current_date.year == year:
                self._render_month()
                self._render_event_list()

        def _on_error(_err):
            if generation == self._event_generation:
                self._year_events_loading.discard(year)

        run_in_background(_compute, on_finished=_on_done, on_error=_on_error)

    def _load_eclipses_async(self):
        from app.core.background_worker import run_in_background
        generation = self._event_generation
        y = self._base_year

        def _compute():
            sky.compute_eclipses(y)
            sky.compute_eclipses(y + 1)
            # 朔望时刻实算约 120ms/年，放后台；主线程先用轻量算术占位。
            sky.precompute_moon_phases(y)
            sky.precompute_moon_phases(y + 1)
            # E11：动态天象（行星冲日/合月 + 流星雨按年漂移）一并后台预热，
            # 完成后 get_all_events() 直接取缓存，主线程不再触发 skyfield 重算。
            sky.precompute_events(days=365)
            return y, sky.get_all_events()

        def _on_done(result):
            if not isValid(self) or generation != self._event_generation:
                return
            self._eclipses_loading = False
            self._base_year, self._base_events = result
            self._merge_event_sources()
            self._render_month()
            self._render_event_list()

        def _on_error(_err):
            if generation == self._event_generation:
                self._eclipses_loading = False

        run_in_background(_compute, on_finished=_on_done, on_error=_on_error)

    # ── 导航栏 ──
    def _build_nav_bar(self, parent):
        nav = QFrame()
        nav.setFixedHeight(56)
        nav.setStyleSheet(f"background: {Theme.BG_SECONDARY}; border-bottom: 1px solid {Theme.DIVIDER};")

        nav_layout = QHBoxLayout(nav)
        nav_layout.setContentsMargins(28, 0, 28, 0)
        nav_layout.setSpacing(12)

        self.prev_btn = QPushButton("◀")
        self.prev_btn.setFixedSize(36, 32)
        self.prev_btn.setStyleSheet(self._nav_btn_style())
        self.prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_btn.clicked.connect(self._prev_month)
        nav_layout.addWidget(self.prev_btn)

        self.month_label = QLabel()
        self.month_label.setFont(Theme.h1())
        self.month_label.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        nav_layout.addWidget(self.month_label)

        self.next_btn = QPushButton("▶")
        self.next_btn.setFixedSize(36, 32)
        self.next_btn.setStyleSheet(self._nav_btn_style())
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_btn.clicked.connect(self._next_month)
        nav_layout.addWidget(self.next_btn)

        nav_layout.addStretch()

        self.today_btn = QPushButton("今日")
        self.today_btn.setStyleSheet(f"""
            QPushButton {{
                background: {Theme.ACCENT}; color: white; border: none;
                border-radius: 14px; padding: 6px 18px; font-size: 12px;
                font-weight: bold;
            }}
            QPushButton:hover {{ background: {Theme.ACCENT_DEEP}; }}
        """)
        self.today_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.today_btn.clicked.connect(self._go_today)
        nav_layout.addWidget(self.today_btn)

        self.moon_indicator = QLabel()
        self.moon_indicator.setFont(Theme.body())
        self.moon_indicator.setStyleSheet(f"color: {Theme.STAR_GOLD}; background: transparent;")
        nav_layout.addWidget(self.moon_indicator)

        parent.addWidget(nav)

    def _nav_btn_style(self):
        return f"""
            QPushButton {{
                background: {Theme.BG_CARD}; color: {Theme.TEXT_SECONDARY};
                border: 1px solid {Theme.DIVIDER}; border-radius: 6px;
                font-size: 14px;
            }}
            QPushButton:hover {{
                background: {Theme.ACCENT_DIM}; color: {Theme.ACCENT};
            }}
        """

    # ── 日历网格 ──
    def _build_calendar_layout(self, parent):
        container = QFrame()
        container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        container.setStyleSheet(f"background: {Theme.BG_SECONDARY};")

        vbox = QVBoxLayout(container)
        # 左右边距收窄：7 列日历格 + 右侧 360px 事件面板在 1100px 最小窗口下
        # 原 28/16 的边距会让网格所需宽度超出可用空间导致日期格被裁切。
        vbox.setContentsMargins(14, 8, 10, 4)
        vbox.setSpacing(0)

        dh = DayHeader()
        vbox.addWidget(dh)

        self.grid_widget = QWidget()
        self.grid_widget.setStyleSheet(f"background: transparent;")
        self.grid_layout = QGridLayout(self.grid_widget)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setHorizontalSpacing(6)
        self.grid_layout.setVerticalSpacing(8)
        for col in range(7):
            self.grid_layout.setColumnStretch(col, 1)
        for row in range(6):
            self.grid_layout.setRowStretch(row, 1)
        vbox.addWidget(self.grid_widget, 1)

        parent.addWidget(container, 1)
        self._render_month()

    def _render_month(self):
        y, m = self._current_date.year, self._current_date.month
        today = _site_today()
        if (getattr(self, "_month_source", None) is self._all_events
                and self._month_key == (y, m, today)):
            for cell in self._month_cells:
                selected = cell.day == self._selected_day
                if cell.is_selected != selected:
                    cell.is_selected = selected
                    cell.update()
            self._update_header()
            return
        self._month_source = self._all_events
        self._month_key = (y, m, today)
        self._month_cells = []
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        first_day = date(y, m, 1)
        if m == 12:
            last_day = date(y + 1, 1, 1) - timedelta(days=1)
        else:
            last_day = date(y, m + 1, 1) - timedelta(days=1)

        # 周一为每周第一列
        start_weekday = first_day.weekday()
        start_col = start_weekday  # 0=周一

        events_by_day = self._group_events_by_day(y, m)

        day = 1
        for row in range(6):
            has_cells = False
            for col in range(7):
                if (row == 0 and col < start_col) or day > last_day.day:
                    placeholder = QWidget()
                    placeholder.setMinimumSize(52, 62)
                    placeholder.setStyleSheet(f"background: transparent;")
                    self.grid_layout.addWidget(placeholder, row, col)
                    continue

                has_cells = True
                d = date(y, m, day)
                is_today = d == today
                cell = CalendarCell(day, is_today, True)
                cell.set_events(events_by_day.get(day, []))
                cell.is_selected = day == self._selected_day
                self._month_cells.append(cell)
                cell.clicked.connect(self._on_day_clicked)
                self.grid_layout.addWidget(cell, row, col)
                day += 1

            if not has_cells:
                break

        self._update_header()

    def _group_events_by_day(self, year, month):
        grouped = {}
        for e in self._all_events:
            try:
                d = date.fromisoformat(e["date"])
                if d.year == year and d.month == month:
                    grouped.setdefault(d.day, []).append(e)
            except ValueError:
                continue
        return grouped

    # ── 事件列表面板 ──
    def _build_event_panel(self, parent):
        self.event_panel = QFrame()
        self.event_panel.setObjectName("eventPanel")
        self.event_panel.setStyleSheet(
            f"QFrame#eventPanel {{ background: {Theme.BG_SECONDARY};"
            f" border-left: 1px solid {Theme.DIVIDER}; }}"
        )
        self.event_panel.setMinimumWidth(360)
        self.event_panel.setMaximumWidth(480)
        self.event_panel.setSizePolicy(QSizePolicy.Policy.Expanding,
                                       QSizePolicy.Policy.Expanding)

        panel_layout = QVBoxLayout(self.event_panel)
        panel_layout.setContentsMargins(18, 12, 18, 12)
        panel_layout.setSpacing(10)

        # 面板标题
        panel_title = QLabel("📅 天象日程")
        panel_title.setFont(Theme.font(15, bold=True))
        panel_title.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; border: none; background: transparent;")
        panel_layout.addWidget(panel_title)

        # 今日观测（实时，仅构建一次）
        self.event_panel.today_card = self._build_today_astro_card()
        panel_layout.addWidget(self.event_panel.today_card)

        # 视图切换分段控件
        # 4 个选项单行排布时每个按钮仅约 73px，标题「未来30天」会被裁成「未来3…」，
        # 改为两行两列。
        self.segmented = SegmentedControl([
            ("day", "选中日", "所选日期的天象详情"),
            ("month", "本月", "本月全部天象一览"),
            ("year", "本年", "今年所有天文大事件"),
            ("upcoming", "未来30天", "近期可观测天象"),
        ], columns=2)
        self.segmented.currentChanged.connect(self._on_view_changed)
        self.segmented.set_current("year")
        panel_layout.addWidget(self.segmented)

        # 类型图例
        panel_layout.addWidget(self._build_legend())

        # 滚动列表
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(Theme.scroll_style())
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 覆盖 viewport 默认背景（否则系统白/灰底会透出）
        scroll.viewport().setStyleSheet("background: transparent;")

        self.event_list = QWidget()
        self.event_list.setStyleSheet("background: transparent;")
        self.event_list_layout = QVBoxLayout(self.event_list)
        self.event_list_layout.setContentsMargins(0, 0, 0, 0)
        self.event_list_layout.setSpacing(8)
        self.event_list_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.event_list)

        panel_layout.addWidget(scroll, 1)

        parent.addWidget(self.event_panel, 2)
        self._render_event_list()

    # ── 图例 ──
    def _build_legend(self):
        legend = QFrame()
        legend.setStyleSheet("background: transparent;")
        self._legend_layout = QGridLayout(legend)
        self._legend_layout.setContentsMargins(0, 0, 0, 0)
        self._legend_layout.setHorizontalSpacing(10)
        self._legend_layout.setVerticalSpacing(3)
        self._legend = legend
        self._fill_legend()
        return legend

    def _fill_legend(self):
        layout = self._legend_layout
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        types = []
        for e in self._all_events:
            if e["type"] not in types:
                types.append(e["type"])
        for i, t in enumerate(types):
            item = QWidget()
            item.setStyleSheet("background: transparent;")
            il = QHBoxLayout(item)
            il.setContentsMargins(0, 0, 0, 0)
            il.setSpacing(5)
            dot = QLabel()
            dot.setFixedSize(10, 10)
            dot.setStyleSheet(f"background: {EVENT_TYPE_COLORS.get(t, Theme.ACCENT)}; border-radius: 5px;")
            lbl = QLabel(t)
            lbl.setFont(Theme.tiny())
            lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
            il.addWidget(dot)
            il.addWidget(lbl)
            il.addStretch()
            layout.addWidget(item, i // 4, i % 4)

    def _rebuild_legend(self):
        if self._legend is not None:
            self._fill_legend()

    # ── 列表渲染（按视图模式） ──
    def _render_event_list(self):
        if not hasattr(self, "event_list_layout"):
            return
        key = (self._view_mode, self._current_date.year,
               self._current_date.month if self._view_mode in ("month", "day") else None,
               self._selected_day if self._view_mode == "day" else None,
               _site_today() if self._view_mode == "upcoming" else None,
               get_visible_hemisphere(config.latitude))
        if getattr(self, "_list_source", None) is self._all_events and self._list_key == key:
            return
        self._list_source, self._list_key = self._all_events, key
        while self.event_list_layout.count():
            item = self.event_list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if self._view_mode == "day":
            self._render_day_view()
        elif self._view_mode == "month":
            self._render_month_view()
        elif self._view_mode == "year":
            self._render_year_view()
        else:
            self._render_upcoming_view()

    def _render_day_view(self):
        y, m = self._current_date.year, self._current_date.month
        try:
            sel_date = date(y, m, self._selected_day)
        except ValueError:
            sel_date = _site_today()

        header = QLabel(
            f"{sel_date.strftime('%Y年%m月%d日')}  {WEEKDAY_CN[sel_date.weekday()]}"
        )
        header.setFont(Theme.h2())
        header.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; padding: 2px 0 6px; background: transparent;")
        self.event_list_layout.addWidget(header)

        events = self._group_events_by_day(y, m).get(self._selected_day, [])
        if events:
            for e in events:
                self.event_list_layout.addWidget(self._make_event_card(e, show_hemi=True))
        else:
            self._add_empty_state("这一天没有收录的天文事件")
        self.event_list_layout.addStretch()

    def _render_month_view(self):
        y, m = self._current_date.year, self._current_date.month
        header = QLabel(f"{y}年{m}月 · 全部天象")
        header.setFont(Theme.h2())
        header.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; padding: 2px 0 6px; background: transparent;")
        self.event_list_layout.addWidget(header)

        month_events = []
        for e in self._all_events:
            try:
                d = date.fromisoformat(e["date"])
                if d.year == y and d.month == m:
                    month_events.append((d.day, e))
            except ValueError:
                continue
        month_events.sort(key=lambda x: x[0])  # 不比较 dict，同日多事件不崩溃
        if not month_events:
            self._add_empty_state("本月暂无收录的天文事件")
            return
        for day, e in month_events:
            self.event_list_layout.addWidget(self._make_event_card(e, show_hemi=True, day_tag=day))
        self.event_list_layout.addStretch()

    def _render_year_view(self):
        y = self._current_date.year
        header = QLabel(f"{y}年 · 全年天文大事件")
        header.setFont(Theme.h2())
        header.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; padding: 2px 0 6px; background: transparent;")
        self.event_list_layout.addWidget(header)

        year_events = []
        for e in self._all_events:
            try:
                d = date.fromisoformat(e["date"])
                if d.year == y:
                    year_events.append((d.month, d.day, e))
            except ValueError:
                continue
        year_events.sort(key=lambda x: (x[0], x[1]))  # 不比较 dict，同日多事件不崩溃
        if not year_events:
            self._add_empty_state(f"{y}年暂无收录的天文大事件")
            return
        cur_month = 0
        for month, day, e in year_events:
            if month != cur_month:
                cur_month = month
                self.event_list_layout.addWidget(self._make_month_group(f"{month}月"))
            self.event_list_layout.addWidget(self._make_event_card(e, show_hemi=True, day_tag=day))
        self.event_list_layout.addStretch()

    def _make_month_group(self, text):
        g = QWidget()
        g.setStyleSheet("background: transparent;")
        gl = QHBoxLayout(g)
        gl.setContentsMargins(0, 8, 0, 2)
        gl.setSpacing(8)
        bar = QLabel()
        bar.setFixedSize(4, 18)
        bar.setStyleSheet(f"background: {Theme.ACCENT}; border-radius: 2px;")
        lbl = QLabel(text)
        lbl.setFont(Theme.font(13, bold=True))
        lbl.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        gl.addWidget(bar)
        gl.addWidget(lbl)
        gl.addStretch()
        return g

    def _render_upcoming_view(self):
        header = QLabel("未来 30 天可观测天象")
        header.setFont(Theme.h2())
        header.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; padding: 2px 0 6px; background: transparent;")
        self.event_list_layout.addWidget(header)

        today = _site_today()
        start, end = today.isoformat(), (today + timedelta(days=30)).isoformat()
        upcoming = [event for event in self._all_events if start <= event["date"] <= end]
        if not upcoming:
            self._add_empty_state("未来 30 天暂无可观测天象")
            return
        for e in upcoming:
            self.event_list_layout.addWidget(self._make_event_card(e, show_hemi=True))
        self.event_list_layout.addStretch()

    def _add_empty_state(self, text):
        empty = QFrame()
        empty.setObjectName("card")
        empty.setStyleSheet(Theme.card_style())
        el = QVBoxLayout(empty)
        el.setContentsMargins(16, 22, 16, 22)
        icon = QLabel("🌠")
        icon.setFont(Theme.font(22))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("background: transparent;")
        msg = QLabel(text)
        msg.setFont(Theme.body())
        msg.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        el.addWidget(icon)
        el.addWidget(msg)
        self.event_list_layout.addWidget(empty)
        self.event_list_layout.addStretch()

    def _make_event_card(self, event, show_hemi=False, day_tag=None):
        color = EVENT_TYPE_COLORS.get(event["type"], Theme.ACCENT)
        card = EventCard(event, color, show_hemi=show_hemi, day_tag=day_tag)
        card.clicked.connect(self._on_event_card_clicked)
        return card

    def _on_event_card_clicked(self, event):
        try:
            d = datetime.strptime(event["date"], "%Y-%m-%d")
            self._current_date = date(d.year, d.month, 1)
            self._selected_day = d.day
            self._ensure_year_events(d.year)
            self._render_month()
            if self._view_mode != "day":
                self.segmented.set_current("day")
                self._view_mode = "day"
            self._render_event_list()
        except ValueError:
            pass

    # ── 今日观测卡片（实时） ──
    def _build_today_astro_card(self):
        section = QFrame()
        section.setObjectName("card")
        section.setStyleSheet(Theme.card_style())
        layout = QVBoxLayout(section)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)

        title = QLabel()
        self._today_title = title
        title.setFont(Theme.font(13, bold=True))
        title.setStyleSheet(f"color: {Theme.ACCENT}; background: transparent;")
        # 不换行时该标题会把卡片最小宽度顶到 357px，超过事件面板 360-36 的可用宽度，
        # 导致窗口按最小尺寸显示时右侧文字被裁切。
        title.setWordWrap(True)
        layout.addWidget(title)

        self._today_events_lbl = QLabel()
        self._today_events_lbl.setFont(Theme.font(11))
        self._today_events_lbl.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
        self._today_events_lbl.setWordWrap(True)
        layout.addWidget(self._today_events_lbl)
        self._refresh_today_events()

        # ── 行星 / 月相（重计算，后台加载，保持 loading 占位） ──
        self._today_astro_lbl = QLabel()
        self._today_astro_lbl.setFont(Theme.font(11))
        self._today_astro_lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self._today_astro_lbl.setWordWrap(True)
        layout.addWidget(self._today_astro_lbl)

        # ── 卫星当前位置 / 推荐观星地（联网 + 重计算，后台加载） ──
        sat_lbl = QLabel()
        sat_lbl.setFont(Theme.font(11))
        sat_lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        sat_lbl.setWordWrap(True)
        layout.addWidget(sat_lbl)
        self._today_sat_lbl = sat_lbl
        self._refresh_today()
        return section

    def _refresh_today_events(self):
        today = _site_today().isoformat()
        lines = [f"🌠 {e['title']}（{e['type']}）" for e in self._all_events
                 if e["date"] == today]
        self._today_events_lbl.setText("\n".join(lines))
        self._today_events_lbl.setVisible(bool(lines))

    def _refresh_today(self):
        now = site_now()
        city = config.city_name
        key = (now.replace(second=0, microsecond=0), now.utcoffset(),
               config.latitude, config.longitude, city)
        previous_key = self._today_request_key
        if key == previous_key:
            return
        self._today_request_key = key
        self._today_generation += 1
        generation = self._today_generation
        self._today_title.setText(f"🔭 今日观测 · {city} · {now:%m/%d}")
        self._moon = {}
        self.moon_indicator.clear()
        self._today_astro_lbl.setText("🔭 正在计算行星与月相...")
        self._today_astro_lbl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self._today_sat_lbl.setText("🛸 正在获取卫星与观星地信息...")
        self._refresh_astro_async(now, generation)
        self._refresh_sites_and_satellites(now, city, generation)

    def _refresh_sites_and_satellites(self, now, city, generation):
        def _fetch():
            sat_lines = []
            try:
                sats = [s for s in sky.get_satellite_positions(now)
                        if not s.get("synthetic")]
                for sat_id, sat_name in [(25544, "ISS"), (48274, "天宫")]:
                    for s in sats:
                        if s.get("norad") == sat_id:
                            alt = s.get("altitude", -90)
                            icon = "🛸" if sat_id == 25544 else "🇨🇳"
                            if alt > 0:
                                az = s.get("azimuth", 0)
                                dirs = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"]
                                d = dirs[int((az + 22.5) / 45) % 8]
                                sat_lines.append(f"{icon} {sat_name} 可见  Alt {alt:.0f}°  {d}方")
                            else:
                                sat_lines.append(f"{icon} {sat_name} 地平线下")
                            break
            except Exception:
                pass
            site_lines = []
            try:
                sites = get_nearby_sites(city)
                if sites:
                    site_lines.append("📍 推荐观星地点:")
                    for sname, dist, lp, sicon in sites:
                        site_lines.append(f"  {sicon} {sname}  {dist}km  {lp}")
            except Exception:
                pass
            return sat_lines, site_lines

        def _on_done(res):
            if not isValid(self) or generation != self._today_generation:
                return
            sat_lines, site_lines = res
            lines = sat_lines + site_lines
            self._today_sat_lbl.setText("\n".join(lines) or "卫星与观星地信息暂不可用")

        from app.core.background_worker import run_in_background
        run_in_background(_fetch, on_finished=_on_done, on_error=lambda err: _on_done(([], [])))

    def _refresh_astro_async(self, now, generation):
        from app.core.background_worker import run_in_background
        from app.api.astronomy_api import moon_illumination

        def _fetch():
            return sky.get_planet_positions(now), sky.get_moon_phase(now)

        def _on_done(res):
            if not isValid(self) or generation != self._today_generation:
                return
            planets, moon = res
            self._moon = moon or {}
            lines = []
            visible = [p["name"] for p in (planets or [])
                       if p.get("altitude", 0) > 15 and not p.get("synthetic")]
            if visible:
                lines.append(f"🔭 望远镜目标: {'、'.join(visible[:3])}")
            if "phase" in self._moon:
                illum = moon_illumination(self._moon["phase"])
                advice = "月光偏亮，不适合深空观测" if illum > 0.45 else "月光干扰小，适合深空观测"
                lines.append(f"{moon.get('icon', '🌙')} {moon.get('name', '')} · {advice}")
            else:
                lines.append("月相数据暂不可用")
            self._today_astro_lbl.setText("\n".join(lines))
            self._today_astro_lbl.setStyleSheet(f"color: {Theme.TEXT_SECONDARY}; background: transparent;")
            self._update_header()

        def _on_error(_err):
            if isValid(self) and generation == self._today_generation:
                self._today_request_key = None
                self._today_astro_lbl.setText("今日天象获取失败，请稍后重试。")
                self._today_astro_lbl.setStyleSheet(f"color: {Theme.DANGER}; background: transparent;")

        run_in_background(_fetch, on_finished=_on_done, on_error=_on_error)

    # ── 专业模式统计 ──
    def _build_pro_section(self, parent):
        self.pro_section = QFrame()
        self.pro_section.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.pro_section.setStyleSheet(
            f"background: {Theme.BG_CARD}; border-radius: {Theme.CORNER_RADIUS_MD}px;"
        )
        pro_layout = QVBoxLayout(self.pro_section)
        pro_layout.setContentsMargins(28, 8, 28, 8)

        pro_header = QLabel("🔬 专业模式 · 事件统计数据")
        pro_header.setFont(Theme.h3())
        pro_header.setStyleSheet(f"color: {Theme.STAR_GOLD}; background: transparent;")
        pro_layout.addWidget(pro_header)

        self.pro_info = QLabel()
        self.pro_info.setFont(Theme.body())
        self.pro_info.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        self.pro_info.setWordWrap(True)
        pro_layout.addWidget(self.pro_info)
        self._refresh_pro_stats()

        parent.addWidget(self.pro_section)
        self.pro_section.setVisible(config.is_pro)

    def _refresh_pro_stats(self):
        try:
            type_counts = {}
            for e in self._all_events:
                t = e["type"]
                type_counts[t] = type_counts.get(t, 0) + 1
            stats = "  ".join(f"{t}: {c}" for t, c in type_counts.items())
            stats += f"  |  总计: {len(self._all_events)} 个"
            self.pro_info.setText(stats)
        except Exception:
            pass

    # ── 交互 ──
    def _on_view_changed(self, key):
        self._view_mode = key
        self._render_event_list()

    def _on_day_clicked(self, day):
        self._selected_day = day
        self._render_month()
        if self._view_mode != "day":
            self.segmented.set_current("day")
            self._view_mode = "day"
        self._render_event_list()
        if not self._compact_tabs.isHidden():
            self._compact_tabs.setCurrentIndex(1)

    def _prev_month(self):
        y, m = self._current_date.year, self._current_date.month
        if m == 1:
            self._current_date = date(y - 1, 12, 1)
        else:
            self._current_date = date(y, m - 1, 1)
        self._selected_day = 1
        self._ensure_year_events(self._current_date.year)
        self._render_month()
        self._render_event_list()

    def _next_month(self):
        y, m = self._current_date.year, self._current_date.month
        if m == 12:
            self._current_date = date(y + 1, 1, 1)
        else:
            self._current_date = date(y, m + 1, 1)
        self._selected_day = 1
        self._ensure_year_events(self._current_date.year)
        self._render_month()
        self._render_event_list()

    def _go_today(self):
        self._current_date = _site_today()
        self._selected_day = _site_today().day
        self._ensure_year_events(self._current_date.year)
        self._render_month()
        self._render_event_list()

    def _update_header(self):
        self.month_label.setText(
            f"{self._current_date.year}年 {self._current_date.month}月"
        )
        moon = getattr(self, '_moon', {})
        if moon:
            self.moon_indicator.setText(
                f"{moon.get('icon', '')} {moon.get('name', '')}  "
                f"照明 {moon.get('illumination', 0)}"
            )

    # ── 生命周期 ──
    def _check_date(self):
        if _calendar_context() != self._event_context:
            self.on_show()

    def showEvent(self, event):
        super().showEvent(event)
        self._date_timer.start()

    def hideEvent(self, event):
        self._date_timer.stop()
        super().hideEvent(event)

    def on_show(self):
        context = _calendar_context()
        if context != self._event_context:
            old_today = self._event_context[0]
            today = context[0]
            if (self._current_date.year, self._current_date.month, self._selected_day) == (
                    old_today.year, old_today.month, old_today.day):
                self._current_date = today
                self._selected_day = today.day
            self._event_context = context
            self._event_generation += 1
            self._base_year = today.year
            self._extra_year_events.clear()
            self._year_events_loading.clear()
            self._base_events = sky.get_all_events()
            self._merge_event_sources()
            self._render_month()
            self._eclipses_loading = True
            self._load_eclipses_async()
            self._ensure_year_events(self._current_date.year)
        self._refresh_today_events()
        self._refresh_today()
        self._render_event_list()

    def on_mode_changed(self, mode):
        self.pro_section.setVisible(mode == "professional")
