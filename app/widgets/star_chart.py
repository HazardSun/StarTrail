import math
import traceback
import time
from datetime import datetime
from functools import lru_cache

STAR_DATA = {
    "天狼星": ("A1V", 8.6, "蓝白", "sirius"), "老人星": ("F0II", 310, "黄白", "canopus"),
    "大角星": ("K0III", 37, "橙黄", "arcturus"), "织女星": ("A0V", 25, "蓝白", "vega"),
    "五车二": ("G3III", 43, "黄白", "capella"), "参宿七": ("B8Ia", 860, "蓝白", "rigel"),
    "南河三": ("F5IV-V", 11, "黄白", "procyon"), "参宿四": ("M2Iab", 640, "红", "betelgeuse"),
    "水委一": ("B6V", 144, "蓝白", "achernar"), "牛郎星": ("A7V", 17, "黄白", "altair"),
    "毕宿五": ("K5III", 65, "橙红", "aldebaran"), "角宿一": ("B1V", 250, "蓝白", "spica"),
    "心宿二": ("M1.5Iab", 550, "红", "antares"), "北河三": ("K0III", 34, "橙黄", "pollux"),
    "北落师门": ("A3V", 25, "黄白", "fomalhaut"), "天津四": ("A2Ia", 2600, "蓝白", "deneb"),
    "轩辕十四": ("B7V", 79, "蓝白", "regulus"), "土司空": ("K0III", 39, "橙黄", "diphda"),
    "马腹一": ("B1III", 490, "蓝白", "hadar"), "十字架二": ("B0.5IV", 320, "蓝白", "acrux"),
    "尾宿八": ("B2IV", 470, "蓝白", "shaula"),
    "北斗一": ("A1V", 83, "蓝白", "dubhe"), "北斗二": ("A0V", 80, "蓝白", "merak"),
    "北斗三": ("A1V", 89, "蓝白", "phecda"), "北斗四": ("A0V", 130, "蓝白", "megrez"),
    "北斗五": ("F0V", 90, "黄白", "alioth"), "北斗六": ("F8V", 44, "黄白", "mizar"),
    "北斗七": ("A1V", 83, "蓝白", "alkaid"),
    "辇道增七": ("K0III", 380, "橙黄", "albireo"), "渐台二": ("M3II", 1200, "红", "sheliak"),
    "天大将军": ("K2III", 220, "橙", "almach"),
}

PLANET_DATA_INFO = {
    "水星": ("类地行星", 4879, "最小行星"), "金星": ("类地行星", 12104, "最热行星"),
    "火星": ("类地行星", 6792, "红色星球"), "木星": ("气态巨行星", 142984, "最大行星"),
    "土星": ("气态巨行星", 120536, "有光环"), "天王星": ("冰巨行星", 51118, "侧躺自转"),
    "海王星": ("冰巨行星", 49528, "最远行星"),
}


from PySide6.QtWidgets import QWidget, QSizePolicy
from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, QRect, Signal, QElapsedTimer
from app.core.shutdown import safe_single_shot
from PySide6.QtGui import (QPainter, QColor, QPen, QBrush, QLinearGradient,
                           QRadialGradient, QFont, QPainterPath, QFontMetrics,
                           QMouseEvent, QWheelEvent, QPixmap)

from app.theme import Theme
from app.config import config
from app.core.time_utils import site_now, to_site
from app.api.astronomy_api import sky, DEVICE_CONFIGS, _approx_lst
from app.widgets import sky_lines
from app.widgets.sky_scene import SkyScene
from app.widgets.moon_phase import moon_bright_path, moon_illumination
from app.widgets.sky_chart_mixin import SkyChartMixin
from app.widgets import sky_catalog_render as catalog_render
from app.widgets.aircraft_identity import aircraft_model_text
from app.widgets.sky_projection import (PROJECTION_KEYS, PROJECTION_NAMES,
                                        DOME_INITIAL_ALT, DOME_INITIAL_AZ, DOME_VERTICAL_FOV,
                                        altitude_ring_radius, drag_dome, project, unproject)


def _c(hex_color, alpha=255):
    return Theme.qcolor(hex_color, alpha if alpha < 255 else None)


