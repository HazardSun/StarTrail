import traceback

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
                               QStackedWidget, QLabel, QFrame, QSizePolicy,
                               QButtonGroup, QScrollArea)
from PySide6.QtCore import Qt, Signal, QTimer, QSize, QThreadPool
from app.core.shutdown import safe_single_shot
from PySide6.QtGui import QCursor, QPainter, QColor, QPen

from app import __version__
from app.theme import Theme
from app.config import config
from app.widgets.loading_overlay import LoadingOverlay
from app.api.system_monitor import set_star_chart_ref
from app.views.sky_view import SkyView


NAV_ITEMS = [
    ("sky", "🌌", "实时星空"),
    ("observing", "✦", "观测工作台"),
    ("forecast", "🔭", "观星预报"),
    ("calendar", "📅", "天文日历"),
    ("specialty", "◐", "专题观测"),
    ("equipment", "◎", "器材与实拍"),
    ("settings", "⚙️", "设置"),
]

class NavButton(QPushButton):
    def __init__(self, icon, text, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setText(f"{icon}  {text}")
        self.setAccessibleName(text)
        self.setObjectName("navBtn")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(44)
        self.setStyleSheet(Theme.nav_button_style(False))
        self.toggled.connect(lambda active: self.setStyleSheet(Theme.nav_button_style(active)))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class ModeToggle(QFrame):
    mode_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(56)
        self.setStyleSheet(f"""
            ModeToggle {{
                background: {Theme.BG_CARD};
                border: 1px solid {Theme.DIVIDER};
                border-radius: 8px;
            }}
        """)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        self._beginner_btn = QPushButton("🌙  新手")
        self._beginner_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._beginner_btn.setFixedHeight(32)

        self._pro_btn = QPushButton("☀️  专业")
        self._pro_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pro_btn.setFixedHeight(32)
        self._beginner_btn.setCheckable(True)
        self._pro_btn.setCheckable(True)

        self._group = QButtonGroup()
        self._group.addButton(self._beginner_btn, 0)
        self._group.addButton(self._pro_btn, 1)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self._on_clicked)

        layout.addWidget(self._beginner_btn, 1)
        layout.addWidget(self._pro_btn, 1)

        self._update_display()

    def _on_clicked(self, btn_id):
        new = "professional" if btn_id == 1 else "beginner"
        if new == config.mode:
            return
        config.mode = new
        config.save()
        self._update_display()
        self.mode_changed.emit(new)

    def _update_display(self):
        is_pro = config.mode == "professional"
        self._beginner_btn.setChecked(not is_pro)
        self._pro_btn.setChecked(is_pro)
        self._beginner_btn.setStyleSheet(self._btn_style(not is_pro))
        self._pro_btn.setStyleSheet(self._btn_style(is_pro))

    def _btn_style(self, active):
        if active:
            return f"""
                QPushButton {{
                    background: {Theme.ACCENT};
                    color: white;
                    border: none;
                    border-radius: 6px;
                    font-size: 11px;
                    font-weight: bold;
                }}
                QPushButton:hover {{
                    background: {Theme.ACCENT_DEEP};
                }}
            """
        return f"""
            QPushButton {{
                background: transparent;
                color: {Theme.TEXT_MUTED};
                border: none;
                border-radius: 6px;
                font-size: 11px;
            }}
            QPushButton:hover {{
                background: {Theme.ACCENT_DIM};
                color: {Theme.TEXT_SECONDARY};
            }}
        """


