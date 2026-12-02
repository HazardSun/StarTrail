"""Hybrid GL + QPainter star chart renderer.

GL: skybox, star Gaussian sprites, scintillation.
QPainter overlay: planets, sun, moon, satellites, aircraft, DSO,
                  grids, labels, info panels, hover, click.
"""
import math
import time
import zlib, ctypes, traceback
from datetime import datetime
import numpy as np

from PySide6.QtWidgets import QSizePolicy
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, Signal
from app.core.shutdown import safe_single_shot
from PySide6.QtGui import (QMatrix4x4, QVector3D, QColor, QPainter,
                           QPen, QBrush, QFontMetrics, QSurfaceFormat)
from PySide6.QtOpenGL import (QOpenGLShader, QOpenGLShaderProgram,
                              QOpenGLBuffer, QOpenGLVertexArrayObject)
from OpenGL import GL

from app.theme import Theme
from app.config import config
from app.core.time_utils import site_now
from app.api.astronomy_api import DEVICE_CONFIGS
from app.widgets import sky_lines
from app.widgets.sky_scene import SkyScene
from app.widgets.moon_phase import moon_bright_path, moon_illumination
from app.widgets.sky_chart_mixin import SkyChartMixin
from app.widgets import sky_catalog_render as catalog_render
from app.widgets.aircraft_identity import aircraft_model_text
from app.widgets.gl_shaders import (STAR_VERTEX_SHADER, STAR_FRAGMENT_SHADER,
                                    SKYBOX_VERTEX_SHADER, SKYBOX_FRAGMENT_SHADER)

_RAD = math.pi / 180.0
# 视图矩阵另加 30° 的默认仰角，内部旋转范围对应真实的 -90° 到 +90°。
_MIN_PITCH = -120.0
_MAX_PITCH = 60.0
HOVER_R = 12
MAX_DSO_DRAW = 600           # 每帧最多绘制的 DSO 数量（增强目录下避免卡顿）
MAX_DSO_LABELS = 18          # 仅最亮的若干 DSO 带文字标签，避免标签泛滥遮盖星图


def _set_float_uniform(prog, name: bytes, value: float) -> None:
    """按 uniform location 设置 float。

    两条坑都必须绕开：
    1. PySide6 没有 ``bytes 名称 + float`` 的重载，直接传名称会逐条
       尝试失败（stderr 刷 FIXME）。
    2. ``setUniformValue(loc, -90.0)`` 在整数取值的 float 上会选中
       ``unsigned int`` 重载，对 float uniform 调 glUniform1i，留下
       GL_INVALID_OPERATION，最终在下一帧 glDrawArrays 抛 1282 并
       触发 GL→2D 回退。
    因此统一走 PyOpenGL 的 glUniform1f（调用方已 bind 程序）。
    """
    loc = prog.uniformLocation(name)
    if loc >= 0:
        GL.glUniform1f(loc, float(value))


def _set_vec3_uniform(prog, name: bytes, x: float, y: float, z: float) -> None:
    """按 uniform location 设置 vec3。"""
    loc = prog.uniformLocation(name)
    if loc >= 0:
        GL.glUniform3f(loc, float(x), float(y), float(z))


def _set_mat4_uniform(prog, name: bytes, mat) -> None:
    """绕过 PySide6 的 setUniformValue(name, QMatrix4x4) 重载上传矩阵。

    该重载在部分 PySide6 版本（实测 6.5+）会抛
    `ValueError: called with wrong argument values: (bytes, QMatrix4x4)`。

    注意 ``QMatrix4x4.data()`` 在 PySide6 6.9 返回的是 **tuple** 而不是
    buffer；此前用 ``np.frombuffer`` 会抛 TypeError 并被静默吞掉，
    导致 uProjection/uView 保持单位矩阵、GL 星星全部落到裁剪空间外
    （表现为「GL 模式下只有叠加层、没有星星」）。这里用 np.asarray 兼容
    tuple / list / memoryview 三种返回。
    """
    loc = prog.uniformLocation(name)
    if loc < 0:
        return
    try:
        arr = np.asarray(mat.data(), dtype=np.float32)
        if arr.size != 16:
            return
        GL.glUniformMatrix4fv(loc, 1, GL.GL_FALSE, arr)
    except Exception:
        # 静默失败：上层已有 GL→2D 回退；矩阵设置失败不应让 GL 线程崩。
        pass


# 深空天体按类型着色，便于在星图中区分星云/星团/星系
_DSO_CAT_COLORS = {
    "nebula": "#E9915D",    # 星云：橙
    "cluster": "#7EC8E3",   # 星团：青
    "galaxy": "#B284E0",    # 星系：紫
    "other": "#F87171",     # 其他：红
}

def _c(hex_color, a=255):
    return Theme.qcolor(hex_color, a if a < 255 else None)

def _num(value, default=0.0):
    """把外部数据里的字段安全转成 float，非法值返回 ``default``。

    上游 TLE / ADS-B / 天气接口经常给出 ``None``、空串或字符串数字；
    直接参与算术会让整个叠加层这一帧绘制中断。
    """
    if value is None or isinstance(value, bool):
        return default
    try:
        f = float(value)
    except (TypeError, ValueError):
        return default
    return f if math.isfinite(f) else default

def _srgb(hex_color):
    c = QColor(hex_color)
    return (c.redF(), c.greenF(), c.blueF())

def _altaz_to_xyz(alt, az):
    ar, azr = alt*_RAD, az*_RAD
    r = math.cos(ar)
    return (r*math.sin(azr), math.sin(ar), r*math.cos(azr))

# float32 可表示的安全上限，用于把所有写入 GL 缓冲的数值裁剪到有限范围，
# 从根本上杜绝 numpy / GL 调用中因 int/float 超出表示范围而抛出的 OverflowError。
_F32_MAX = float(np.finfo(np.float32).max)