@lru_cache(maxsize=512)
def _star_brushes(color, alpha):
    tint = QColor(color)
    tint.setAlpha(alpha)
    return QBrush(tint), QBrush(QColor(255, 255, 255, alpha // 3))


def _num(value, default=0.0):
    """把外部数据（API / 缓存 / 用户配置）里的字段安全转成 float。

    上游 ADS-B、TLE、天气等接口时常返回 ``None`` / 空串 / 字符串数字，
    直接参与算术会在 ``paintEvent`` 里抛异常并砍掉整帧后续绘制。
    """
    if value is None or isinstance(value, bool):
        return default
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return f


_GRADIENT_CACHE_LIMIT = 256

def _get_gradient(cache, key, factory):
    if key not in cache:
        if len(cache) >= _GRADIENT_CACHE_LIMIT:
            cache.pop(next(iter(cache)))
        cache[key] = factory()
    return cache[key]


def _make_glow(color, radius, alpha=40):
    g = QRadialGradient(QPointF(0.5, 0.5), 0.5)
    c = QColor(color)
    g.setColorAt(0, QColor(c.red(), c.green(), c.blue(), alpha))
    g.setColorAt(1, QColor(c.red(), c.green(), c.blue(), 0))
    g.setCoordinateMode(QRadialGradient.CoordinateMode.ObjectBoundingMode)
    return g


HOVER_RADIUS = 12
MAX_DSO_LABELS = 18          # 限制同时显示的 DSO 标签数量，避免标签泛滥遮盖星图
MAX_DSO_DRAW = 600           # 每帧最多绘制的 DSO 数量（增强目录下避免卡顿）

# 深空天体按类型着色，便于在星图中区分星云/星团/星系
_DSO_CAT_COLORS = {
    "nebula": "#E9915D",    # 星云：橙
    "cluster": "#7EC8E3",   # 星团：青
    "galaxy": "#B284E0",    # 星系：紫
    "other": "#F87171",     # 其他：红
}


def _dso_label(obj: dict) -> str:
    """DSO 显示名：有中文名时 "M031 仙女座星系"，否则 "M031 (NGC0224)"。

    dso_catalog.json 的 name 形如 "M011 (NGC6705)"，cn 是中文专名。
    """
    cn = (obj.get("cn") or "").strip()
    raw = str(obj.get("name", "") or "").strip()
    oid = raw.split("(")[0].strip() if "(" in raw else raw
    if cn:
        return f"{oid} {cn}"
    common = (obj.get("common") or "").strip()
    if common:
        return f"{oid} {common}"
    return raw or oid or "?"


class ProjectedSkyChart(SkyChartMixin):
    mode_changed = Signal()
    time_changed = Signal(object)

    def __init__(self, parent=None, scene=None):
        super().__init__(parent)
        self._scene = scene or SkyScene()
        self._retired = False
        self._refresh_generation = 0
        self._dso_visibility = []
        self.setMinimumSize(500, 400)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._stars = []
        self._planets = []
        self._sun = None
        self._moon = None
        self._satellites = []
        self._aircraft = []
        self._aircraft_warnings = []
        self._dsos = []
        self._minor = []
        self._const_lines = {}

        self._projection = "zenith"
        self._dome_alt, self._dome_az = DOME_INITIAL_ALT, DOME_INITIAL_AZ
        self._dome_labels = []
        self._sim_dt = None            # 非 None 表示正在模拟某个时刻
        self._sim_speed = 0.0          # 每秒推进的仿真秒数，0 = 暂停
        self._last_sim_speed = 600.0
        self._sim_last_tick = None
        self._sim_last_refresh = 0.0
        self._refresh_inflight = False
        self._refresh_pending = False

        self._view_scale = 1.0
        self._view_offset = QPointF(0, 0)
        self._min_scale = 0.3
        self._max_scale = 8.0
        self._is_panning = False
        self._pan_start = QPointF(0, 0)
        self._pan_offset_start = QPointF(0, 0)

        self._hit_stars = []
        self._hit_planets = []
        self._hit_suns = []
        self._hit_moons = []
        self._hit_satellites_list = []
        self._hit_aircraft = []
        self._hit_dsos = []
        self._hit_minor = []
        self._hovered_obj = None
        self._selected_obj = None
        self._mouse_pos = None

        self._device_index = 0
        self._device_config = DEVICE_CONFIGS[0]

        self._camera_fov = None
        self._fov_center = QPointF(0, 0)
        self._fov_dragging = False
        self._fov_drag_start = QPointF(0, 0)
        self._fov_center_start = QPointF(0, 0)

        self._show_stars = True
        self._show_planets = True
        self._show_sun_moon = True
        self._show_satellites = True
        self._show_aircraft = True
        self._show_dso = True
        self._show_dso_nebula = True
        self._show_dso_cluster = True
        self._show_dso_galaxy = True
        self._show_minor = True
        self._show_constellations = True
        self._show_fov = True

        self._gradient_cache = {}
        self._last_paint_ms = 0

        # E15：静态星场缓存（背景/网格/星座线/背景星/恒星）。
        # 悬停、选中、FOV、状态栏仍逐帧绘制；视角/数据/时间变化时失效。
        self._static_pixmap = None
        self._static_size = None
        self._static_dpr = 0.0
        self._static_dirty = True

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start(1000)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self.refresh)

        self._zoom_label_timer = QTimer(self)
        self._zoom_label_timer.setSingleShot(True)
        self._zoom_label_timer.timeout.connect(lambda: setattr(self, '_show_zoom_label', False) or self.update())
        self._show_zoom_label = False

        # 悬停重绘合并：~20ms 定时器，把每次鼠标移动的全量重绘降为最多 ~50fps
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(20)
        self._hover_timer.timeout.connect(self.update)

        self._info_panel_rect = QRectF()
        self._info_close_rect = QRectF()
        self._scene_observed_at = None
        self._scene_latitude = None
        self._scene_longitude = None
        self._drag_threshold = 5
        self._press_pos = None

        self._elapsed = QElapsedTimer()

        safe_single_shot(0, self._deferred_init)

    def view_center(self):
        w, h = self.width(), self.height()
        if w < 10 or h < 10:
            return None
        return self._screen_to_sky(w / 2, h / 2, w / 2, h / 2, self._base_radius(w, h))

    def _deferred_init(self):
        if not self.accepts_updates():
            return
        self.ensure_fresh()
        self._refresh_timer.start(self._refresh_interval_ms())
        self._network_timer = QTimer(self)
        self._network_timer.timeout.connect(self._refresh_network)
        self._network_timer.start(600000)
        safe_single_shot(3000, self._refresh_network)

    # =========================================================================
    # 时间与投影
    # =========================================================================
    def current_time(self) -> datetime:
        return to_site(self._sim_dt) if self._sim_dt is not None else site_now()

    def is_simulating(self) -> bool:
        return self._sim_dt is not None

    def sim_speed(self) -> float:
        return self._sim_speed

    def projection(self) -> str:
        return self._projection

    def set_projection(self, key: str, *, refresh=True):
        if key not in PROJECTION_KEYS or key == self._projection:
            return
        self._projection = key
        self._is_panning = False
        self._fov_dragging = False
        self._press_pos = None
        self._view_scale = 1.0
        self._view_offset = QPointF(0, 0)
        self._hovered_obj = None
        self.invalidate_static_cache()
        self.update()
        if key == "dome" and refresh:
            self.refresh()
        self._emit_time()

    def set_simulation_time(self, dt: datetime):
        if not isinstance(dt, datetime):
            return
        self._sim_dt = to_site(dt)
        self._sim_last_tick = time.monotonic()
        self._sim_last_refresh = self._sim_last_tick
        self.refresh()
        self._emit_time()

    def step_time(self, seconds: float):
        base = self.current_time()
        self._sim_dt = datetime.fromtimestamp(base.timestamp() + float(seconds), base.tzinfo)
        self._sim_last_tick = time.monotonic()
        self.refresh()
        self._emit_time()

    def set_time_speed(self, speed: float):
        """speed>0 开始/继续模拟；speed=0 暂停但保留当前模拟时刻。"""
        speed = max(0.0, float(speed))
        if self._sim_dt is None:
            self._sim_dt = site_now()
        if speed > 0:
            self._last_sim_speed = speed
        self._sim_speed = speed
        self._sim_last_tick = time.monotonic()
        self._sim_last_refresh = self._sim_last_tick
        self.refresh()
        self._emit_time()

    def pause_time(self):
        self.set_time_speed(0.0)

    def resume_time(self):
        self.set_time_speed(self._last_sim_speed or 600.0)

    def reset_time(self):
        self._sim_dt = None
        self._sim_speed = 0.0
        self._sim_last_tick = None
        self.refresh()
        self._refresh_network()
        self._emit_time()

    def _emit_time(self):
        self.time_changed.emit({
            "dt": self.current_time(),
            "simulating": self.is_simulating(),
            "speed": self._sim_speed,
            "projection": self._projection,
        })

    def refresh(self):
        if not self.accepts_updates():
            return
        self._sync_live_context()
        dt = self.current_time()
        # 立即失效：模式/图层/位置变化后不等后台数据返回，先按当前数据重建。
        self.invalidate_static_cache()
        self.update()
        self._refresh_async(dt)

    def _refresh_async(self, dt):
        from app.core.background_worker import run_scene_background

        if not self.accepts_updates():
            return
        self._refresh_generation += 1
        generation = self._refresh_generation
        if self._refresh_inflight:
            self._refresh_pending = True
            return
        self._refresh_inflight = True
        self._active_scene_key = self._scene_key()
        scene = self._scene
        device = dict(self._device_config)
        is_pro = config.is_pro
        dome = self._projection == "dome"

        def _compute():
            if dome:
                return scene.compute(dt, device, is_pro, include_dso=True)
            return scene.compute(dt, device, is_pro)

        def _finish():
            self._refresh_inflight = False
            if self.accepts_updates() and self._refresh_pending:
                self._refresh_pending = False
                self.refresh()

        def _on_done(snapshot):
            try:
                if not self.accepts_updates() or generation != self._refresh_generation:
                    return
                scene.apply(snapshot)
                scene.apply_to(self)
                self._applied_scene_key = self._active_scene_key
                self._last_scene_update = time.monotonic()
                self.invalidate_static_cache()
                self.update()
                self.scene_ready.emit()
            finally:
                _finish()

        def _on_error(_err):
            _finish()

        try:
            run_scene_background(_compute, on_finished=_on_done, on_error=_on_error)
        except Exception:
            self._refresh_inflight = False
            self._refresh_pending = False

    def _on_network_done(self, result):
        if not self.accepts_updates() or self.is_simulating():
            return
        try:
            sats, acs = result
        except Exception:
            sats, acs = [], []
        self._scene.apply_network(sats, acs)
        self._scene.apply_network_to(self)
        self._compute_aircraft_warnings()
        self.invalidate_static_cache()
        self.update()

    def _compute_aircraft_warnings(self):
        """邻近告警计算（仅在数据刷新 / 选中变化时调用一次，结果缓存复用）。"""
        if (not config.is_pro or not self._selected_obj or not self._aircraft
                or self._selected_obj.get("type") == "aircraft"):
            self._aircraft_warnings = []
            return
        from app.api.adsb_api import check_aircraft_proximity
        target_alt = self._selected_obj.get("altitude", 0)
        target_az = self._selected_obj.get("azimuth", 0)
        self._aircraft_warnings = check_aircraft_proximity(self._aircraft, target_alt, target_az)

    def _tick(self):
        now_mono = time.monotonic()
        if self._sim_dt is not None and self._sim_speed > 0:
            elapsed = now_mono - (self._sim_last_tick or now_mono)
            seconds = min(5.0, max(0.0, elapsed)) * self._sim_speed
            self._sim_dt = datetime.fromtimestamp(self._sim_dt.timestamp() + seconds, self._sim_dt.tzinfo)
            self._sim_last_tick = now_mono
            if not self._refresh_inflight and now_mono - self._sim_last_refresh >= 0.9:
                self._sim_last_refresh = now_mono
                self.refresh()
                self._emit_time()
        else:
            self._sim_last_tick = now_mono

    # =========================================================================
    # 坐标转换
    # =========================================================================
    def _sky_to_screen(self, alt_deg, az_deg, cx, cy, radius):
        # 天顶在图心、地平线在外圈（与 README §4.3 一致）。
        # 旧实现把 alt=90 投到外圈、alt=0 投到图心，整张星图径向翻转，
        # 与罗盘方位标注自相矛盾；这里统一走 sky_projection。
        return project(self._projection, alt_deg, az_deg, cx, cy, radius,
                       look_alt=self._dome_alt, look_az=self._dome_az)

    def _base_radius(self, w, h):
        if self._projection == "dome":
            return (h / 2) / math.tan(math.radians(DOME_VERTICAL_FOV / 2))
        # 全景模式把 360° 方位铺满整个控件宽度；圆图取短边的 42%
        if self._projection == "pano":
            return w * 0.5
        return min(w, h) * 0.42

    def _segment_ok(self, a, b, radius):
        """全景模式在 ±180° 接缝处不画跨屏长线。"""
        if a is None or b is None:
            return False
        if self._projection != "pano":
            return True
        return abs(a.x() - b.x()) <= radius * 1.2

    def _apply_view(self, cx, cy, radius):
        if self._projection == "dome":
            return cx, cy, radius * self._view_scale
        ecx = cx + self._view_offset.x()
        ecy = cy + self._view_offset.y()
        erad = radius * self._view_scale
        return ecx, ecy, erad

    def _screen_to_sky(self, sx, sy, cx, cy, radius):
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        return unproject(self._projection, sx, sy, ecx, ecy, erad,
                         look_alt=self._dome_alt, look_az=self._dome_az)

    # =========================================================================
    # 事件处理
    # =========================================================================
    def wheelEvent(self, event: QWheelEvent):
        old_scale = self._view_scale
        factor = 1.1 if event.angleDelta().y() > 0 else 1 / 1.1
        new_scale = max(self._min_scale, min(self._max_scale, old_scale * factor))
        if self._projection != "dome" and old_scale > 0:
            ratio = new_scale / old_scale
            self._view_offset = QPointF(self._view_offset.x() * ratio,
                                        self._view_offset.y() * ratio)
        self._view_scale = new_scale
        self._hovered_obj = None
        self._show_zoom_label = True
        self._zoom_label_timer.start(1500)
        self.invalidate_static_cache()
        self.update()

    def _sensor_path(self):
        from app.widgets.optical_frame import frame_path
        w, h = self.width(), self.height()
        radius = self._base_radius(w, h)
        cx, cy, scale = self._apply_view(w / 2, h / 2, radius)
        px = w / 2 + self._fov_center.x()
        py = h / 2 + self._fov_center.y()
        center = self._screen_to_sky(px, py, w / 2, h / 2, radius)
        return frame_path(self._camera_fov, center,
                          lambda a, z: self._sky_to_screen(a, z, cx, cy, scale),
                          seam=scale if self._projection == "pano" else None)

    def _get_fov_rect(self):
        if self._show_fov and self._camera_fov and self._camera_fov.get("show", True):
            return self._sensor_path().boundingRect()
        return None

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position()
            fr = self._get_fov_rect()
            if fr and fr.contains(event.position()):
                self._fov_dragging = True
                self._fov_drag_start = event.position()
                self._fov_center_start = QPointF(self._fov_center)
                return
            self._pan_start = event.position()
            self._pan_offset_start = QPointF(self._view_offset)
            if self._projection == "dome":
                cx, cy = self.width() / 2, self.height() / 2
                self._pan_dome_start = (self._dome_alt, self._dome_az)
                self._pan_anchor = self._screen_to_sky(
                    self._pan_start.x(), self._pan_start.y(), cx, cy,
                    self._base_radius(self.width(), self.height()))
            self._is_panning = False

    def mouseMoveEvent(self, event: QMouseEvent):
        self._mouse_pos = event.position()
        pos = event.position()
        if not event.buttons() & Qt.MouseButton.LeftButton:
            self._press_pos = None
            self._is_panning = False
            self._fov_dragging = False

        if self._fov_dragging:
            delta = pos - self._fov_drag_start
            self._fov_center = QPointF(
                self._fov_center_start.x() + delta.x(),
                self._fov_center_start.y() + delta.y()
            )
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            return

        if (not self._is_panning and self._press_pos is not None
                and (pos - self._press_pos).manhattanLength() > self._drag_threshold):
            self._is_panning = True
            self._hovered_obj = None
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

        if self._is_panning:
            if self._projection == "dome":
                focal = self._base_radius(self.width(), self.height()) * self._view_scale
                self.set_look_direction(*drag_dome(self._pan_anchor, *self._pan_dome_start,
                                                   self._pan_start, pos, self.width() / 2,
                                                   self.height() / 2, focal))
                return
            delta = pos - self._pan_start
            self._view_offset = QPointF(
                self._pan_offset_start.x() + delta.x(),
                self._pan_offset_start.y() + delta.y()
            )
            self.invalidate_static_cache()
            self.update()
        else:
            fr = self._get_fov_rect()
            cursor = Qt.CursorShape.SizeAllCursor if fr and fr.contains(pos) else Qt.CursorShape.ArrowCursor
            if self.cursor().shape() != cursor:
                self.setCursor(cursor)
            hit = self._hit_test(pos)
            if hit != self._hovered_obj or config.is_pro:
                self._hovered_obj = hit
                if not self._hover_timer.isActive():
                    self._hover_timer.start()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._fov_dragging:
            self._fov_dragging = False
            self._press_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if not self._is_panning and self._press_pos:
                pos = event.position()
                if self._selected_obj:
                    if self._info_close_rect.contains(pos):
                        self._selected_obj = None
                        self._info_close_rect = QRectF()
                        self._compute_aircraft_warnings()
                        self._is_panning = False
                        self._press_pos = None
                        self.setCursor(Qt.CursorShape.ArrowCursor)
                        self.update()
                        return
                    if self._info_panel_rect.contains(pos):
                        self._is_panning = False
                        self._press_pos = None
                        self.setCursor(Qt.CursorShape.ArrowCursor)
                        return
                hit = self._hit_test(pos)
                self._toggle_selection(hit)
                self._compute_aircraft_warnings()
                self.update()
            self._is_panning = False
            self._press_pos = None
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def set_look_direction(self, alt, az):
        """把视野中心移到给定 Alt/Az（不改变缩放），供设备指向使用。"""
        try:
            alt = float(alt)
            az = float(az) % 360.0
        except (TypeError, ValueError):
            return
        if not (math.isfinite(alt) and math.isfinite(az)):
            return
        if self._projection == "dome":
            self._dome_alt = max(-90.0, min(90.0, alt))
            self._dome_az = az
            self._hovered_obj = None
            self.invalidate_static_cache()
            self.update()
            return
        alt = max(0.0, min(90.0, alt))
        w, h = self.width(), self.height()
        if w <= 10 or h <= 10:
            return
        cx, cy = w / 2, h / 2
        radius = self._base_radius(w, h)
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        p = self._sky_to_screen(alt, az, ecx, ecy, erad)
        self._view_offset = QPointF(
            self._view_offset.x() - (p.x() - cx),
            self._view_offset.y() - (p.y() - cy),
        )
        self.invalidate_static_cache()
        self.update()

    def guide_goto(self, alt, az):
        """Rotate view to center on given altitude/azimuth."""
        self._hovered_obj = None
        self._view_scale = 2.0
        self._view_offset = QPointF(0, 0)
        self._fov_center = QPointF(0, 0)
        if self._projection == "dome":
            self.set_look_direction(alt, az)
            return
        w, h = self.width(), self.height()
        if w > 10 and h > 10:
            cx, cy = w / 2, h / 2
            radius = self._base_radius(w, h)
            ecx, ecy, erad = self._apply_view(cx, cy, radius)
            p = self._sky_to_screen(alt, az, ecx, ecy, erad)
            dx = p.x() - cx
            dy = p.y() - cy
            self._view_offset = QPointF(-dx, -dy)
        self.invalidate_static_cache()
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_R:
            self._hovered_obj = None
            self._view_scale = 1.0
            self._view_offset = QPointF(0, 0)
            if self._projection == "dome":
                self._dome_alt, self._dome_az = DOME_INITIAL_ALT, DOME_INITIAL_AZ
            self.invalidate_static_cache()
            self.refresh()
            self._show_zoom_label = True
            self._zoom_label_timer.start(1500)
            self.update()
            return

        # 方向键转天区（伪 AR）：左/上 = 视野向左/上移动
        arrow_step = 48.0
        key = event.key()
        if self._projection == "dome":
            directions = {Qt.Key.Key_Left: (0, -1), Qt.Key.Key_Right: (0, 1),
                          Qt.Key.Key_Up: (1, 0), Qt.Key.Key_Down: (-1, 0)}
            if key in directions:
                self._hovered_obj = None
                pitch, yaw = directions[key]
                step = 7.5 / self._view_scale
                self.set_look_direction(self._dome_alt + pitch * step, self._dome_az + yaw * step)
                return
        if key == Qt.Key.Key_Left:
            self._view_offset += QPointF(arrow_step, 0)
        elif key == Qt.Key.Key_Right:
            self._view_offset += QPointF(-arrow_step, 0)
        elif key == Qt.Key.Key_Up:
            self._view_offset += QPointF(0, arrow_step)
        elif key == Qt.Key.Key_Down:
            self._view_offset += QPointF(0, -arrow_step)
        else:
            super().keyPressEvent(event)
            return
        self._hovered_obj = None
        self.invalidate_static_cache()
        self.update()

    # =========================================================================
    # 碰撞检测
    # =========================================================================
    def _hit_items(self):
        return (self._hit_suns + self._hit_moons + self._hit_satellites_list
                + self._hit_aircraft + self._hit_planets + self._hit_stars
                + self._hit_dsos + self._hit_minor)

    def _make_tooltip(self, obj):
        lines = [f"<b>{obj.get('name', '?')}</b>"]
        obj_type = obj.get("type", "")
        if obj_type == "sun":
            lines.append("☀️ 太阳")
        elif obj_type == "moon":
            ph = obj.get("phase", {})
            if ph:
                lines.append(f"{ph.get('icon', '🌙')} {ph.get('name', '')}")
        if "mag" in obj:
            lines.append(f"星等: {obj['mag']}")
        if "magnitude" in obj:
            lines.append(f"星等: {obj['magnitude']}")
        lines.append(f"高度: {obj['altitude']:.1f}°")
        lines.append(f"方位: {obj['azimuth']:.1f}°")
        if obj_type == "satellite" and obj.get("distance_km"):
            lines.append(f"距离: {obj['distance_km']:.0f} km")
        if obj_type == "aircraft":
            airline = obj.get("airline") or obj.get("operator") or obj.get("registered_owner")
            if airline:
                lines.append(f"航司: {airline}")
            if obj.get("altitude_ft") is not None:
                lines.append(f"高度: {obj['altitude_ft']:.0f} ft")
            if obj.get("velocity_kmh") is not None:
                lines.append(f"速度: {obj['velocity_kmh']:.0f} km/h")
            if obj.get("distance_km") is not None:
                lines.append(f"距离: {obj['distance_km']:.1f} km")
            if obj.get("heading") is not None:
                lines.append(f"航向: {obj['heading']:.0f}°")
            if obj.get("country"):
                lines.append(f"注册地: {obj['country']}")
        if "ra" in obj and config.is_pro:
            # 恒星与 DSO 的 ra 是度，其余天体是小时
            ra_h = obj["ra"] / 15.0 if obj_type in ("star", "dso") else obj["ra"]
            lines.append(f"RA: {ra_h:.2f}h  Dec: {obj['dec']:.1f}°")
        if obj_type in ("asteroid", "comet") and obj.get("distance_au"):
            lines.append(f"距离: {obj['distance_au']:.2f} AU")
        return "<br>".join(lines)

    # =========================================================================
    # 绘制
    # =========================================================================
    def invalidate_static_cache(self):
        """视角/时间/数据/图层变化时调用；下一次 paint 重建静态星场位图。"""
        self._static_dirty = True

    def _static_cache_hit(self):
        try:
            dpr = float(self.devicePixelRatioF())
        except Exception:
            dpr = 1.0
        return (not self._static_dirty and self._static_pixmap is not None
                and self._static_size == self.size()
                and abs(self._static_dpr - dpr) < 1e-6)

    def _build_static_pixmap(self):
        w, h = self.width(), self.height()
        try:
            dpr = float(self.devicePixelRatioF())
        except Exception:
            dpr = 1.0
        pm = self._static_pixmap
        if pm is None or self._static_size != self.size() or self._static_dpr != dpr:
            pm = QPixmap(max(1, math.ceil(w * dpr)), max(1, math.ceil(h * dpr)))
            pm.setDevicePixelRatio(dpr)
        p = QPainter(pm)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._paint_static_scene(p, w, h)
        finally:
            p.end()
        self._static_pixmap = pm
        self._static_size = self.size()
        self._static_dpr = dpr
        self._static_dirty = False
        return pm

    def _paint_static_scene(self, painter, w, h):
        """E15 静态层：背景/天顶/网格/星座线/背景星/恒星。"""
        cx, cy = w / 2, h / 2
        radius = self._base_radius(w, h)
        if self._projection == "dome":
            self._dome_labels.clear()
            self._draw_dome_ground(painter, w, h)
        elif h > 0:
            gradient = QLinearGradient(0, 0, 0, h)
            gradient.setColorAt(0.0, QColor("#050812"))
            gradient.setColorAt(0.3, QColor("#0A1025"))
            gradient.setColorAt(0.7, QColor("#0D1530"))
            gradient.setColorAt(1.0, QColor("#080C1A"))
            painter.fillRect(self.rect(), gradient)
        self._draw_zenith_marker(painter, cx, cy, radius)
        self._draw_grid(painter, cx, cy, radius)
        if self._show_constellations:
            self._draw_constellation_lines(painter, cx, cy, radius)
        if self._show_stars:
            self._draw_stars(painter, cx, cy, radius)
        # 视角静止时，这些天体与恒星一起复用同一份软件绘制缓存。
        if self._show_sun_moon:
            self._draw_sun(painter, cx, cy, radius)
            self._draw_moon(painter, cx, cy, radius)
        if self._show_satellites:
            self._draw_satellites(painter, cx, cy, radius)
        if self._show_planets:
            self._draw_planets(painter, cx, cy, radius)
        if self._show_minor:
            self._draw_minor(painter, cx, cy, radius)
        if self._show_dso:
            self._draw_dso(painter, cx, cy, radius)
        if self._projection == "dome":
            self._paint_dome_labels(painter)

    def _paint_dome_labels(self, painter):
        painter.setFont(Theme.caption())
        metrics = painter.fontMetrics()
        bounds = QRectF(self.rect()).adjusted(4, 3, -4, -26)
        occupied = [QRectF(pt.x() - r, pt.y() - r, 2*r, 2*r)
                    for _, pt, r, _, _ in self._dome_labels]
        for _, pt, r, text, color in sorted(self._dome_labels, key=lambda entry: entry[0]):
            width = metrics.horizontalAdvance(text) + 4
            height = metrics.height() + 2
            x, y = pt.x(), pt.y()
            for left, top in ((x+r+3, y-height/2), (x-width/2, y-r-height-2),
                              (x-r-width-3, y-height/2), (x-width/2, y+r+2)):
                box = QRectF(left, top, width, height)
                if bounds.contains(box) and all(not old.intersects(box) for old in occupied):
                    painter.setPen(color)
                    painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
                    occupied.append(box)
                    break

    def showEvent(self, event):
        super().showEvent(event)
        if self._sim_dt is not None:
            self._sim_last_tick = time.monotonic()
        for name, interval in (("_anim_timer", 1000),
                               ("_refresh_timer", self._refresh_interval_ms()),
                               ("_network_timer", 600000)):
            timer = getattr(self, name, None)
            if timer is not None and not timer.isActive():
                timer.start(interval)
        self.update()

    def hideEvent(self, event):
        # 隐藏的视图不应继续重算场景/卫星/航班，否则会占满全局 2 线程池，
        # 让可见星图的刷新排队。
        for name in ("_anim_timer", "_refresh_timer", "_network_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        super().hideEvent(event)

    def _paint_chart(self, *, use_cache):
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        self._elapsed.start()

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            cx, cy = w / 2, h / 2
            radius = self._base_radius(w, h)

            # 动态图层：航空器标签依赖选中/悬停优先级，FOV/悬停/信息面板也需每帧重画。
            self._hit_aircraft.clear()

            try:
                if not use_cache or not self._static_cache_hit():
                    self._hit_stars.clear()
                    self._hit_planets.clear()
                    self._hit_suns.clear()
                    self._hit_moons.clear()
                    self._hit_satellites_list.clear()
                    self._hit_dsos.clear()
                    self._hit_minor.clear()
                    if use_cache:
                        self._build_static_pixmap()
                    else:
                        self._paint_static_scene(painter, w, h)
                if use_cache:
                    painter.drawPixmap(0, 0, self._static_pixmap)

                self._draw_aircraft(painter, cx, cy, radius)
                self._draw_aircraft_warnings(painter)
                self._draw_camera_fov(painter, cx, cy, radius)
                self._draw_hover_highlight(painter)
            except Exception:
                traceback.print_exc()

            now = self.current_time()
            if self.is_simulating():
                speed = (f"{self._sim_speed:g}×" if self._sim_speed > 0 else "已暂停")
                time_txt = f"模拟 {now.strftime('%m-%d %H:%M:%S')} ({speed})"
            else:
                time_txt = now.strftime("%H:%M:%S")
            if self._projection == "dome":
                v_fov = math.degrees(2 * math.atan(cy / (radius * self._view_scale)))
                txt = (f"{config.city_name}  {time_txt}    方位 {self._dome_az:.0f}°    "
                       f"仰角 {self._dome_alt:+.0f}°    视场高度 {v_fov:.0f}°")
            else:
                dc = self._device_config
                stars_info = (f"{len(self._stars)} 颗恒星 (星等 ≤ {dc['mag_limit']})"
                              if dc["mag_limit"] < 99 else f"全天概览 · {len(self._stars)} 颗恒星")
                proj_name = PROJECTION_NAMES.get(self._projection, self._projection)
                txt = (f"{dc['icon']} {dc['name']}  |  {stars_info}  |  "
                       f"{config.city_name} {time_txt}  |  {proj_name}  |  {self._view_scale:.1f}x")
                center = self.view_center()
                if center:
                    txt += f"  |  指向 A{center['altitude']:.0f}° Z{center['azimuth']:.0f}°"
            painter.setPen(QPen(_c(Theme.TEXT_SECONDARY, 205) if self._projection == "dome"
                                else _c(Theme.TEXT_MUTED, 60), 1))
            painter.setFont(Theme.caption())
            painter.drawText(16, self.height() - 12, txt)

            if config.is_pro:
                painter.setPen(_c(Theme.TEXT_MUTED, 50))
                jd = sky.get_jd(now)
                mjd = round(jd - 2400000.5, 5)
                pro_info = f"JD {jd}  |  MJD {mjd}  |  Alt/Az 十字线"
                painter.drawText(16, self.height() - 2, pro_info)

            if self._mouse_pos and config.is_pro:
                self._draw_cursor_cross(painter, cx, cy, radius)

            if self._show_zoom_label:
                self._draw_zoom_indicator(painter, cx)

            self._info_close_rect = QRectF()
            try:
                if self._selected_obj:
                    self._draw_info_panel(painter, cx, cy, radius)
                elif self._hovered_obj and not self._is_panning:
                    self._draw_hover_info(painter)
            except Exception:
                traceback.print_exc()
        finally:
            painter.end()
        self._last_paint_ms = self._elapsed.nsecsElapsed() / 1_000_000

    # =========================================================================
    # 子绘制方法
    # =========================================================================
    def _draw_zenith_marker(self, painter, cx, cy, radius):
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        if self._projection == "dome":
            self._draw_dome_grid(painter, cx, cy, erad)
            return
        zoom = self._view_scale
        lw = max(1, int(1.5 / zoom))
        faint = int(50 / zoom)

        if self._projection == "pano":
            self._draw_pano_frame(painter, ecx, ecy, erad, zoom, lw)
            return

        painter.setPen(QPen(_c(Theme.TEXT_PRIMARY, faint), lw + 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(ecx, ecy), erad, erad)

        grad = QRadialGradient(QPointF(ecx, ecy), erad)
        grad.setColorAt(0.92, _c(Theme.TEXT_PRIMARY, 0))
        grad.setColorAt(0.98, _c(Theme.TEXT_PRIMARY, 12))
        grad.setColorAt(1.0, _c(Theme.TEXT_PRIMARY, 0))
        painter.setBrush(QBrush(grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(ecx, ecy), erad, erad)

        dash_pen = QPen(_c(Theme.TEXT_MUTED, int(35 / zoom)), lw, Qt.PenStyle.DashLine)
        painter.setPen(dash_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setFont(Theme.caption())
        for alt in (30, 60):
            rr = altitude_ring_radius(self._projection, alt, erad)
            if 0 < rr < erad:
                painter.drawEllipse(QPointF(ecx, ecy), rr, rr)
                painter.setPen(_c(Theme.TEXT_MUTED, int(90 / zoom)))
                painter.drawText(int(ecx + 4), int(ecy - rr + 12), f"{alt}°")
                painter.setPen(dash_pen)

        dir_size = max(4, int(8 / zoom))
        label_dist = erad + max(20, int(24 / zoom))
        tri_dist = erad - 2

        for angle_deg, label, color in [
            (0, "北", Theme.ACCENT),
            (90, "东", Theme.STAR_GOLD),
            (180, "南", Theme.WARNING),
            (270, "西", Theme.ACCENT),
        ]:
            # Circular sky projection views zenith from inside: North up, East left, West right.
            ux = -math.sin(math.radians(angle_deg))
            uy = -math.cos(math.radians(angle_deg))
            px, py = -uy, ux

            tx = ecx + tri_dist * ux
            ty = ecy + tri_dist * uy

            tri_color = _c(color, int(120 / zoom))
            painter.setBrush(QBrush(tri_color))
            painter.setPen(Qt.PenStyle.NoPen)

            pts = [
                QPointF(tx + dir_size * ux, ty + dir_size * uy),
                QPointF(tx - dir_size * ux - dir_size * 0.6 * px,
                        ty - dir_size * uy - dir_size * 0.6 * py),
                QPointF(tx - dir_size * ux + dir_size * 0.6 * px,
                        ty - dir_size * uy + dir_size * 0.6 * py),
            ]
            painter.drawPolygon(pts)

            lx = ecx + label_dist * ux
            ly = ecy + label_dist * uy
            painter.setFont(Theme.font(max(10, int(12 / zoom)), bold=True))
            painter.setPen(QPen(_c(color, int(160 / zoom))))
            fm = QFontMetrics(painter.font())
            tw = fm.horizontalAdvance(label)
            painter.drawText(int(lx - tw / 2), int(ly + 5), label)

    def _draw_dome_ground(self, painter, w, h):
        focal = self._base_radius(w, h) * self._view_scale
        horizon = h / 2 + focal * math.tan(math.radians(self._dome_alt))
        # Bound only the gradient axis; the horizon itself is the true level plane.
        end = min(3 * h, max(0., horizon))
        sky_color = QLinearGradient(0, end - 1.5 * h, 0, end)
        sky_color.setColorAt(0., QColor("#050a18"))
        sky_color.setColorAt(.72, QColor("#101e37"))
        sky_color.setColorAt(1., QColor("#273b50"))
        painter.fillRect(self.rect(), sky_color)
        if horizon < h:
            top = max(0., horizon)
            ground = QLinearGradient(0, top, 0, h)
            ground.setColorAt(0., QColor("#172c30"))
            ground.setColorAt(1., QColor("#0d191f"))
            painter.fillRect(QRectF(0, top, w, h - top), ground)
        if 0 <= horizon < h:
            painter.setPen(QPen(QColor("#729898"), 1))
            painter.drawLine(QPointF(0, horizon), QPointF(w, horizon))

    def _draw_dome_grid(self, painter, cx, cy, focal):
        mesh = sky_lines.horizon_grid(dome=True)
        camera = ("dome", cx, cy, focal, self._dome_alt, self._dome_az)
        coords = sky_lines.map_coordinates(mesh[0], *camera)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(sky_lines.sky_line_pen(QColor(132, 164, 189, 48), .8,
                                             Qt.PenStyle.DotLine, self.devicePixelRatioF()))
        grid = QPainterPath()
        for path, _, _ in sky_lines.grid_paths(mesh, coords, self.width(), self.height()):
            grid.addPath(path)
        painter.drawPath(grid)
        cardinal = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
        painter.setFont(Theme.caption())
        x, y, front = sky_lines.project_map(sky_lines.HORIZON_TICKS, *camera)
        visible = front & (x >= 0) & (x < self.width()) & (y >= 0) & (y < self.height())
        for i in visible.nonzero()[0]:
            az = int(i) * 5
            pt = QPointF(x[i], y[i])
            major = az % 45 == 0
            painter.setPen(QColor("#bfdbd5") if major else QColor("#7c9e9d"))
            painter.drawLine(pt, pt + QPointF(0, 7 if major else 3))
            if major:
                painter.drawText(QRectF(pt.x() - 35, pt.y() + 8, 70, 20),
                                 Qt.AlignmentFlag.AlignCenter, f"{cardinal[az // 45]} {az}°")

    def _draw_pano_frame(self, painter, ecx, ecy, erad, zoom, lw):
        """地平全景：直线地平线 + 等高度线 + 方位线。"""
        y_horizon = ecy + erad / 2.0
        y_zenith = ecy - erad / 2.0
        x_left, x_right = ecx - erad, ecx + erad

        painter.setPen(QPen(_c(Theme.TEXT_PRIMARY, int(50 / zoom)), lw + 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(x_left, y_horizon), QPointF(x_right, y_horizon))

        dash_pen = QPen(_c(Theme.TEXT_MUTED, int(35 / zoom)), lw, Qt.PenStyle.DashLine)
        grid_pen = QPen(_c(Theme.TEXT_MUTED, int(25 / zoom)), max(0.5, 0.5 / zoom), Qt.PenStyle.DotLine)
        label_pen = QPen(_c(Theme.TEXT_MUTED, int(120 / zoom)))

        for alt in (30, 60):
            y = project(self._projection, alt, 0, ecx, ecy, erad).y()
            painter.setPen(dash_pen)
            painter.drawLine(QPointF(x_left, y), QPointF(x_right, y))
            painter.setPen(label_pen)
            painter.setFont(Theme.caption())
            painter.drawText(int(x_left + 4), int(y - 3), f"{alt}°")

        for az in range(0, 360, 45):
            p0 = project(self._projection, 0, az, ecx, ecy, erad)
            p1 = project(self._projection, 90, az, ecx, ecy, erad)
            painter.setPen(grid_pen)
            painter.drawLine(p0, p1)

        painter.setFont(Theme.font(max(10, int(12 / zoom)), bold=True))
        fm = QFontMetrics(painter.font())
        for az, label, color in [(0, "北", Theme.ACCENT), (90, "东", Theme.STAR_GOLD),
                                 (270, "西", Theme.ACCENT)]:
            p = project(self._projection, 0, az, ecx, ecy, erad)
            painter.setPen(QPen(_c(color, int(160 / zoom))))
            tw = fm.horizontalAdvance(label)
            x = min(max(p.x(), x_left + tw / 2), x_right - tw / 2)
            painter.drawText(int(x - tw / 2), int(y_horizon + 18), label)
        # 南向在 ±180° 接缝处两侧各标一次，避免用户以为全景在右端结束
        painter.setPen(QPen(_c(Theme.WARNING, int(160 / zoom))))
        tw_south = fm.horizontalAdvance("南")
        painter.drawText(int(x_left + 4), int(y_horizon + 18), "南")
        painter.drawText(int(x_right - tw_south - 4), int(y_horizon + 18), "南")
        painter.setPen(QPen(_c(Theme.TEXT_MUTED, int(120 / zoom))))
        painter.setFont(Theme.caption())
        painter.drawText(int(ecx - 20), int(y_zenith - 8), "天顶 90°")

    def _scene_time_and_site(self):
        dt = getattr(self, "_scene_observed_at", None) or self.current_time()
        lat = getattr(self, "_scene_latitude", None)
        lon = getattr(self, "_scene_longitude", None)
        if lat is None:
            lat = config.latitude
        if lon is None:
            lon = config.longitude
        return dt, lat, lon

    def _draw_grid(self, painter, cx, cy, radius):
        if not config.is_pro:
            return
        if not config.pro_settings.get("show_ra_dec_grid", True):
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        zoom = self._view_scale
        dt, lat, lon = self._scene_time_and_site()

        try:
            lst = _approx_lst(lat, lon, dt)
        except Exception:
            return

        cache_key = (round(lst, 3), self._projection, self._dome_az, self._dome_alt,
                     round(ecx, 1), round(ecy, 1), round(erad, 1),
                     lat, lon, self.width(), self.height())
        if getattr(self, "_grid_cache_key", None) != cache_key:
            self._grid_cache = self._build_grid_paths(lst, lat, lon, ecx, ecy, erad)
            self._grid_cache_key = cache_key

        pen = sky_lines.sky_line_pen(_c(Theme.RA_DEC_LINE, int(60 / zoom)), max(.5, .5 / zoom),
                                    Qt.PenStyle.DashLine, self.devicePixelRatioF())
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        label_pen = QPen(_c(Theme.RA_DEC_LINE, int(110 / zoom)))
        painter.setFont(Theme.font(max(8, int(9 / zoom))))

        for path, label, label_pt in self._grid_cache:
            painter.setPen(pen)
            painter.drawPath(path)
            if label and label_pt:
                painter.setPen(label_pen)
                painter.drawText(int(label_pt.x()) - 9, int(label_pt.y()) - 4, label)

    def _build_grid_paths(self, lst, lat, lon, ecx, ecy, erad):
        mesh = sky_lines.equatorial_grid(round(lst, 3), lat)
        coords = sky_lines.map_coordinates(mesh[0], self._projection, ecx, ecy, erad,
                                           self._dome_alt, self._dome_az)
        seam = 1.2 * erad if self._projection == "pano" else None
        return sky_lines.grid_paths(mesh, coords, self.width(), self.height(), equatorial=True, seam=seam)

    def _draw_constellation_lines(self, painter, cx, cy, radius):
        if self._view_scale > 3.0:
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        pen = sky_lines.sky_line_pen(_c(Theme.ACCENT_DIM), max(.8, 1.2 / self._view_scale),
                                    Qt.PenStyle.DashLine, self.devicePixelRatioF())
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        dt, lat, lon = self._scene_time_and_site()
        lst = _approx_lst(lat, lon, dt)
        key = (round(lst, 3), lat, self._projection, self._dome_az, self._dome_alt,
               ecx, ecy, erad, self.width(), self.height(), id(self._const_lines))
        cached = getattr(self, "_const_path_cache", None)
        if cached is not None and cached[0] == key:
            path = cached[1]
        else:
            vectors = sky_lines.constellation_vectors(self, lst, lat)
            coords = sky_lines.map_coordinates(vectors, self._projection, ecx, ecy, erad,
                                               self._dome_alt, self._dome_az)
            seam = 1.2 * erad if self._projection == "pano" else None
            path = sky_lines.constellation_path(vectors, coords, self.width(), self.height(), seam)
            self._const_path_cache = (key, path)
        painter.drawPath(path)

    def _draw_stars(self, painter, cx, cy, radius):
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        twinkle = 1.0
        zoom = self._view_scale

        # ── LOD（细节层级）──────────────────────────────────────────────
        # HYG 星表一次最多返回 400 颗，每颗带多重径向渐变光晕时 paint 开销显著。
        # 星数多时跳过 glow 只画实心点（肉眼看不出差别），并限制带标签的星数。
        n_stars = len(self._stars)
        # glow（多重径向渐变）单颗成本远高于实心点。120 颗是实测拐点：
        # 586 颗全开 glow 时 paint 从 90ms 涨到 974ms，肉眼看不出差别。
        use_glow = n_stars <= 120
        # 标签预算随星数收缩，但**永不为 0**：亮星名称是星图可读性的核心。
        # 旧实现在 >200 颗时直接给 0，导致双筒/望远镜档完全没有恒星名。
        max_labels = 24 if n_stars <= 80 else (14 if n_stars <= 250 else 8)
        labeled = 0

        table = catalog_render.stars(self)
        for star, p in catalog_render.projected(self, table, self.width(), self.height(), frame=(ecx, ecy, erad)):
            mag = star.get("mag", 0)
            name = star.get("name", "")
            color_str = star.get("color", "#FFFFFF")
            self._hit_stars.append({**star, "sx": p.x(), "sy": p.y(), "type": "star"})

            # 暗星（mag>6）直接画小点：肉眼下不可见时 glow 纯属浪费
            is_faint = mag > 6.0
            base_size = max(1.0, 5.0 - mag * 0.8) * min(1.0, zoom)
            base_size = min(base_size, 12.0)
            alpha = int(min(255, max(45, (1.0 - max(-1.5, min(8.0, mag)) * 0.08) * twinkle * 240)))

            star_brush, center_brush = _star_brushes(color_str, alpha)

            if use_glow and not is_faint:
                glow_r = base_size * 3
                gkey = (color_str, int(glow_r))
                glow = _get_gradient(self._gradient_cache, gkey, lambda: _make_glow(color_str, glow_r))
                painter.save()
                painter.translate(p)
                painter.setBrush(QBrush(glow))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(QPointF(0, 0), glow_r, glow_r)
                painter.restore()

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(star_brush)
            painter.drawEllipse(p, base_size, base_size)

            if not is_faint and not use_glow:
                # 无 glow 时保证星点中心微亮（替代被跳过的 inner 高光）
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(center_brush)
                painter.drawEllipse(p, max(0.4, base_size * 0.35), max(0.4, base_size * 0.35))
            elif not is_faint:
                inner = QRadialGradient(QPointF(p.x() - base_size * 0.3, p.y() - base_size * 0.3), base_size)
                inner.setColorAt(0, QColor(255, 255, 255, 200))
                inner.setColorAt(1, QColor(255, 255, 255, 0))
                painter.setBrush(QBrush(inner))
                painter.drawEllipse(p, base_size * 0.6, base_size * 0.6)

            named_in_dome = self._projection == "dome" and mag <= 2.5 and not name.startswith(("HIP ", "HD "))
            if name and (named_in_dome or config.is_pro and zoom >= 1.5) and labeled < max_labels:
                labeled += 1
                if self._projection == "dome":
                    self._dome_labels.append((1, p, base_size, name, QColor("#c7d9eb")))
                    continue
                painter.setPen(QPen(_c(Theme.TEXT_SECONDARY, 180)))
                painter.setFont(Theme.caption())
                fm = QFontMetrics(painter.font())
                tw = fm.horizontalAdvance(name)
                painter.drawText(int(p.x() - tw / 2), int(p.y() + base_size + 14), name)

                # 坐标只跟随已获得标签预算的星，不再单独判断 labeled <= max_labels：
                # 旧条件在预算用尽后仍为真，放大到 2x 会给视野内每一颗星都画 RA/Dec。
                if config.is_pro and zoom >= 2.0:
                    painter.setPen(QPen(_c(Theme.TEXT_MUTED, 80)))
                    painter.setFont(Theme.caption())
                    # HYG 星表的 ra 是度；界面统一显示小时
                    info = f"{star.get('ra', 0) / 15.0:.1f}h {star.get('dec', 0):.0f}°"
                    fm = QFontMetrics(painter.font())
                    iw = fm.horizontalAdvance(info)
                    painter.drawText(int(p.x() - iw / 2), int(p.y() + base_size + 28), info)

    def _draw_sun(self, painter, cx, cy, radius):
        sun = self._sun
        if not sun:
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        alt = sun["altitude"]
        # 地平线以下的天体不属于「当前可见天区」，不能再钳到地平圈上伪装成可见。
        if alt < 0:
            return
        p = self._sky_to_screen(alt, sun["azimuth"], ecx, ecy, erad)

        if p is None or not (0 < p.x() < self.width() and 0 < p.y() < self.height()):
            return

        self._hit_suns.append({
            "name": "太阳", "type": "sun", "altitude": alt, "azimuth": sun["azimuth"],
            "sx": p.x(), "sy": p.y(), "ra": sun.get("ra", 0), "dec": sun.get("dec", 0),
        })

        above = alt > 5
        alpha_scale = 1.0 if above else max(0.2, (alt + 5) / 10)

        corona_sizes = [80, 50, 30, 15]
        for i, cs in enumerate(corona_sizes):
            a = max(3, int(30 * alpha_scale)) - i * 6
            if a <= 0:
                break
            glow = QRadialGradient(p, cs)
            glow.setColorAt(0, QColor(255, 200, 50, a))
            glow.setColorAt(0.5, QColor(255, 180, 80, a // 2))
            glow.setColorAt(1, QColor(255, 200, 50, 0))
            painter.setBrush(QBrush(glow))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(p, cs, cs)

        r = 8
        sun_bright = int(200 * alpha_scale)
        sun_alpha = int(200 * alpha_scale)
        glow = QRadialGradient(p, r * 2 * alpha_scale)
        glow.setColorAt(0, QColor(255, 255, 220, sun_alpha))
        glow.setColorAt(0.5, QColor(255, 220, 100, int(150 * alpha_scale)))
        glow.setColorAt(1, QColor(255, 200, 50, 0))
        painter.setBrush(QBrush(glow))
        painter.drawEllipse(p, r * 2 * alpha_scale, r * 2 * alpha_scale)

        painter.setBrush(QBrush(QColor(255, 220, 50, sun_bright)))
        painter.drawEllipse(p, r, r)

        painter.setBrush(QBrush(QColor(255, 255, 240, int(180 * alpha_scale))))
        painter.drawEllipse(p, r * 0.6, r * 0.6)

        if self._projection == "dome":
            self._dome_labels.append((0, p, r, "太阳", QColor("#ffd16b")))
        elif config.is_pro:
            painter.setPen(_c(Theme.TEXT_MUTED, 100))
            painter.setFont(Theme.caption())
            info = f"Alt: {alt:.1f}°  Az: {sun['azimuth']:.1f}°"
            painter.drawText(int(p.x() - 50), int(p.y() + r + 20), info)

    def _draw_moon(self, painter, cx, cy, radius):
        moon = self._moon
        if not moon:
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        alt = moon["altitude"]
        if alt < 0:
            return
        p = self._sky_to_screen(alt, moon["azimuth"], ecx, ecy, erad)

        if p is None or not (0 < p.x() < self.width() and 0 < p.y() < self.height()):
            return

        phase_data = moon.get("phase", {"phase": 0, "name": "新月", "icon": "🌑"})
        mp = phase_data.get("phase", 0)

        self._hit_moons.append({
            "name": f"月亮 ({phase_data.get('name', '')})", "type": "moon",
            "altitude": alt, "azimuth": moon["azimuth"],
            "sx": p.x(), "sy": p.y(), "ra": moon.get("ra", 0), "dec": moon.get("dec", 0),
            "phase": phase_data,
        })

        if alt < -5:
            return

        above = alt > 5
        alpha_s = 1.0 if above else max(0.25, (alt + 5) / 10)

        r = 10
        glow_a = int(40 * alpha_s)
        glow = QRadialGradient(p, r * 3)
        glow.setColorAt(0, QColor(200, 220, 255, glow_a))
        glow.setColorAt(1, QColor(200, 220, 255, 0))
        painter.setBrush(QBrush(glow))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(p, r * 3, r * 3)

        painter.setBrush(QBrush(QColor(40, 45, 65)))
        painter.drawEllipse(p, r, r)

        illumination = moon_illumination(mp)
        if illumination > 0.01:
            painter.setBrush(QBrush(QColor(
                230, 235, 245, max(80, int(220 * illumination)))))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(moon_bright_path(p, r, mp))

        painter.setPen(QPen(QColor(180, 190, 210, int(100 * alpha_s)), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(p, r, r)

        if self._projection == "dome":
            self._dome_labels.append((0, p, r, "月亮", QColor("#e1e7f0")))
        elif config.is_pro:
            painter.setPen(_c(Theme.TEXT_MUTED, 100))
            painter.setFont(Theme.caption())
            info = f"Alt: {alt:.1f}°  Az: {moon['azimuth']:.1f}°"
            info += f"  {phase_data.get('illumination', '?')}"
            painter.drawText(int(p.x() - 60), int(p.y() + r + 20), info)

    def _draw_camera_fov(self, painter, cx, cy, radius):
        from app.widgets.optical_frame import paint_frame
        if self._show_fov and self._camera_fov:
            paint_frame(painter, self._sensor_path(), self._camera_fov)

    def _draw_satellites(self, painter, cx, cy, radius):
        if not config.is_pro or not self._satellites or self.is_simulating():
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        zoom = self._view_scale

        for sat in self._satellites:
            if sat.get("synthetic"):
                continue  # TLE 缺失时的占位轨迹：不冒充真实卫星
            # 人造卫星可见性跟随当前观测设备的星等上限（与 DSO / 小行星 / 彗星一致）：
            # 仅肉眼最亮的 ISS / 天宫 / 哈勃可见，双筒可见哨兵6 / 星链等暗卫星。
            _sat_cutoff = min(self._device_config["mag_limit"], config.pro_settings.get("sat_max_mag", 99))
            if sat.get("mag", 99) > _sat_cutoff:
                continue
            traj = sat.get("trajectory", [])
            name = sat.get("name", "")
            color_str = sat.get("color", "#FFFFFF")
            alt_now = sat.get("altitude", -90)
            if alt_now <= 0:
                continue

            if traj and zoom > 1.5:
                pts = []
                for tp in traj:
                    if tp.get("alt", -90) <= 0:
                        pts.append(None)
                        continue
                    p = self._sky_to_screen(tp["alt"], tp["az"], ecx, ecy, erad)
                    pts.append(p)
                traj_len = len(pts)
                for i in range(1, traj_len):
                    if not self._segment_ok(pts[i - 1], pts[i], erad):
                        continue
                    alpha = max(20, int(180 * (1 - i / traj_len)))
                    painter.setPen(QPen(_c(color_str, alpha), max(0.5, 1 / zoom), Qt.PenStyle.DashLine))
                    painter.drawLine(pts[i - 1], pts[i])

            p = self._sky_to_screen(alt_now, sat["azimuth"], ecx, ecy, erad)
            if p is None or not (0 < p.x() < self.width() and 0 < p.y() < self.height()):
                continue

            base_color = QColor(color_str)
            r = 3 * min(1.5, zoom)
            gkey = (color_str, int(r * 3), 80)
            def _make():
                g = QRadialGradient(QPointF(0.5, 0.5), 0.5)
                g.setCoordinateMode(QRadialGradient.CoordinateMode.ObjectBoundingMode)
                g.setColorAt(0, QColor(base_color.red(), base_color.green(), base_color.blue(), 80))
                g.setColorAt(1, QColor(base_color.red(), base_color.green(), base_color.blue(), 0))
                return g
            glow = _get_gradient(self._gradient_cache, gkey, _make)
            painter.save()
            painter.translate(p)
            painter.setBrush(QBrush(glow))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(0, 0), r * 3, r * 3)
            painter.restore()

            self._hit_satellites_list.append({
                "name": name, "type": "satellite", "norad": sat.get("norad", 0),
                "altitude": alt_now, "azimuth": sat["azimuth"],
                "sx": p.x(), "sy": p.y(), "ra": sat.get("ra", 0), "dec": sat.get("dec", 0),
                "distance_km": sat.get("distance_km", 0), "color": color_str,
            })

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(base_color))
            painter.drawEllipse(p, r, r)

            is_primary = sat.get("is_primary", False)
            if is_primary or zoom > 1.5:
                painter.setPen(_c(color_str, 200))
                painter.setFont(Theme.caption())
                tw = QFontMetrics(painter.font()).horizontalAdvance(name)
                painter.drawText(int(p.x() - tw / 2), int(p.y() - r - 4), name)

                painter.setPen(_c(Theme.TEXT_MUTED, 80))
                info = f"Alt {alt_now:.0f}°  Az {sat['azimuth']:.0f}°"
                painter.drawText(int(p.x() - 40), int(p.y() + r + 12), info)

    def _draw_aircraft(self, painter, cx, cy, radius):
        if not config.is_pro or not self._aircraft or not self._show_aircraft:
            return
        if self.is_simulating():
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        zoom = self._view_scale
        label_jobs = []
        selected_name = ""
        if isinstance(self._selected_obj, dict) and self._selected_obj.get("type") == "aircraft":
            selected_name = str(self._selected_obj.get("name") or "")
        hovered_name = ""
        if isinstance(self._hovered_obj, dict) and self._hovered_obj.get("type") == "aircraft":
            hovered_name = str(self._hovered_obj.get("name") or "")

        # 整个单机绘制体都必须在 try 内：ADS-B 源常返回缺字段的脏记录
        # （callsign / altitude_ft / velocity_kmh 任一缺失），一旦 KeyError
        # 冒出 paintEvent，这一帧后续所有图元（行星、DSO、警告条）都不会画，
        # 表现为「星图偶发闪烁/半帧」。
        for ac in self._aircraft:
            if not isinstance(ac, dict):
                continue
            try:
                alt = _num(ac.get("altitude"), None)
                az = _num(ac.get("azimuth"), None)
                if alt is None or az is None:
                    continue
                p = self._sky_to_screen(max(0.0, alt), az, ecx, ecy, erad)
                if p is None or not (0 < p.x() < self.width() and 0 < p.y() < self.height()):
                    continue

                if alt < 0:
                    continue

                traj = ac.get("trajectory") or []
                if traj and zoom > 1.0:
                    pts = [p]
                    for tp in traj:
                        if not isinstance(tp, dict):
                            continue
                        t_alt = _num(tp.get("alt"), None)
                        t_az = _num(tp.get("az"), None)
                        if t_alt is None or t_az is None or t_alt < 0:
                            pts.append(None)
                            continue
                        pts.append(self._sky_to_screen(t_alt, t_az, ecx, ecy, erad))
                    traj_len = len(pts)
                    for i in range(1, traj_len):
                        if not self._segment_ok(pts[i - 1], pts[i], erad):
                            continue
                        alpha = max(30, int(200 * (1 - i / traj_len)))
                        painter.setPen(QPen(_c("#FF6633", alpha), max(0.5, 1 / zoom), Qt.PenStyle.DashLine))
                        painter.drawLine(pts[i - 1], pts[i])

                callsign = str(ac.get("callsign") or "未知")
                self._hit_aircraft.append({
                    **ac, "sx": p.x(), "sy": p.y(), "type": "aircraft", "name": callsign,
                })

                r = 3 * min(1.5, zoom)
                gkey = ("#FF6633", int(r * 3))

                def _make(_r=r):
                    g = QRadialGradient(QPointF(0.5, 0.5), 0.5)
                    g.setCoordinateMode(QRadialGradient.CoordinateMode.ObjectBoundingMode)
                    g.setColorAt(0, QColor(255, 100, 50, 80))
                    g.setColorAt(1, QColor(255, 100, 50, 0))
                    return g

                glow = _get_gradient(self._gradient_cache, gkey, _make)
                painter.save()
                try:
                    painter.translate(p)
                    painter.setBrush(QBrush(glow))
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.drawEllipse(QPointF(0, 0), r * 3, r * 3)
                finally:
                    painter.restore()

                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(255, 120, 50)))
                painter.drawEllipse(p, r, r)

                ft = _num(ac.get("altitude_ft"), None)
                kmh = _num(ac.get("velocity_kmh"), None)
                sub = []
                if ft is not None:
                    sub.append(f"{ft:.0f}ft")
                if kmh is not None:
                    sub.append(f"{kmh:.0f}km/h")
                priority = 2 if callsign in (selected_name, hovered_name) else 0
                dist = math.hypot(p.x() - self.width() / 2, p.y() - self.height() / 2)
                label_jobs.append({
                    "p": p, "r": r, "callsign": callsign,
                    "sub": "  ".join(sub), "priority": priority, "dist": dist,
                })
            except Exception:
                continue

        self._draw_aircraft_labels(painter, label_jobs)

    def _draw_aircraft_labels(self, painter, jobs):
        """贪心布局：标签不重叠才画，重叠的只保留圆点。

        ADS-B 在 4°×4° 内常同时返回几十架，原来每架都直接画两行文字，
        必然糊成一团。这里按「选中/悬停 > 靠近视野中心」排序，
        依次尝试上/下/右/左四个位置，全部冲突就放弃该标签并计数。
        """
        if not jobs:
            return
        painter.setFont(Theme.caption())
        fm = QFontMetrics(painter.font())
        line_h = fm.height()
        used = []
        suppressed = 0
        drawn = 0
        jobs.sort(key=lambda j: (-j["priority"], j["dist"]))

        for job in jobs:
            if drawn >= 20:
                suppressed += 1
                continue
            p, r = job["p"], job["r"]
            label = f"✈ {job['callsign']}"
            sub = job["sub"]
            box_w = max(fm.horizontalAdvance(label), fm.horizontalAdvance(sub) if sub else 0) + 8
            box_h = line_h * (2 if sub else 1) + 2
            candidates = [
                QRectF(p.x() - box_w / 2, p.y() - r - 4 - box_h, box_w, box_h),
                QRectF(p.x() - box_w / 2, p.y() + r + 4, box_w, box_h),
                QRectF(p.x() + r + 4, p.y() - box_h / 2, box_w, box_h),
                QRectF(p.x() - r - 4 - box_w, p.y() - box_h / 2, box_w, box_h),
            ]
            chosen = None
            for box in candidates:
                if box.left() < 2 or box.right() > self.width() - 2:
                    continue
                if box.top() < 2 or box.bottom() > self.height() - 26:
                    continue
                if any(box.intersects(u.adjusted(-2, -1, 2, 1)) for u in used):
                    continue
                chosen = box
                break
            if chosen is None:
                suppressed += 1
                continue

            used.append(chosen)
            drawn += 1
            painter.setPen(_c(Theme.WARNING, 200))
            painter.drawText(int(chosen.left() + 4), int(chosen.top() + fm.ascent()), label)
            if sub:
                painter.setPen(_c(Theme.TEXT_MUTED, 100))
                painter.drawText(int(chosen.left() + 4), int(chosen.top() + line_h + fm.ascent()), sub)

        if suppressed:
            painter.setPen(_c(Theme.TEXT_MUTED, 110))
            painter.setFont(Theme.caption())
            painter.drawText(self.width() - 130, self.height() - 28,
                             f"另有 {suppressed} 架未标注")
        return drawn, suppressed

    def _draw_aircraft_warnings(self, painter):
        if not config.is_pro or not self._aircraft_warnings or self.is_simulating():
            return
        y = 20
        painter.setFont(Theme.font(11, bold=True))
        for w in self._aircraft_warnings[:3]:
            if not isinstance(w, dict):
                continue
            try:
                sep = _num(w.get("separation"), None)
                if sep is None:
                    continue
                fm = QFontMetrics(painter.font())
                text = f"⚠️ {w.get('callsign') or '未知'} 距目标 {sep:.0f}°"
                tw = fm.horizontalAdvance(text) + 20
                painter.setBrush(QBrush(Theme.qcolor(Theme.DANGER, 200)))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(self.width() - tw - 16, y, tw, 24, 6, 6)
                painter.setPen(QPen(Qt.GlobalColor.white))
                painter.drawText(int(self.width() - tw - 8), int(y + 16), text)
                y += 30
            except Exception:
                continue

    def _draw_planets(self, painter, cx, cy, radius):
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        zoom = self._view_scale

        for planet in self._planets:
            alt = planet["altitude"]
            az = planet["azimuth"]
            if alt < 0:
                continue
            name = planet.get("name", "")
            if planet.get("synthetic"):
                name += "（模拟）"
            color_str = planet.get("color", "#6C8CFF")
            mag = planet.get("magnitude", 0)

            p = self._sky_to_screen(alt, az, ecx, ecy, erad)

            if p is None or not (0 < p.x() < self.width() and 0 < p.y() < self.height()):
                continue

            self._hit_planets.append({**planet, "name": name,
                                      "sx": p.x(), "sy": p.y(), "type": "planet"})

            size = min(8.0, max(4.0, 5.0 * zoom)) if mag < 0 else min(6.0, max(3.0, 4.0 * zoom))
            base_color = QColor(color_str)

            cs = size + 3
            # The previous object-relative gradient varied by only a few alpha
            # levels across this halo. Match its center with the same solid
            # ellipse used by the stars, avoiding a cold GL shader on entry.
            glow_r = size * 4
            glow = QColor(base_color)
            glow.setAlpha(round(60 * (1 - math.sqrt(.5) / glow_r)))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(p, glow_r, glow_r)
            painter.setBrush(base_color)
            painter.drawEllipse(p, size, size)
            painter.setPen(QPen(base_color, max(1, int(1.5 / zoom))))
            painter.drawLine(QPointF(p.x() - cs, p.y()), QPointF(p.x() + cs, p.y()))
            painter.drawLine(QPointF(p.x(), p.y() - cs), QPointF(p.x(), p.y() + cs))

            if self._projection == "dome":
                self._dome_labels.append((0, p, cs, name, base_color.lighter(125)))
                continue
            painter.setPen(QPen(base_color))
            painter.setFont(Theme.font(10, bold=True))
            fm = QFontMetrics(painter.font())
            tw = fm.horizontalAdvance(name)
            painter.drawText(int(p.x() - tw / 2), int(p.y() - size - 6), name)

            if config.is_pro:
                painter.setPen(QPen(_c(Theme.TEXT_MUTED, 100)))
                painter.setFont(Theme.caption())
                info = f"RA: {planet.get('ra', 0):.2f}h  Dec: {planet.get('dec', 0):.1f}°"
                fm = QFontMetrics(painter.font())
                iw = fm.horizontalAdvance(info)
                painter.drawText(int(p.x() - iw / 2), int(p.y() + size + 16), info)

    def _draw_minor(self, painter, cx, cy, radius):
        if not config.is_pro or not self._show_minor:
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)
        zoom = self._view_scale
        for body in self._minor:
            alt = body.get("altitude", -99)
            az = body.get("azimuth", 0)
            if alt <= 0:
                continue
            name = body.get("name", "")
            color_str = body.get("color", "#C9A66B")
            mag = body.get("mag")
            if mag is None:
                continue
            # 小行星/彗星可见性跟随当前观测设备的星等上限（与 DSO 一致）：
            # 肉眼仅能看见最亮的小行星/大彗星，双筒/望远镜可见更多。
            _minor_cutoff = min(self._device_config["mag_limit"], config.pro_settings.get("minor_max_mag", 99))
            if mag > _minor_cutoff:
                continue
            p = self._sky_to_screen(alt, az, ecx, ecy, erad)
            if p is None or not (0 < p.x() < self.width() and 0 < p.y() < self.height()):
                continue
            self._hit_minor.append({**body, "sx": p.x(), "sy": p.y(), "type": body.get("type", "asteroid")})
            # 暗弱天体用小点；星等越小点越大
            size = min(6.0, max(2.2, (11.0 - mag) * 0.5 * zoom))
            base_color = QColor(color_str)
            painter.setBrush(QBrush(base_color))
            painter.setPen(QPen(base_color.darker(120), 1))
            painter.drawEllipse(p, size, size)
            # 彗星加一个小尾巴标记
            if body.get("type") == "comet":
                painter.setPen(QPen(base_color, 1, Qt.PenStyle.DashLine))
                painter.drawLine(QPointF(p.x(), p.y()), QPointF(p.x() + size * 2.2, p.y() - size * 2.2))
            if self._projection == "dome":
                self._dome_labels.append((3, p, size, name, base_color.lighter(130)))
                continue
            painter.setPen(QPen(base_color))
            painter.setFont(Theme.font(9, bold=True))
            fm = QFontMetrics(painter.font())
            tw = fm.horizontalAdvance(name)
            painter.drawText(int(p.x() - tw / 2), int(p.y() - size - 5), name)

    def _draw_dso(self, painter, cx, cy, radius):
        if not self.dso_layer_enabled():
            return
        ecx, ecy, erad = self._apply_view(cx, cy, radius)

        w, h = self.width(), self.height()
        table = catalog_render.deep_sky(self)
        visible = catalog_render.projected(self, table, w, h, frame=(ecx, ecy, erad), limit=MAX_DSO_DRAW)
        limit = min(MAX_DSO_LABELS, max(4, w // 110)) if self._projection == "dome" else MAX_DSO_LABELS

        for (obj, category, b), p in visible.labeled(limit):
            label = _dso_label(obj)
            obj_id = obj.get("id", "")
            mag = obj["mag"]
            alt_str = obj["altitude"]
            col = _DSO_CAT_COLORS[category]
            r = 4 + round(b * 4)
            alpha = round(120 + b * 135)
            self._hit_dsos.append(dict(obj, name=label, sx=p.x(), sy=p.y()))

            painter.setPen(QPen(_c(col, alpha), 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(p, r, r)
            if b > 0.5:   # 较亮天体加一层填充光晕
                painter.setBrush(QBrush(_c(col, int(round(b * 45)))))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawEllipse(p, r, r)

            # 标签文字裁剪到控件边界内
            # 有中文名的 Messier 天体优先显示"M031 仙女座星系"，否则 M031 (NGC0224)
            label_x = int(p.x() + 8)
            label_y = int(p.y() + 4)
            painter.setPen(_c(col, 100))
            painter.setFont(Theme.caption())
            if self._projection == "dome":
                self._dome_labels.append((2, p, r, obj.get("cn") or obj_id, QColor(col).lighter(125)))
                continue
            # 只在文字不会超出右边界时才绘制
            fm = QFontMetrics(painter.font())
            if label_x + fm.horizontalAdvance(label) < w - 10:
                painter.drawText(label_x, label_y, label)
            if isinstance(alt_str, (int, float)):
                sub = f"Mag {mag}  Alt {alt_str:.1f}°"
                if label_x + fm.horizontalAdvance(sub) < w - 10:
                    painter.drawText(label_x, label_y + 16, sub)

        catalog_render.paint_dso_dots(painter, visible, limit, self._hit_dsos, _DSO_CAT_COLORS,
                                      lambda row: f"{row.get('id', '')} ({row.get('name', '')})")

    # =========================================================================
    # 交互反馈
    # =========================================================================
    def _draw_hover_highlight(self, painter):
        obj = self._hovered_obj
        if not obj or self._is_panning:
            return
        px, py = obj.get("sx", 0), obj.get("sy", 0)
        painter.setPen(QPen(_c(Theme.ACCENT, 120), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(px, py), HOVER_RADIUS, HOVER_RADIUS)

    def _draw_hover_info(self, painter):
        obj = self._hovered_obj
        if not obj or self._is_panning:
            return
        px, py = obj.get("sx", 0), obj.get("sy", 0)
        lines = [f"{obj.get('name', '?')}"]
        obj_type = obj.get("type", "")
        if obj_type == "aircraft":
            airline = obj.get("airline") or obj.get("operator") or obj.get("registered_owner")
            if airline:
                lines.append(f"航司: {airline}")
            if obj.get("aircraft_type") or obj.get("aircraft_model") or obj.get("model"):
                lines.append(f"机型: {aircraft_model_text(obj, include_code=True)}")
            parts = []
            if obj.get("altitude_ft") is not None:
                parts.append(f"{obj['altitude_ft']:.0f}ft")
            if obj.get("velocity_kmh") is not None:
                parts.append(f"{obj['velocity_kmh']:.0f}km/h")
            if parts:
                lines.append("高度/速度: " + "  ".join(parts))
        mag = obj.get("mag")
        if mag is None:
            mag = obj.get("magnitude")
        if mag is not None and mag != "":
            lines.append(f"星等: {mag}")
        lines.append(f"高度: {obj['altitude']:.1f}°  方位: {obj['azimuth']:.1f}°")

        painter.setFont(Theme.caption())
        fm = QFontMetrics(painter.font())
        line_h = fm.height() + 2
        box_w = max(fm.horizontalAdvance(l) for l in lines) + 20
        box_h = len(lines) * line_h + 12

        bx = min(px + 20, self.width() - box_w - 10)
        by = min(py - 10, self.height() - box_h - 10)

        painter.setBrush(QBrush(QColor(11, 14, 26, 220)))
        painter.setPen(QPen(_c(Theme.DIVIDER, 100), 1))
        painter.drawRoundedRect(QRectF(bx, by, box_w, box_h), 6, 6)

        painter.setPen(_c(Theme.TEXT_PRIMARY, 200))
        for i, line in enumerate(lines):
            painter.drawText(int(bx + 10), int(by + 12 + i * line_h), line)

    def _draw_info_panel(self, painter, cx, cy, radius):
        obj = self._selected_obj
        if not obj:
            return

        obj_type = obj.get("type", "")
        is_dso = obj_type == "dso"
        is_sun = obj_type == "sun"
        is_moon = obj_type == "moon"
        is_sat = obj_type == "satellite"
        is_ac = obj_type == "aircraft"

        lines = [f"✦ {obj.get('name', '?')}"]
        lines.append("─" * 20)

        if is_sun:
            lines.append("类型: 太阳 (G2V)")
            lines.append("直径: 1,392,700 km")
            lines.append("表面温度: 5,778 K")
        elif is_moon:
            ph = obj.get("phase", {})
            if ph:
                lines.append(f"月相: {ph.get('icon', '')} {ph.get('name', '')}")
                lines.append(f"照明度: {ph.get('illumination', '')}")
        elif is_sat:
            lines.append("类型: 人造卫星")
            dist = obj.get("distance_km", 0)
            if dist:
                lines.append(f"距离: {dist:.0f} km")
                lines.append(f"轨道: 近地轨道 (LEO)")
        elif is_ac:
            lines.append(f"机型: {aircraft_model_text(obj, include_code=True)}")
            if obj.get("registration"):
                lines.append(f"注册号: {obj['registration']}")
            airline = obj.get("airline") or obj.get("operator") or obj.get("registered_owner")
            if airline:
                lines.append(f"航司: {airline}")
            if obj.get("year"):
                lines.append(f"出厂年份: {obj['year']}")
            if obj.get("serial"):
                lines.append(f"序列号: {obj['serial']}")
            ft = f"{obj['altitude_ft']:.0f} ft" if obj.get("altitude_ft") is not None else "--"
            kmh = f"{obj['velocity_kmh']:.0f} km/h" if obj.get("velocity_kmh") is not None else "--"
            lines.append(f"飞行高度 {ft}   速度 {kmh}")
            dkm = f"{obj['distance_km']:.1f} km" if obj.get("distance_km") is not None else "--"
            hdg = f"{obj['heading']:.0f}°" if obj.get("heading") is not None else "--"
            lines.append(f"距离 {dkm}   航向 {hdg}")
            if obj.get("country"):
                lines.append(f"注册地: {obj['country']}")

        mag = obj.get("mag")
        if mag is None:
            mag = obj.get("magnitude", None)
        if mag is not None:
            lines.append(f"星等:  {mag}")

        if is_dso:
            ot = obj.get("obj_type", "")
            if ot:
                lines.append(f"类型:  {ot}")
            sz = obj.get("size", 0)
            if sz:
                lines.append(f"角直径: {sz}′")
            dist = obj.get("dist_ly", 0)
            if dist:
                d_str = f"{dist/1000:.1f} kly" if dist > 10000 else f"{dist:.0f} ly"
                lines.append(f"距离:  {d_str}")
            bortle = obj.get("bortle", 9)
            from app.config import config
            user_b = {"暗空区": 2, "乡村": 4, "郊区": 6, "城市": 8}.get(config.light_pollution, 8)
            if user_b <= bortle:
                bv = "✅ 可见"
            elif user_b <= bortle + 2:
                bv = "⚠️ 勉强"
            else:
                bv = "❌ 不可见"
            lines.append(f"可见性: {bv} (Bortle≤{bortle})")
        elif obj_type == "star":
            name = obj.get("name", "")
            sd = STAR_DATA.get(name)
            spec = dist_ly = None
            if sd:
                spec, dist_ly = sd[0], sd[1]
            # HYG 表附加字段兜底：STAR_DATA 只覆盖 24 颗最亮星，其余 10 万颗
            # 的光谱/距离来自 astronomy_api.get_bright_stars_altaz 的透传字段。
            if not spec:
                spec = obj.get("spect") or ""
            if not dist_ly:
                dist_ly = obj.get("dist_ly") or None
            con = obj.get("constellation") or ""
            if spec:
                lines.append(f"光谱:  {spec}")
            if dist_ly:
                lines.append(f"距离:  {dist_ly:.1f} ly" if dist_ly < 1000
                             else f"距离:  {dist_ly/1000:.1f} kly")
            if con:
                lines.append(f"星座:  {con}")
            lines.append("类型:  恒星")
        elif obj_type == "planet":
            name = obj.get("name", "")
            pd = PLANET_DATA_INFO.get(name)
            if pd:
                ptype, diameter, note = pd
                lines.append(f"类型:  {ptype}")
                lines.append(f"直径:  {diameter:,} km")
                lines.append(f"特点:  {note}")
            dist_au = obj.get("distance_au")
            if dist_au:
                lines.append(f"距地:  {dist_au:.2f} AU ({dist_au*1.496e8:.0f} km)")

        lines.append(f"高度 (Alt):   {obj['altitude']:.1f}°")
        lines.append(f"方位 (Az):    {obj['azimuth']:.1f}°")
        if obj.get("ra") is not None:
            ra_h = obj["ra"] / 15.0 if obj_type in ("star", "dso") else obj["ra"]
            lines.append(f"赤经 (RA):   {ra_h:.2f}h")
        if obj.get("dec") is not None:
            lines.append(f"赤纬 (Dec):  {obj['dec']:.1f}°")
        if obj.get("distance_au"):
            lines.append(f"距离:        {obj['distance_au']:.2f} AU")
        if obj.get("desc"):
            lines.append(f"描述: {obj['desc']}")
        # 所有天体统一提示：双击一律打开内置详情面板（不再跳转外部站点），
        # 因此不按类型区分站点名，避免出现「在 N2YO.com 打开」等与实际行为不符的文案，
        # 也避免小行星/彗星等类型完全没有提示行。
        lines.append("📖 详细知识: 双击了解详情")
        lines.append("")
        lines.append("[点击空白处关闭]")

        painter.setFont(Theme.body())
        fm = QFontMetrics(painter.font())
        line_h = fm.height() + 4
        if is_ac:
            # Keep the identification and detail action on screen in short windows.
            max_rows = max(6, (self.height() - 60) // line_h)
            if len(lines) > max_rows:
                lines = lines[:max_rows - 3] + lines[-3:]
        box_w = max(fm.horizontalAdvance(l) for l in lines) + 28
        box_w = min(box_w, self.width() - 40 if is_ac else 280)
        box_h = len(lines) * line_h + 20

        bx, by = 20, 20
        self._info_panel_rect = QRectF(bx, by, box_w, box_h)

        painter.setBrush(QBrush(QColor(11, 14, 26, 230)))
        painter.setPen(QPen(_c(Theme.ACCENT, 60), 1))
        painter.drawRoundedRect(self._info_panel_rect, 10, 10)

        accent_line = QRectF(bx, by, box_w, 3)
        painter.setBrush(QBrush(_c(Theme.ACCENT, 120)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(accent_line, 2, 2)

        painter.setPen(_c(Theme.TEXT_PRIMARY, 220))
        for i, line in enumerate(lines):
            is_title = i == 0
            painter.setFont(Theme.font(12, bold=is_title))
            if is_ac:
                line = painter.fontMetrics().elidedText(line, Qt.TextElideMode.ElideMiddle, box_w - 28)
            painter.drawText(int(bx + 14), int(by + 18 + i * line_h), line)

        close_btn = QRectF(bx + box_w - 28, by + 4, 24, 24)
        self._info_close_rect = close_btn
        painter.setPen(_c(Theme.TEXT_MUTED, 100))
        painter.setFont(Theme.caption())
        painter.drawText(close_btn, Qt.AlignmentFlag.AlignCenter, "✕")

    def _draw_zoom_indicator(self, painter, cx):
        text = f"{self._view_scale:.1f}x"
        painter.setFont(Theme.font(14, bold=True))
        fm = QFontMetrics(painter.font())
        tw = fm.horizontalAdvance(text)
        x, y = int(cx - tw / 2), 60

        painter.setBrush(QBrush(QColor(11, 14, 26, 200)))
        painter.setPen(QPen(_c(Theme.ACCENT, 60), 1))
        painter.drawRoundedRect(QRectF(x - 12, y - 22, tw + 24, 34), 8, 8)

        painter.setPen(_c(Theme.ACCENT, 220))
        painter.drawText(int(cx - tw / 2), y + 4, text)

    def _draw_cursor_cross(self, painter, cx, cy, radius):
        if not self._mouse_pos:
            return
        mx, my = self._mouse_pos.x(), self._mouse_pos.y()

        painter.setPen(QPen(_c(Theme.ACCENT, 80), 1, Qt.PenStyle.DashLine))
        painter.drawLine(int(mx), 0, int(mx), self.height())
        painter.drawLine(0, int(my), self.width(), int(my))

        sky_pos = self._screen_to_sky(mx, my, cx, cy, radius)
        if sky_pos:
            alt_deg = sky_pos["altitude"]
            az_deg = sky_pos["azimuth"]
            lat_r = math.radians(config.latitude)
            alt_r = math.radians(alt_deg)
            az_r = math.radians(az_deg)
            sin_dec = (math.sin(alt_r) * math.sin(lat_r)
                       + math.cos(alt_r) * math.cos(lat_r) * math.cos(az_r))
            dec = math.degrees(math.asin(max(-1.0, min(1.0, sin_dec))))
            ha = math.degrees(math.atan2(
                -math.sin(az_r) * math.cos(alt_r),
                math.sin(alt_r) * math.cos(lat_r)
                - math.cos(alt_r) * math.sin(lat_r) * math.cos(az_r)))
            lst = sky._approx_lst(self.current_time())
            ra = (lst - ha / 15.0) % 24.0
            am = sky.airmass(alt_deg) if alt_deg > 0 else None
            info = f"Alt {alt_deg:.0f}°  Az {az_deg:.0f}°  RA {ra:.2f}h  Dec {dec:.0f}°"
            if am:
                info += f"  Airmass {am}"

            painter.setPen(_c(Theme.ACCENT, 180))
            painter.setFont(Theme.font(10, bold=True))
            painter.drawText(int(mx - 80), int(my - 16), info)


class StarChart(ProjectedSkyChart, QWidget):
    def __init__(self, parent=None, scene=None):
        super().__init__(parent, scene)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    def paintEvent(self, event):
        # A moving camera will invalidate this frame before the cache can be reused.
        self._paint_chart(use_cache=not self._is_panning)
        self.record_frame()