class SidebarResizer(QFrame):
    """可拖拽的侧边栏宽度调节手柄。鼠标按下后左右拖动改变侧边栏宽度。"""
    width_changed = Signal(int)        # 自拖拽起点的累计水平位移（像素）
    drag_started = Signal()            # 拖拽开始
    drag_finished = Signal()           # 拖拽结束（松手）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(5)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self._dragging = False
        self._start_x = 0
        self.setStyleSheet(f"background: transparent;")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(Theme.ACCENT)
        c.setAlpha(60 if not self._dragging else 200)
        pen = QPen(c, 2)
        p.setPen(pen)
        cx = self.width() // 2
        p.drawLine(cx, 4, cx, self.height() - 4)

        # 拖动时画手柄圆点
        if self._dragging:
            c.setAlpha(180)
            p.setBrush(c)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(cx - 3, self.height() // 2 - 6, 6, 12)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._start_x = event.globalPosition().x()
            self.update()
            self.drag_started.emit()

    def mouseMoveEvent(self, event):
        if self._dragging:
            dx = int(event.globalPosition().x() - self._start_x)
            self.width_changed.emit(dx)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.update()
            self.drag_finished.emit()


class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("星迹 StarTrail")
        self.setMinimumSize(860, 620)
        self.resize(1280, 800)
        self.setStyleSheet(f"background: {Theme.BG_PRIMARY};")

        self._views = {}
        self._current_key = "sky"
        self._navigation_epoch = 0
        self._shutting_down = False

        self._setup_ui()
        self._night_mode(config.pro_settings.get("night_vision", False), persist=False)
        # Size the sky surface once, with the correct sidebar and overlays,
        # before the first native OpenGL framebuffer is allocated.
        self._on_mode_changed(config.mode)
        from app.widgets.observing_reminders import ReminderService
        self._reminder_service = ReminderService(self)
        self.loading = LoadingOverlay(self.content, "星迹加载中...")
        self._initial_sky_pending = True
        self._views["sky"].scene_ready.connect(self._finish_initial_sky)

        # 不再在这里额外跑一遍 get_bright_stars_altaz：它会和 SkyView 的首次
        # 场景加载在同一个 2 线程池里重复计算 HYG/向量化路径，反而把首屏拖慢。
        safe_single_shot(0, self._lazy_init)

    def _lazy_init(self):
        sky = self._views.get("sky")
        if self._current_key == "sky" and sky:
            sky.on_show()
            if self._initial_sky_pending and sky._scene.snapshot is None:
                self.loading.show("星迹加载中...")
                safe_single_shot(8000, self._finish_initial_sky)
        if config.pro_settings.get("pointing_enabled"):
            # 恢复已保存的设备连接，星空页随开机指向，无需手动切换设置页。
            self._get_or_create_view("settings")

    def _finish_initial_sky(self):
        if self._initial_sky_pending and not self._shutting_down:
            self._initial_sky_pending = False
            self.loading.hide()

    def _get_or_create_view(self, key):
        if key in self._views:
            return self._views[key]
        if key == "forecast":
            from app.views.forecast_view import ForecastView as cls
        elif key == "calendar":
            from app.views.calendar_view import CalendarView as cls
        elif key == "settings":
            from app.views.settings_view import SettingsView as cls
        elif key == "observing":
            from app.views.observing_view import ObservingView as cls
        elif key == "specialty":
            from app.views.specialty_view import SpecialtyView as cls
        elif key == "equipment":
            from app.views.equipment_view import EquipmentView as cls
        else:
            return None
        view = cls()
        if key in ("observing", "specialty", "equipment"):
            view.setStyleSheet(Theme.observing_style())
        else:
            view.setStyleSheet(f"QWidget#view {{ background: {Theme.BG_PRIMARY}; }}")
        self._views[key] = view
        self.stacked.addWidget(view)
        if key == "observing":
            view.sky_requested.connect(self._locate_catalog_target)
            view.equipment_requested.connect(self._send_to_equipment)
        elif key == "specialty" and hasattr(view, "target_requested"):
            view.target_requested.connect(self._send_to_workbench)
        elif key == "equipment":
            view.pointing_changed.connect(self._on_pointing)
        if key == "settings" and hasattr(view, "mode_changed"):
            view.mode_changed.connect(self._on_mode_changed)
        if key == "settings" and hasattr(view, "pointing_changed"):
            view.pointing_changed.connect(self._on_pointing)
        if hasattr(view, "on_mode_changed"):
            try:
                view.on_mode_changed(config.mode)
            except Exception:
                pass
        return view

    def _setup_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._sidebar_width = config.pro_settings.get("sidebar_width", 240)
        self._min_sidebar = 180
        self._max_sidebar = 450
        self._resize_anchor = self._sidebar_width

        self._create_sidebar()
        layout.addWidget(self.sidebar)

        # ── 可拖拽宽度调节手柄（替代静态 divider）──
        self._resizer = SidebarResizer()
        self._resizer.drag_started.connect(self._on_resize_start)
        self._resizer.width_changed.connect(self._on_resize_drag)
        self._resizer.drag_finished.connect(self._on_resize_release)
        layout.addWidget(self._resizer)

        self._create_content()
        layout.addWidget(self.content, 1)

    def _create_sidebar(self):
        self.sidebar = QWidget()
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setMinimumWidth(self._min_sidebar)
        self.sidebar.setMaximumWidth(self._max_sidebar)
        self.sidebar.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.sidebar.setFixedWidth(self._sidebar_width)
        self.sidebar.setStyleSheet(f"""
            QWidget#sidebar {{
                background: {Theme.BG_SIDEBAR};
                border-right: 1px solid {Theme.DIVIDER};
            }}
        """)

        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(12, 14, 12, 16)
        sidebar_layout.setSpacing(2)

        logo = QLabel("✨ 星迹")
        logo.setFont(Theme.font(18, bold=True))
        logo.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; padding: 0 10px 8px;")
        sidebar_layout.addWidget(logo)

        self.mode_toggle = ModeToggle()
        self.mode_toggle.mode_changed.connect(self._on_mode_changed)
        sidebar_layout.addWidget(self.mode_toggle)

        sidebar_layout.addSpacing(6)

        self.nav_buttons = {}
        self._navigation = QButtonGroup(self)
        for key, icon, text in NAV_ITEMS:
            btn = NavButton(icon, text)
            btn.clicked.connect(lambda checked, k=key: self._switch_view(k))
            self.nav_buttons[key] = btn
            self._navigation.addButton(btn)
            sidebar_layout.addWidget(btn)

        # ── Section divider: nav vs tracking panels ──
        section_div = QFrame()
        section_div.setFixedHeight(1)
        section_div.setStyleSheet(f"background: {Theme.DIVIDER}; margin: 6px 8px 0;")
        sidebar_layout.addWidget(section_div)

        # ── Scrollable tracking panel (single scroll for all cards) ──
        self._sidebar_scroll = QScrollArea()
        self._sidebar_scroll.setWidgetResizable(True)
        self._sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sidebar_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._sidebar_scroll.setStyleSheet(Theme.scroll_style())
        self._sidebar_scroll.setVisible(True)

        self.sidebar_panel = QWidget()
        self.sidebar_panel.setObjectName("sidebarPanel")
        self.sidebar_panel_layout = QVBoxLayout(self.sidebar_panel)
        self.sidebar_panel_layout.setContentsMargins(4, 6, 4, 4)
        self.sidebar_panel_layout.setSpacing(6)
        self._sidebar_scroll.setWidget(self.sidebar_panel)

        sidebar_layout.addWidget(self._sidebar_scroll, 1)
        self._sidebar_space = QWidget()
        sidebar_layout.addWidget(self._sidebar_space, 1)
        self._sidebar_space.hide()

        version = QLabel(f"v{__version__}")
        version.setFont(Theme.caption())
        version.setStyleSheet(f"color: {Theme.TEXT_MUTED}; padding: 8px;")
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sidebar_layout.addWidget(version)

        self.night_button = QPushButton("红光夜视")
        self.night_button.setCheckable(True)
        self.night_button.setToolTip("整窗切换为暗红色；夜视期间星图采用 2D。")
        self.night_button.setChecked(config.pro_settings.get("night_vision", False))
        self.night_button.toggled.connect(self._night_mode)
        sidebar_layout.addWidget(self.night_button)
        self.nav_buttons["sky"].setChecked(True)

    def _night_mode(self, enabled, persist=True):
        from app.core.night_vision import NightVision
        config.pro_settings["night_vision"] = enabled
        sky = self._views.get("sky")
        if enabled and sky:
            sky._ensure_2d_chart()
        NightVision.instance().set_enabled(enabled)
        if sky:
            if not enabled and persist:
                sky._maybe_restore_gl()
            sky._update_renderer_status()
        if persist:
            try:
                config.save()
            except OSError:
                self.night_button.setToolTip("夜视已在本次运行切换；配置目录无法保存。")

    def _create_content(self):
        self.content = QWidget()
        self.content.setStyleSheet(f"background: {Theme.BG_PRIMARY};")
        self.content.resizeEvent = lambda e: self._on_content_resize(e.size().width(), e.size().height())

        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self.stacked = QStackedWidget()

        sky = SkyView(sidebar_panel=self.sidebar_panel_layout)
        sky.setStyleSheet(f"QWidget#view {{ background: {Theme.BG_PRIMARY}; }}")
        self._views["sky"] = sky
        self.stacked.addWidget(sky)

        content_layout.addWidget(self.stacked)

        self._hud = None
        set_star_chart_ref(sky.star_chart)

    def _on_content_resize(self, w, h):
        if getattr(self, "_hud", None) is not None:
            self._hud.setFixedSize(min(280, w - 20), self._hud.sizeHint().height())
            self._hud.move(w - self._hud.width() - 6, h - self._hud.height() - 6)

    def _on_resize_start(self):
        # 记录拖拽起点时的侧边栏宽度作为锚点，后续按「锚点 + 累计位移」计算，避免重复累加
        self._resize_anchor = self.sidebar.width()

    def _on_resize_drag(self, dx):
        new_w = max(self._min_sidebar, min(self._sidebar_limit(), self._resize_anchor + dx))
        if new_w != self._sidebar_width:
            self._sidebar_width = new_w
            self.sidebar.setFixedWidth(new_w)

    def _on_resize_release(self):
        # 松手后持久化宽度，重启后保持（拖拽中不再每次写配置，避免抖动）
        try:
            config.pro_settings["sidebar_width"] = self._sidebar_width
            config.save()
        except Exception:
            pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            width = min(self._sidebar_width, self._sidebar_limit())
            self.sidebar.setFixedWidth(width)
            self._resizer.setEnabled(self._sidebar_limit() > self._min_sidebar)

    def _sidebar_limit(self):
        # Leave enough space for the working page even after restoring a wide sidebar.
        return max(self._min_sidebar, min(self._max_sidebar, self.width() - 680))

    def _switch_view(self, key):
        if key == self._current_key:
            return
        is_cached = key in self._views
        view = self._get_or_create_view(key)
        if view is None:
            return
        self._navigation_epoch += 1
        self._initial_sky_pending = False
        self._current_key = key

        for k, btn in self.nav_buttons.items():
            btn.setChecked(k == key)

        self.stacked.setCurrentWidget(view)
        self._sidebar_scroll.setVisible(key == "sky")
        self._sidebar_space.setVisible(key != "sky")
        self._update_hud_visibility()
        if is_cached:
            self.loading.hide()
            try:
                if hasattr(view, "on_show"):
                    view.on_show()
            except Exception:
                pass
        else:
            self.loading.show("加载中...")
            epoch = self._navigation_epoch
            safe_single_shot(0, lambda: self._finish_switch(view, epoch))

    def _finish_switch(self, view, epoch):
        if self._shutting_down or epoch != self._navigation_epoch:
            return
        try:
            if hasattr(view, "on_show"):
                view.on_show()
        except Exception:
            traceback.print_exc()
        if epoch == self._navigation_epoch:
            self.loading.hide()

    def _send_to_workbench(self, target):
        self._switch_view("observing")
        view = self._views["observing"]
        view.import_target(target)

    def _send_to_equipment(self, target):
        self._switch_view("equipment")
        self._views["equipment"].set_target(target["name"], target["ra_deg"], target["dec_deg"],
                                            target.get("ephemeris_key"))

    def _locate_catalog_target(self, target):
        from app.api.observing_catalog import target_position
        from app.core.time_utils import site_now
        chart = self._views["sky"].star_chart
        moment = chart.current_time() if hasattr(chart, "current_time") else site_now()
        pos = target_position(target, moment)
        if pos is None or pos[2] < 0:
            self._views["observing"].status.setText("此目标在当前星图时刻不可见，可在整夜计划中查看升起时段。")
            return
        self._switch_view("sky")
        chart.guide_goto(pos[2], pos[3])

    def _on_pointing(self, alt, az):
        sky = self._views.get("sky")
        if sky is not None and hasattr(sky, "set_pointing"):
            sky.set_pointing(alt, az)

    def closeEvent(self, event):
        # 标记进入退出流程，所有延迟/后台回调可据此跳过对已销毁控件的操作
        self._shutting_down = True
        from app.core.shutdown import set_shutting_down
        set_shutting_down(True)
        equipment = self._views.get("equipment")
        if equipment is not None:
            equipment.shutdown()
        settings = self._views.get("settings")
        if settings is not None and hasattr(settings, "stop_pointing"):
            try:
                settings.stop_pointing()
            except Exception:
                pass
        # 持久化最新配置（侧栏宽度、专业设置等可能仅在退出时未落盘的部分）
        try:
            config.save()
        except Exception:
            pass
        # Top-level widgets are not QObject children of QApplication.
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        timers = self.findChildren(QTimer)
        if app:
            timers.extend(app.findChildren(QTimer))
        for t in timers:
            try:
                t.stop()
            except Exception:
                pass
        # 清空排队工作，并给已经启动的任务留出收尾时间。
        from app.core.background_worker import cancel_all
        if not cancel_all():
            # 仍有任务未退出（罕见，多为网络/IO 挂起），关闭时不阻塞用户
            print("[closeEvent] 后台任务超时未结束，强制关闭窗口", flush=True)
        event.accept()

    def _update_hud_visibility(self):
        visible = bool(config.is_pro and self._current_key == "sky")
        if self._hud is None:
            if not visible:
                return
            from app.widgets.hud_panel import HudPanel
            self._hud = HudPanel(self.content)
        self._hud.setVisible(visible)
        if visible:
            self._on_content_resize(self.content.width(), self.content.height())
            self._hud.raise_()

    def _on_mode_changed(self, mode):
        is_pro = mode == "professional"
        self._sidebar_scroll.setVisible(self._current_key == "sky")
        if hasattr(self, 'mode_toggle'):
            self.mode_toggle._update_display()
        self._update_hud_visibility()
        for view in self._views.values():
            if hasattr(view, "on_mode_changed"):
                try:
                    view.on_mode_changed(mode)
                except Exception:
                    traceback.print_exc()