def _to_f32(value):
    """把任意数值安全地转换为 float32 可表示的有限值（非有限值归零）。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(v):
        return 0.0
    if v > _F32_MAX:
        return _F32_MAX
    if v < -_F32_MAX:
        return -_F32_MAX
    return v

class GLHybridChart(SkyChartMixin, QOpenGLWidget):
    # GL 初始化失败时发出的信号，供 sky_view 在运行时无缝回退到 2D 渲染器 StarChart
    gl_init_failed = Signal()

    def __init__(self, parent=None, scene=None):
        fmt = QSurfaceFormat(); fmt.setSamples(4); fmt.setSwapInterval(1)
        super().__init__(parent)
        self._scene = scene or SkyScene()
        self._retired = False
        self._refresh_generation = 0
        self.setFormat(fmt)
        self.setMinimumSize(500, 400)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._show_stars = self._show_planets = self._show_sun_moon = True
        self._st_cnt = 0
        self._show_satellites = self._show_aircraft = True
        self._show_dso = self._show_dso_nebula = self._show_dso_cluster = self._show_dso_galaxy = True
        self._show_minor = True
        self._show_constellations = True
        self._stars = []; self._planets = []; self._sun = None; self._moon = None
        self._satellites = []; self._aircraft = []; self._aircraft_warnings = []; self._dsos = []
        self._minor = []
        self._const_lines = {}; self._dso_visibility = []
        self._device_index = 0; self._device_config = DEVICE_CONFIGS[0]
        self._view_scale = 1.0; self._rot_x = 0.0; self._rot_z = 0.0
        self._proj = QMatrix4x4(); self._view = QMatrix4x4()
        self._hovered = None; self._selected_obj = None
        self._mouse_pos = None; self._panning = False
        self._press = None; self._pan_sx = 0.0; self._pan_sy = 0.0
        self._hit_stars = []; self._hit_planets = []; self._hit_suns = []
        self._hit_moons = []; self._hit_sats = []; self._hit_ac = []; self._hit_dsos_list = []
        self._hit_minor_list = []
        self._time = 0.0
        self._show_fov = True
        self._camera_fov = None
        self._fov_center = QPointF(0, 0)
        self._fov_dragging = False
        self._fov_drag_start = QPointF(0, 0)
        self._fov_center_start = QPointF(0, 0)
        self.frameSwapped.connect(self.record_swap)
        self._tick = QTimer(self); self._tick.timeout.connect(self._on_tick)
        self._idle = True
        self._refresh_timer = QTimer(self); self._refresh_timer.timeout.connect(self.refresh); self._refresh_timer.start(self._refresh_interval_ms())
        self._net_timer = QTimer(self); self._net_timer.timeout.connect(self._refresh_network); self._net_timer.start(600000)
        safe_single_shot(3000, self._refresh_network)
        self._gl_ok = False
        self._gl_releasing = False
        self._gl_ctx_ref = None
        self._scene_observed_at = None
        self._scene_latitude = None
        self._scene_longitude = None
        self._fallback_emitted = False  # 保证 gl_init_failed 信号仅发射一次
        self._st_upload_ok = True       # 星星上传是否成功（失败仅跳过 GL 星星绘制）
        self._overlay_failed = False    # 叠加层是否曾失败（避免反复尝试）
        self._refresh_inflight = False
        self._refresh_pending = False
        self._last_paint_ms = 0

    def _emit_fallback(self):
        """线程 / GL 上下文安全地、且仅一次地通知上层回退到 2D 渲染器。

        在 GL 调用栈内直接 emit 信号在某些驱动/平台上可能引发二次异常，
        因此用 safe_single_shot(0, ...) 把 emit 延迟到 GL 上下文之外执行。
        """
        if not self.accepts_updates() or self._fallback_emitted:
            return
        self._fallback_emitted = True
        self._gl_ok = False
        safe_single_shot(0, lambda: self.gl_init_failed.emit() if self.accepts_updates() else None)

    def refresh(self):
        if not self.accepts_updates():
            return
        self._sync_live_context()
        dt = site_now()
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

        def _compute():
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
                self._upload_pending = True
                self.update()
                self.scene_ready.emit()
            finally:
                _finish()

        def _on_error(err):
            _finish()

        run_scene_background(_compute, on_finished=_on_done, on_error=_on_error)

    def _on_tick(self):
        if not self._idle:
            self._time += 0.033
            self.update()

    def _on_network_done(self, result):
        if not self.accepts_updates():
            return
        try:
            sats, acs = result
        except (TypeError, ValueError):
            sats, acs = [], []
        try:
            self._scene.apply_network(sats, acs)
            self._scene.apply_network_to(self)
            self._compute_aircraft_warnings()
            self.update()
        except RuntimeError:
            # 后台计算期间控件可能已被销毁
            pass

    def _compute_aircraft_warnings(self):
        if (not config.is_pro or not self._selected_obj or not self._aircraft
                or self._selected_obj.get("type") == "aircraft"):
            self._aircraft_warnings = []
            return
        from app.api.adsb_api import check_aircraft_proximity
        target_alt = self._selected_obj.get("altitude", 0)
        target_az = self._selected_obj.get("azimuth", 0)
        self._aircraft_warnings = check_aircraft_proximity(self._aircraft, target_alt, target_az)

    def _start_animation(self):
        self._idle = False
        if not self._tick.isActive():
            self._tick.start(33)

    def _stop_animation(self):
        self._idle = True
        self._tick.stop()

    def view_center(self):
        return {"altitude": max(-90.0, min(90.0, self._rot_x + 30.0)),
                "azimuth": (180.0 - self._rot_z) % 360.0}

    def set_look_direction(self, alt, az):
        """设备指向：保持缩放，只旋转视野中心到给定 Alt/Az。"""
        try:
            alt = max(-90.0, min(90.0, float(alt)))
            az = float(az) % 360.0
        except (TypeError, ValueError):
            return
        self._rot_x = max(_MIN_PITCH, min(_MAX_PITCH, alt - 30.0))
        self._rot_z = 180.0 - az
        self._hovered = None
        self.update()

    def guide_goto(self, alt, az):
        """Rotate view to center on given altitude/azimuth.

        由相机矩阵数值反解：``_rot_x = alt - 30``、``_rot_z = 180 - az``
        时目标正好落在屏幕中心（相机基准俯仰为 -30°，默认中心 Alt≈30°）。
        旧公式 90-alt / az-180 会把目标送到屏幕外。
        """
        self._rot_x = max(_MIN_PITCH, min(_MAX_PITCH, alt - 30.0))
        self._rot_z = 180.0 - az
        self._view_scale = 2.0
        self._hovered = None
        self.update()

    # ═══ OpenGL ═══
    def _release_gl(self, *, manage_context: bool = True):
        if getattr(self, "_gl_releasing", False):
            return
        gl_attrs = ("_sp", "_skp", "_skvao", "_skvbo", "_stvao", "_stvbo")
        if not any(hasattr(self, attr) for attr in gl_attrs):
            self._gl_ok = False
            self._st_cnt = 0
            return
        self._gl_releasing = True
        made_current = False
        try:
            if manage_context:
                try:
                    ctx = self.context() if hasattr(self, "context") else None
                    if ctx is not None and ctx.isValid():
                        self.makeCurrent()
                        made_current = True
                except Exception:
                    made_current = False
            for attr in gl_attrs:
                obj = getattr(self, attr, None)
                if obj is None:
                    continue
                try:
                    if hasattr(obj, "isCreated") and obj.isCreated():
                        obj.destroy()
                except Exception:
                    pass
                try:
                    delattr(self, attr)
                except Exception:
                    pass
            self._gl_ok = False
            self._st_cnt = 0
        finally:
            if made_current:
                try:
                    self.doneCurrent()
                except Exception:
                    pass
            self._gl_releasing = False

    def retire(self):
        self._release_gl(manage_context=True)
        super().retire()

    def initializeGL(self):
        # 整体包 try/except：任何 GL 上下文/着色器异常都不让其冒泡，
        # 而是置 _gl_ok=False、打印诊断并通知上层回退到 2D 渲染器。
        self._release_gl(manage_context=False)
        try:
            ctx = self.context() if hasattr(self, "context") else None
            if ctx is not None and ctx is not getattr(self, "_gl_ctx_ref", None):
                try:
                    ctx.aboutToBeDestroyed.connect(self._release_gl)
                    self._gl_ctx_ref = ctx
                except Exception:
                    pass
            GL.glClearColor(0,0,0.02,1); GL.glEnable(GL.GL_DEPTH_TEST)
            GL.glEnable(GL.GL_PROGRAM_POINT_SIZE); GL.glEnable(GL.GL_BLEND)
            GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
            self._sp = QOpenGLShaderProgram()
            self._sp.addShaderFromSourceCode(QOpenGLShader.Vertex, STAR_VERTEX_SHADER)
            self._sp.addShaderFromSourceCode(QOpenGLShader.Fragment, STAR_FRAGMENT_SHADER)
            if not self._sp.link():
                raise RuntimeError(f"star shader link failed: {self._sp.log()}")
            self._skp = QOpenGLShaderProgram()
            self._skp.addShaderFromSourceCode(QOpenGLShader.Vertex, SKYBOX_VERTEX_SHADER)
            self._skp.addShaderFromSourceCode(QOpenGLShader.Fragment, SKYBOX_FRAGMENT_SHADER)
            if not self._skp.link():
                raise RuntimeError(f"skybox shader link failed: {self._skp.log()}")
            # 全屏三角形（2D 裁剪空间坐标），覆盖任意 FOV/宽高比/视角。
            sb = np.array([-1,-1, 3,-1, -1,3], dtype=np.float32)
            self._skvao = QOpenGLVertexArrayObject(); self._skvao.create(); self._skvao.bind()
            self._skvbo = QOpenGLBuffer(); self._skvbo.create(); self._skvbo.bind()
            self._skvbo.allocate(sb.tobytes(), sb.nbytes)
            GL.glVertexAttribPointer(0,2,GL.GL_FLOAT,GL.GL_FALSE,0,None); GL.glEnableVertexAttribArray(0)
            self._skvao.release()
            self._skvbo.release()
            self._stvao = QOpenGLVertexArrayObject(); self._stvao.create()
            self._stvbo = QOpenGLBuffer(); self._stvbo.create()
            self._st_cnt = 0
            self._upload_pending = bool(self._stars)
            self._gl_ok = True
        except (Exception, OverflowError) as _err:
            self._gl_ok = False
            traceback.print_exc()
            # 延迟、且仅一次地通知上层回退（避免 GL 上下文内直接 emit 引发的二次异常）
            self._emit_fallback()

    def resizeGL(self,w,h):
        # GL 上下文可能已丢失（切换显卡 / 驱动重置 / 远程桌面），
        # glViewport 抛异常会穿透 Qt 的 resize 事件直接崩溃。
        try:
            GL.glViewport(0,0,max(1,int(w)),max(1,int(h)))
        except Exception:
            traceback.print_exc()

    def _upload_stars(self):
        if not self._gl_ok: return
        try:
            vis = [s for s in self._stars if s.get("altitude", -90) > -5]
            # 防御：限制上传星星数量，避免 buffer allocate 的 count 超过 C int 上限
            MAX_STARS = 50000
            if len(vis) > MAX_STARS:
                vis = vis[:MAX_STARS]
            n = len(vis)
            if n == 0:
                self._st_cnt = 0
                return
            d = np.zeros(n * 8, np.float32)
            for i, s in enumerate(vis):
                # 数值裁剪：把 alt/az 限制到有效区间，再写入 float32 安全范围，
                # 防止 cos/sin 输入异常或 hash 结果过大导致溢出。
                alt = float(min(90.0, max(-90.0, s.get("altitude", 0.0) or 0.0)))
                az = float(s.get("azimuth", 0.0) or 0.0) % 360.0
                x, y, z = _altaz_to_xyz(alt, az)
                d[i*8]   = _to_f32(x * 5.0)
                d[i*8+1] = _to_f32(y * 5.0)
                d[i*8+2] = _to_f32(z * 5.0)
                d[i*8+3] = _to_f32(s.get("mag", 5.0))
                r, g, b = _srgb(s.get("color", "#FFFFFF"))
                d[i*8+4] = _to_f32(r)
                d[i*8+5] = _to_f32(g)
                d[i*8+6] = _to_f32(b)
                # 闪烁相位用 CRC32（确定性），不用内置 hash()——
                # 后者受 PYTHONHASHSEED 随机化，同一颗星每次启动闪烁节奏不同。
                # 取模后确保落入 float32 安全区间。
                phase = (zlib.crc32(str(s.get("name", "")).encode("utf-8")) % 1000) * 0.00628
                d[i*8+7] = _to_f32(phase)
            self._st_cnt = n
            self._stvao.bind(); self._stvbo.bind()
            # 防御：clamp count 到 int 安全范围，杜绝 allocate(int) 的 OverflowError
            count = int(min(int(d.nbytes), 0x7FFFFFFF))
            self._stvbo.allocate(d.tobytes(), count)
            stride = 32
            GL.glVertexAttribPointer(0,3,GL.GL_FLOAT,GL.GL_FALSE,stride,None); GL.glEnableVertexAttribArray(0)
            GL.glVertexAttribPointer(1,1,GL.GL_FLOAT,GL.GL_FALSE,stride,ctypes.c_void_p(12)); GL.glEnableVertexAttribArray(1)
            GL.glVertexAttribPointer(2,3,GL.GL_FLOAT,GL.GL_FALSE,stride,ctypes.c_void_p(16)); GL.glEnableVertexAttribArray(2)
            GL.glVertexAttribPointer(3,1,GL.GL_FLOAT,GL.GL_FALSE,stride,ctypes.c_void_p(28)); GL.glEnableVertexAttribArray(3)
            self._stvao.release()
            self._stvbo.release()
            self._st_upload_ok = True
        except (Exception, OverflowError):
            # 仅跳过 GL 星星绘制，不影响后续 skybox / overlay
            self._st_upload_ok = False
            self._st_cnt = 0
            traceback.print_exc()

    # ═══ Paint ═══
    def _prepare_gl_state(self):
        """每帧重设 GL 状态。

        QPainter 叠加层在每帧末尾会改写 GL 状态（实测关闭 BLEND/DEPTH_TEST/
        PROGRAM_POINT_SIZE）。这些状态若只在 initializeGL 里设置一次，
        从第二帧起恒星点大小退回 1px、混合/深度也失效，表现为「GL 模式
        几乎看不到星星」。QPainter 结束后必须重新启用。
        """
        GL.glEnable(GL.GL_DEPTH_TEST)
        GL.glEnable(GL.GL_PROGRAM_POINT_SIZE)
        GL.glEnable(GL.GL_BLEND)
        GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
        GL.glDisable(GL.GL_CULL_FACE)
        # Compatibility / Legacy Profile（Windows AMD/NVIDIA 默认常见）下，
        # gl_PointCoord 只有开启 GL_POINT_SPRITE 才有定义；否则恒星片元的
        # gaussian 恒为 0，星星全部被 discard。不能只靠版本字符串判断
        # （NVIDIA 兼容上下文的版本串通常不含 "Compatibility"），改查
        # GL_CONTEXT_PROFILE_MASK：core 下跳过，compat/legacy 下开启。
        try:
            mask = int(GL.glGetIntegerv(GL.GL_CONTEXT_PROFILE_MASK))
        except Exception:
            mask = 0
        is_core = bool(mask & getattr(GL, "GL_CONTEXT_CORE_PROFILE_BIT", 1))
        if not is_core and hasattr(GL, "GL_POINT_SPRITE"):
            try:
                GL.glEnable(GL.GL_POINT_SPRITE)
            except Exception:
                pass
            try:
                GL.glGetError()
            except Exception:
                pass

    def showEvent(self, event):
        super().showEvent(event)
        for name, interval in (("_refresh_timer", self._refresh_interval_ms()),
                               ("_net_timer", 600000)):
            timer = getattr(self, name, None)
            if timer is not None and not timer.isActive():
                timer.start(interval)
        self.update()

    def hideEvent(self, event):
        self._idle = True
        for name in ("_tick", "_refresh_timer", "_net_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        # Qt 创建上下文失败时会跳过 initializeGL 和 paintGL。首次实际绘制之后
        # 再检查，避免把尚未显示或刚插入布局的控件当作初始化失败。
        if not self.isValid() and self.isVisible() and not self.size().isEmpty():
            window = self.window().windowHandle()
            if window is not None and window.isExposed():
                self._emit_fallback()

    def paintGL(self):
        t0 = time.perf_counter()
        w, h = self.width(), self.height()
        if w < 4 or h < 4:
            return
        # 注：不再因 _gl_ok=False 直接 return —— overlay 是 QPainter，不依赖 GL，
        # 应始终绘制，保证即使 GL 初始化失败未及回退也有天体叠加层可见（绝不黑屏）。
        try:
            if self._gl_ok and getattr(self, '_upload_pending', False):
                self._upload_pending = False
                self._upload_stars()
            self._setup_view(w, h)
            if self._gl_ok:
                self._prepare_gl_state()
                # 不要在此重设 viewport：Qt 已按 devicePixelRatio 设置好物理像素
                # 尺寸，用逻辑宽高会把画面缩到左下角一个 900x700 的矩形。
                GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
                self._draw_skybox()
                self._draw_stars_gl()
        except (Exception, OverflowError):
            # GL 绘制阶段任何未预期异常（含 OverflowError）：
            # 关闭 GL 渲染并触发上层无缝回退到 2D 渲染器，避免未处理异常导致启动崩溃。
            traceback.print_exc()
            self._emit_fallback()
        finally:
            # 无论 GL 是否成功，都只画一次叠加层（不依赖 GL），避免黑屏与重复构造 QPainter。
            # 这里用「连续失败计数」而不是一次性闩锁：偶发的一帧异常（例如刚好
            # 撞上后台线程替换数据）不应让叠加层**永久**消失——那会表现为
            # 「所有天体突然不见了，只能重启」。连续多帧都失败才判定为真故障。
            if not self._overlay_failed:
                try:
                    self._draw_overlay()
                    self._overlay_fail_streak = 0
                except Exception:
                    traceback.print_exc()
                    self._overlay_fail_streak = getattr(self, "_overlay_fail_streak", 0) + 1
                    if self._overlay_fail_streak >= 5:
                        self._overlay_failed = True
            # GL 命令是异步的，这里测到的是提交 + 叠加层绘制的墙钟时间；
            # 不再用固定 16ms，否则 HUD 永远显示 62.5 FPS，无法反映真实负载。
            self._last_paint_ms = (time.perf_counter() - t0) * 1000
            self._frame_drawn = True

    def _setup_view(self,w,h):
        try:
            aspect = (w / h) if (h and h > 0) else 1.0
            # 防御：clamp 宽高比到合理范围，避免极端值
            aspect = float(min(64.0, max(1.0 / 64.0, aspect)))
            # 防御：view_scale 已在交互处 clamp，这里再 clamp 一次确保 perspective 安全
            scale = float(min(8.0, max(0.3, self._view_scale)))
            fov = float(min(160.0, max(1.0, 90.0 / scale)))
            self._proj = QMatrix4x4()
            self._proj.perspective(fov, aspect, 0.1, 100)
            self._view = QMatrix4x4()
            self._view.lookAt(QVector3D(0,0,0), QVector3D(0,0,-1), QVector3D(0,1,0))
            # 基准俯仰 -30°：默认视野中心 Alt≈30°（旧值 +30 让默认视线
            # 落在地平线下 30°，GL 星图几乎只剩地平线以下天区）。
            self._view.rotate(-self._rot_x - 30, 1, 0, 0)
            self._view.rotate(-self._rot_z, 0, 1, 0)
            self._view.scale(-1.0, 1.0, 1.0)
        except (Exception, OverflowError):
            # 视图矩阵建立失败：退回默认单位矩阵，避免后续 map() 产生非有限坐标
            self._proj = QMatrix4x4()
            self._view = QMatrix4x4()
            traceback.print_exc()

    def _draw_skybox(self):
        if not hasattr(self, '_skp'): return
        # 天空盒必须在所有天体之后（深度上），直接关闭深度测试最稳妥：
        # 既避免 z=1 与已清除深度比较的边界问题，也避免驱动对超大三角形的裁剪差异。
        GL.glDisable(GL.GL_DEPTH_TEST)
        GL.glDepthMask(GL.GL_FALSE)
        self._skp.bind()
        try:
            inv_vp, ok = (self._proj * self._view).inverted()
        except Exception:
            inv_vp, ok = QMatrix4x4(), False
        if ok:
            _set_mat4_uniform(self._skp, b"uInvViewProj", inv_vp)
        # 必须显式传 float：uniform 声明为 float，若传 Python int，PySide6 会
        # 选中 int 重载导致着色器收到未定义值（夜空亮度随机跳变）。
        _sun_alt = _num(self._sun.get("altitude"), -90.0) if isinstance(self._sun, dict) else -90.0
        _sun_az = _num(self._sun.get("azimuth"), 180.0) if isinstance(self._sun, dict) else 180.0
        sx, sy, sz = _altaz_to_xyz(_sun_alt, _sun_az)
        _set_float_uniform(self._skp, b"uSunAltitude", _sun_alt)
        _set_vec3_uniform(self._skp, b"uSunDir", sx, sy, sz)
        lp={"暗空区":0.1,"乡村":0.3,"郊区":0.5,"城市":0.8}.get(config.light_pollution,0.5)
        _set_float_uniform(self._skp, b"uMilkyWayAlpha", max(0.0,1.0-lp*1.2))
        self._skvao.bind(); GL.glDrawArrays(GL.GL_TRIANGLES,0,3); self._skvao.release()
        self._skp.release()
        GL.glDepthMask(GL.GL_TRUE)
        GL.glEnable(GL.GL_DEPTH_TEST)

    def _draw_stars_gl(self):
        if not self._show_stars or not self._st_cnt:
            return
        if not hasattr(self, '_sp'): return
        self._sp.bind()
        _set_mat4_uniform(self._sp, b"uProjection", self._proj)
        _set_mat4_uniform(self._sp, b"uView", self._view)
        # gl_PointSize 是物理像素；乘 devicePixelRatio 才能与 2D 的逻辑像素
        # 星点大小一致，否则 150%/225% 缩放下恒星明显偏小。
        try:
            dpr = float(self.devicePixelRatioF())
        except Exception:
            dpr = 1.0
        _set_float_uniform(self._sp, b"uPointScale",
                           max(0.3, self._view_scale) * max(1.0, dpr))
        _set_float_uniform(self._sp, b"uTime", self._time)
        self._stvao.bind()
        GL.glDepthMask(GL.GL_FALSE)
        try:
            GL.glDrawArrays(GL.GL_POINTS, 0, self._st_cnt)
        finally:
            GL.glDepthMask(GL.GL_TRUE)
            self._stvao.release()
        self._sp.release()

    # ═══ World → screen ═══
    def _w2s(self,alt,az,w,h):
        x,y,z=_altaz_to_xyz(alt,az)
        # 用 map() 完成矩阵乘法 + 齐次除法（本 PySide6 不支持 mat*QVector3D）
        v=self._proj.map(self._view.map(QVector3D(x*5,y*5,z*5)))
        if v.z()<=-1 or v.z()>=1:  # 裁剪空间之外（含相机背后）
            return None
        return QPointF((v.x()+1)*.5*w,(1-v.y())*.5*h)

    def _hit_pt(self,alt,az,w,h):
        p=self._w2s(alt,az,w,h)
        return p if p and 0<p.x()<w and 0<p.y()<h else None

    # ═══ QPainter overlay ═══
    def _draw_overlay(self):
        p=QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        w,h=self.width(),self.height()
        for lst in [self._hit_stars,self._hit_planets,self._hit_suns,self._hit_moons,
                     self._hit_sats,self._hit_ac,self._hit_dsos_list,self._hit_minor_list]: lst.clear()
        try:
            # 逐个子图层独立兜底：任何一层（例如卫星层碰到缺字段的 TLE 记录）
            # 抛异常都不应连累后面的图层，否则一条脏数据能让半个星图消失。
            for fn in (self._ov_grid, self._ov_constellations, self._ov_planets,
                       self._ov_sun_moon, self._ov_sats, self._ov_ac, self._ov_stars,
                       self._ov_minor, self._ov_dso):
                try:
                    fn(p, w, h)
                except Exception:
                    traceback.print_exc()
            try:
                self._ov_hover(p)
            except Exception:
                traceback.print_exc()
            for fn in (self._ov_info, self._draw_aircraft_warnings, self._ov_camera_fov, self._ov_status):
                try:
                    fn(p, w, h)
                except Exception:
                    traceback.print_exc()
        finally:
            # p.end() 必须在 finally：否则异常路径上 QPainter 仍持有 paint device，
            # 下一帧再构造 QPainter 会报 "Painter already active" 并彻底黑屏。
            try:
                p.end()
            except Exception:
                pass

    def _scene_site(self):
        lat = getattr(self, "_scene_latitude", None)
        lon = getattr(self, "_scene_longitude", None)
        if lat is None:
            lat = config.latitude
        if lon is None:
            lon = config.longitude
        return lat, lon

    def _ov_grid(self,p,w,h):
        """真实地平圈 / 高度圈 / RA-Dec 网格。

        GL 旧实现只画一个与透视无关的圆当作地平线，既没有高度圈也没有坐标网格，
        与 2D 渲染器及 README 的图例说明不一致。这里按真实 alt/az 采样后投影。
        """
        p.setBrush(Qt.NoBrush)
        lst = self._approx_lst()
        lat, lon = self._scene_site()
        paths = self._grid_paths(w, h, lst, lat, lon)
        for path, pen in paths:
            p.setPen(pen)
            p.drawPath(path)

        for az, lbl, col in [(0, "北", Theme.ACCENT), (90, "东", Theme.STAR_GOLD),
                             (180, "南", Theme.WARNING), (270, "西", Theme.ACCENT)]:
            pt = self._w2s(5, az, w, h)
            if pt:
                p.setPen(_c(col, 160))
                p.setFont(Theme.font(10, True))
                p.drawText(int(pt.x() - 10), int(pt.y() - 4), lbl)

    def _grid_paths(self, w, h, lst, lat=None, lon=None):
        """构建并缓存高度圈 + RA/Dec 网格路径（视角/恒星时未变时直接复用）。"""
        if lat is None or lon is None:
            s_lat, s_lon = self._scene_site()
            if lat is None:
                lat = s_lat
            if lon is None:
                lon = s_lon
        key = (round(lst, 3), round(self._rot_x, 2), round(self._rot_z, 2),
               round(self._view_scale, 3), w, h, config.is_pro,
               config.pro_settings.get("show_ra_dec_grid", True),
               round(lat, 4), round(lon, 4), self.devicePixelRatioF())
        cached = getattr(self, "_grid_render_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]

        out = []
        mvp = self._proj * self._view
        mesh = sky_lines.horizon_grid(dome=False)
        coords = sky_lines.gl_coordinates(mesh[0], mvp, w, h)
        for (path, _, _), alpha in zip(sky_lines.grid_paths(mesh, coords, w, h), (80, 42, 30)):
            style = Qt.PenStyle.SolidLine if not out else Qt.PenStyle.DashLine
            out.append((path, sky_lines.sky_line_pen(_c(Theme.TEXT_PRIMARY, alpha), 1, style,
                                                    self.devicePixelRatioF())))

        if config.is_pro and config.pro_settings.get("show_ra_dec_grid", True):
            mesh = sky_lines.equatorial_grid(round(lst, 3), lat)
            coords = sky_lines.gl_coordinates(mesh[0], mvp, w, h)
            pen = sky_lines.sky_line_pen(_c(Theme.RA_DEC_LINE, 60), 1, Qt.PenStyle.DashLine,
                                        self.devicePixelRatioF())
            for path, _, _ in sky_lines.grid_paths(mesh, coords, w, h, equatorial=True):
                out.append((path, pen))

        self._grid_render_cache = (key, out)
        return out

    def _ov_constellations(self,p,w,h):
        if not self._show_constellations or not self._const_lines:
            return
        lst = self._approx_lst()
        lat, _ = self._scene_site()
        key = (round(lst, 3), lat, self._rot_x, self._rot_z,
               self._view_scale, w, h, id(self._const_lines))
        cached = getattr(self, "_const_render_cache", None)
        if cached is not None and cached[0] == key:
            path = cached[1]
        else:
            vectors = sky_lines.constellation_vectors(self, lst, lat)
            coords = sky_lines.gl_coordinates(vectors, self._proj * self._view, w, h)
            path = sky_lines.constellation_path(vectors, coords, w, h)
            self._const_render_cache = (key, path)

        p.setPen(sky_lines.sky_line_pen(_c(Theme.ACCENT_DIM), 1., Qt.PenStyle.DashLine,
                                       self.devicePixelRatioF()))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

    def _ov_stars(self,p,w,h):
        """登记亮星命中记录，使 GL 渲染器下的恒星也可双击打开详情面板。

        self._stars 由 HYG 星表按设备档位取数（默认 400~1200 颗），逐帧开销可忽略。
        """

        if not getattr(self,'_show_stars',True): return
        # 与 2D 渲染器一致：标签有预算上限，但双筒/望远镜档也保留亮星名称，
        # 不再因为星数多就把标签全部关掉。self._stars 已按星等升序。
        max_labels = 24 if len(self._stars) <= 80 else 12
        labeled = 0
        for star, s in catalog_render.projected(self, catalog_render.stars(self), w, h):
            if star["altitude"] <= 0:
                continue
            self._hit_stars.append({**star,"sx":s.x(),"sy":s.y(),"type":"star"})
            name = star.get("name")
            if config.is_pro and self._view_scale >= 1.5 and name and labeled < max_labels:
                labeled += 1
                col = star.get("color") or "#FFFFFF"
                p.setPen(_c(col, 210))
                p.setFont(Theme.caption())
                p.drawText(int(s.x() + 6), int(s.y() - 5), str(name))

    def _ov_planets(self,p,w,h):
        if not self._show_planets: return
        for pl in self._planets:
            if not isinstance(pl,dict): continue
            alt=_num(pl.get("altitude"),None); az=_num(pl.get("azimuth"),None)
            if alt is None or az is None or alt < 0: continue
            s=self._hit_pt(alt,az,w,h)
            if not s: continue
            name=str(pl.get("name") or "") + ("（模拟）" if pl.get("synthetic") else "")
            self._hit_planets.append({**pl,"name":name,"sx":s.x(),"sy":s.y(),"type":"planet"})
            col=QColor(pl.get("color") or "#6C8CFF")
            if not col.isValid(): col=QColor("#6C8CFF")
            p.setPen(col); p.setFont(Theme.font(10,True))
            p.drawText(int(s.x()-20),int(s.y()-12),name)
            p.setBrush(col); p.setPen(Qt.NoPen); p.drawEllipse(s,4,4)

    def _ov_sun_moon(self,p,w,h):
        if not self._show_sun_moon: return
        # Sun
        if self._sun and _num(self._sun.get("altitude"), -90) >= 0:
            s=self._hit_pt(self._sun["altitude"],self._sun["azimuth"],w,h)
            if s:
                self._hit_suns.append({**self._sun,"sx":s.x(),"sy":s.y(),"type":"sun","name":"太阳"})
                p.setPen(QPen(QColor(255,200,50),2)); p.setBrush(QBrush(QColor(255,200,50,60)))
                p.drawEllipse(s,10,10); p.setBrush(QColor(255,220,50)); p.drawEllipse(s,5,5)
        # Moon（含相位形状，旧 GL 只画两个灰圆，用户看不出月相）
        if self._moon and _num(self._moon.get("altitude"), -90) >= 0:
            s=self._hit_pt(self._moon["altitude"],self._moon["azimuth"],w,h)
            if s:
                ph=self._moon.get("phase",{})
                self._hit_moons.append({**self._moon,"sx":s.x(),"sy":s.y(),"type":"moon","name":f"月亮({ph.get('name','')})"})
                mp=_num(ph.get("phase"),0.0)
                illum=moon_illumination(mp)
                p.setPen(Qt.NoPen); p.setBrush(QColor(40,45,65)); p.drawEllipse(s,8,8)
                if illum > 0.01:
                    p.setBrush(QColor(230,235,245,max(80,int(220*illum))))
                    p.drawPath(moon_bright_path(s, 8, mp))
                p.setPen(QPen(QColor(180,190,210,100),1)); p.setBrush(Qt.NoBrush); p.drawEllipse(s,8,8)

    def _ov_sats(self,p,w,h):
        if not config.is_pro or not self._show_satellites: return
        _sat_cutoff=min(self._device_config["mag_limit"], config.pro_settings.get("sat_max_mag",99))
        for sat in self._satellites:
            if not isinstance(sat,dict): continue
            if sat.get("synthetic"): continue
            if sat.get("mag",99) > _sat_cutoff: continue
            alt=_num(sat.get("altitude"),None); az=_num(sat.get("azimuth"),None)
            if alt is None or az is None or alt<=0: continue
            s=self._hit_pt(alt,az,w,h)
            if not s: continue
            hexc=sat.get("color") or "#FFFFFF"
            col=QColor(hexc)
            if not col.isValid(): col=QColor("#FFFFFF"); hexc="#FFFFFF"
            traj = sat.get("trajectory") or []
            if traj and self._view_scale > 1.5:
                pts = []
                for tp in traj:
                    if not isinstance(tp, dict):
                        pts.append(None)
                        continue
                    t_alt = _num(tp.get("alt"), None)
                    t_az = _num(tp.get("az"), None)
                    if t_alt is None or t_az is None or t_alt <= 0:
                        pts.append(None)
                        continue
                    pts.append(self._w2s(t_alt, t_az, w, h))
                tlen = len(pts)
                for i in range(1, tlen):
                    if pts[i - 1] is None or pts[i] is None:
                        continue
                    alpha = max(20, int(180 * (1 - i / tlen)))
                    p.setPen(QPen(_c(hexc, alpha), max(0.5, 1 / self._view_scale), Qt.PenStyle.DashLine))
                    p.drawLine(pts[i - 1], pts[i])
            name=str(sat.get("name") or "卫星")
            self._hit_sats.append({**sat,"sx":s.x(),"sy":s.y(),"type":"satellite","name":name})
            p.setPen(Qt.NoPen); p.setBrush(col); p.drawEllipse(s,3,3)
            p.setPen(_c(hexc,180)); p.setFont(Theme.caption())
            p.drawText(int(s.x()-15),int(s.y()-6),name)

    def _ov_ac(self,p,w,h):
        if not config.is_pro or not self._show_aircraft or not self._aircraft: return
        label_jobs=[]
        for ac in self._aircraft:
            if not isinstance(ac,dict): continue
            alt=_num(ac.get("altitude"),None); az=_num(ac.get("azimuth"),None)
            if alt is None or az is None or alt<0: continue
            s=self._hit_pt(alt,az,w,h)
            if not s: continue
            traj = ac.get("trajectory") or []
            if traj and self._view_scale > 1.0:
                pts = [s]
                for tp in traj:
                    if not isinstance(tp, dict):
                        pts.append(None)
                        continue
                    t_alt = _num(tp.get("alt"), None)
                    t_az = _num(tp.get("az"), None)
                    if t_alt is None or t_az is None or t_alt < 0:
                        pts.append(None)
                        continue
                    pts.append(self._w2s(t_alt, t_az, w, h))
                tlen = len(pts)
                for i in range(1, tlen):
                    if pts[i - 1] is None or pts[i] is None:
                        continue
                    alpha = max(30, int(200 * (1 - i / tlen)))
                    p.setPen(QPen(_c("#FF6633", alpha), max(0.5, 1 / self._view_scale), Qt.PenStyle.DashLine))
                    p.drawLine(pts[i - 1], pts[i])
            callsign=str(ac.get("callsign") or "未知")
            self._hit_ac.append({**ac,"sx":s.x(),"sy":s.y(),"type":"aircraft","name":callsign})
            p.setPen(Qt.NoPen); p.setBrush(QColor(255,120,50)); p.drawEllipse(s,3,3)
            label_jobs.append((s,callsign))

        # 与 2D 渲染器一致：标签做简单碰撞避让，密集空域只保留最近的若干架，
        # 其余保留圆点并提示数量，避免多行呼号糊成一团。
        if label_jobs:
            p.setFont(Theme.caption()); fm=p.fontMetrics()
            used=[]; drawn=0
            label_jobs.sort(key=lambda t: math.hypot(t[0].x()-w/2, t[0].y()-h/2))
            for s,callsign in label_jobs:
                if drawn>=20: break
                label=f"✈{callsign}"
                tw=fm.horizontalAdvance(label); th=fm.height()
                candidates=[
                    QRectF(s.x()+5, s.y()-th-4, tw+2, th),
                    QRectF(s.x()+5, s.y()+4, tw+2, th),
                    QRectF(s.x()-tw-5, s.y()-th-4, tw+2, th),
                ]
                for box in candidates:
                    if box.left()<2 or box.right()>w-2 or box.top()<2 or box.bottom()>h-2:
                        continue
                    if any(box.intersects(u) for u in used):
                        continue
                    used.append(box)
                    drawn+=1
                    p.setPen(_c(Theme.WARNING,200))
                    p.drawText(int(box.left()+1), int(box.top()+fm.ascent()), label)
                    break
            suppressed=len(label_jobs)-drawn
            if suppressed>0:
                p.setPen(_c(Theme.TEXT_MUTED,110))
                p.drawText(w-130, h-28, f"另有 {suppressed} 架未标注")

    def _draw_aircraft_warnings(self, p, w, h):
        if not config.is_pro or not self._aircraft_warnings:
            return
        y = 20
        p.setFont(Theme.font(11, bold=True))
        fm = QFontMetrics(p.font())
        for warn in self._aircraft_warnings[:3]:
            if not isinstance(warn, dict):
                continue
            sep = _num(warn.get("separation"), None)
            if sep is None:
                continue
            text = f"⚠️ {warn.get('callsign') or '未知'} 距目标 {sep:.0f}°"
            tw = fm.horizontalAdvance(text) + 20
            p.setBrush(QBrush(_c(Theme.DANGER, 200)))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(w - tw - 16, y, tw, 24, 6, 6)
            p.setPen(QPen(Qt.GlobalColor.white))
            p.drawText(int(w - tw - 8), int(y + 16), text)
            y += 30

    def _ov_dso(self,p,w,h):
        if not self.dso_layer_enabled(): return
        table = catalog_render.deep_sky(self)
        visible = catalog_render.projected(self, table, w, h, limit=MAX_DSO_DRAW)

        def display_name(record):
            cn = (record.get("cn") or "").strip()
            oid = record.get("id", "")
            return f"{oid} {cn}" if cn else f"{oid}({record.get('name', '')})"

        for (record, category, b), s in visible.labeled(MAX_DSO_LABELS):
            col = _DSO_CAT_COLORS[category]
            r = 4 + round(b * 4)
            alpha = round(120 + b * 135)
            label = display_name(record)
            self._hit_dsos_list.append(dict(record, name=label, sx=s.x(), sy=s.y()))
            p.setPen(QPen(_c(col, alpha), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(s, r, r)
            if b > 0.5:
                p.setBrush(QBrush(_c(col, round(b * 45))))
                p.setPen(Qt.NoPen)
                p.drawEllipse(s, r, r)
            p.setPen(_c(col, 100))
            p.setFont(Theme.caption())
            p.drawText(int(s.x() + 7), int(s.y() + 3), label)

        catalog_render.paint_dso_dots(p, visible, MAX_DSO_LABELS, self._hit_dsos_list, _DSO_CAT_COLORS, display_name)

    def _ov_minor(self,p,w,h):
        if not self._show_minor or not config.is_pro: return
        # 直接复用上游（Skyfield）预计算的高度/方位，与 2D 星图一致；
        # 不再用 _approx_lst 重算（既重复又放大儒略日偏移，且两渲染器会画在不同位置）。
        for body in self._minor:
            alt=body.get("altitude",-99); az=body.get("azimuth",0)
            if alt<=0: continue
            s=self._hit_pt(alt,az,w,h)
            if not s: continue
            name=body.get("name",""); color=body.get("color","#C9A66B")
            mag=body.get("mag")
            if mag is None: continue
            # 小行星/彗星可见性跟随当前观测设备的星等上限（与 DSO 一致）
            if mag > min(self._device_config["mag_limit"], config.pro_settings.get("minor_max_mag", 99)):
                continue
            size=max(2.2,min(6.0,(11.0-mag)*0.5))
            self._hit_minor_list.append({**body, "type": body.get("type", "asteroid"),
                                         "sx": s.x(), "sy": s.y()})
            p.setPen(QPen(_c(color,220),1.5)); p.setBrush(QBrush(_c(color,180))); p.drawEllipse(s,size,size)
            if body.get("type")=="comet":
                p.setPen(QPen(_c(color,160),1,Qt.DashLine)); p.drawLine(int(s.x()),int(s.y()),int(s.x()+size*2.2),int(s.y()-size*2.2))
            p.setPen(_c(color,200)); p.setFont(Theme.caption())
            p.drawText(int(s.x()+6),int(s.y()+3),name)

    def _approx_lst(self):
        from app.api.astronomy_api import _approx_lst
        dt = getattr(self, "_scene_observed_at", None) or site_now()
        lat, lon = self._scene_site()
        lst = _approx_lst(lat, lon, dt)
        return lst if isinstance(lst, (int, float)) and math.isfinite(lst) else 0.0

    def _ov_hover(self,p):
        if not self._hovered: return
        px,py=self._hovered.get("sx",0),self._hovered.get("sy",0)
        p.setPen(QPen(_c(Theme.ACCENT,120),1.5)); p.setBrush(Qt.NoBrush); p.drawEllipse(QPointF(px,py),HOVER_R,HOVER_R)

    def _ov_info(self,p,w,h):
        if not self._selected_obj and not self._hovered: return
        obj=self._selected_obj or self._hovered
        name=obj.get("name","?"); lines=[f"{name}"]
        if obj.get("type") == "aircraft" and (self._selected_obj or obj.get("aircraft_model")
                                             or obj.get("model") or obj.get("aircraft_type")):
            lines.append(f"机型: {aircraft_model_text(obj, include_code=True)}")
        lines.append(f"Alt {obj.get('altitude',0):.1f}°  Az {obj.get('azimuth',0):.1f}°")
        # 与 2D 星图保持一致：所有天体统一提示双击打开内置详情面板，不显示具体外部站点名
        lines.append("📖 详细知识: 双击了解详情")
        p.setFont(Theme.caption()); fm=QFontMetrics(p.font())
        lh=fm.height()+2; bw=min(w-20,max(fm.horizontalAdvance(l) for l in lines)+20); bh=len(lines)*lh+12
        bx=max(8, min(20, w-bw-10)); by=20
        p.setBrush(QBrush(QColor(11,14,26,220))); p.setPen(QPen(_c(Theme.DIVIDER,100),1))
        p.drawRoundedRect(QRectF(bx,by,bw,bh),6,6)
        p.setPen(_c(Theme.TEXT_PRIMARY,200))
        for i,ln in enumerate(lines):
            p.drawText(int(bx+10),int(by+12+i*lh),fm.elidedText(ln, Qt.TextElideMode.ElideMiddle, bw - 20))

    def _ov_status(self,p,w,h):
        dc=self._device_config; now=site_now()
        txt=f"{dc['icon']}{dc['name']} | {config.city_name} {now.strftime('%H:%M:%S')} | {self._view_scale:.1f}x"
        p.setPen(QPen(_c(Theme.TEXT_MUTED,60),1)); p.setFont(Theme.caption()); p.drawText(16,h-12,txt)

    def _sensor_path(self, w, h):
        from app.widgets.optical_frame import frame_path, tangent_direction
        center = self.view_center()
        fov = min(160, max(1, 90 / self._view_scale))
        pixel_scale = 2 * math.tan(math.radians(fov / 2)) / max(h, 1)
        # Right-handed view: east is screen left, west is screen right.
        a, z = tangent_direction(center["altitude"], center["azimuth"],
                                 self._fov_center.x() * pixel_scale,
                                 -self._fov_center.y() * pixel_scale)
        return frame_path(self._camera_fov, {"altitude": a, "azimuth": z},
                          lambda alt, az: self._w2s(alt, az, w, h))

    def _fov_rect(self, w, h):
        if not self._show_fov or not self._camera_fov or not self._camera_fov.get("show", True):
            return None
        rect = self._sensor_path(w, h).boundingRect()
        return rect if not rect.isEmpty() else None

    def _ov_camera_fov(self, p, w, h):
        from app.widgets.optical_frame import paint_frame
        if self._show_fov and self._camera_fov:
            paint_frame(p, self._sensor_path(w, h), self._camera_fov)

    # ═══ Events ═══
    def wheelEvent(self,e):
        f=1.1 if e.angleDelta().y()>0 else 1/1.1
        self._view_scale=max(0.3,min(8,self._view_scale*f))
        self._hovered=None
        self.update()

    def mousePressEvent(self,e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        rect = self._fov_rect(self.width(), self.height())
        if rect is not None and rect.contains(e.position()):
            self._fov_dragging = True
            self._fov_drag_start = e.position()
            self._fov_center_start = QPointF(self._fov_center)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        self._press=e.position(); self._pan_moved=False; self._pan_sx=self._rot_z; self._pan_sy=self._rot_x
        self._start_animation()

    def mouseMoveEvent(self,e):
        self._mouse_pos=e.position()
        if not e.buttons() & Qt.MouseButton.LeftButton:
            if self._press is not None:
                self._stop_animation()
            self._press = None
            if self._fov_dragging:
                self._fov_dragging = False
                self.setCursor(Qt.CursorShape.ArrowCursor)
        if self._fov_dragging:
            delta = e.position() - self._fov_drag_start
            self._fov_center = QPointF(
                self._fov_center_start.x() + delta.x(),
                self._fov_center_start.y() + delta.y(),
            )
            self.update()
            return
        if e.buttons()&Qt.LeftButton and self._press is not None:
            dx=e.position().x()-self._press.x(); dy=e.position().y()-self._press.y()
            if (e.position() - self._press).manhattanLength() > 5:
                self._pan_moved = True
                self._hovered = None
            # 与 2D 一致的「抓住天空拖动」：向下拖 → 视野上移，向上拖 → 视野下移
            self._rot_z=self._pan_sx+dx*.3; self._rot_x=max(_MIN_PITCH, min(_MAX_PITCH, self._pan_sy + dy*.3))
            self.update()
        else:
            pos=e.position(); hit=self._hit_test(pos)
            if hit!=self._hovered: self._hovered=hit; self.update()

    def mouseReleaseEvent(self,e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if self._fov_dragging:
            self._fov_dragging = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            self._stop_animation()
            return
        if self._press is not None and not getattr(self, "_pan_moved", False) and (e.position() - self._press).manhattanLength() <= 5:
            pos=e.position(); hit=self._hit_test(pos)
            self._toggle_selection(hit)
            self._compute_aircraft_warnings()
            self.update()
        self._press=None
        self._pan_moved=False
        self._stop_animation()

    def keyPressEvent(self,e):
        """R 键重置视角；方向键转天区（伪 AR）。"""
        if e.key()==Qt.Key.Key_R:
            self._view_scale=1.0; self._rot_x=0.0; self._rot_z=0.0
            self._hovered=None
            self.update()
            return
        key=e.key(); step=5.0
        if key==Qt.Key.Key_Left:
            self._rot_z+=step   # rz 增大 = 视线向左（az 减小）
        elif key==Qt.Key.Key_Right:
            self._rot_z-=step
        elif key==Qt.Key.Key_Up:
            self._rot_x=min(_MAX_PITCH, self._rot_x + step)
        elif key==Qt.Key.Key_Down:
            self._rot_x=max(_MIN_PITCH, self._rot_x - step)
        else:
            super().keyPressEvent(e)
            return
        self._hovered=None
        self.update()

    def _hit_items(self):
        return (self._hit_suns + self._hit_moons + self._hit_sats + self._hit_ac
                + self._hit_planets + self._hit_stars + self._hit_dsos_list
                + self._hit_minor_list)
