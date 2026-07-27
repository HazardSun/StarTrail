"""Hybrid GL + QPainter star chart renderer.

GL: skybox, star Gaussian sprites, scintillation.
QPainter overlay: planets, sun, moon, satellites, aircraft, DSO,
                  grids, labels, info panels, hover, click.
"""
import math, ctypes, traceback
from datetime import datetime
import numpy as np

from PySide6.QtWidgets import QSizePolicy
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, Signal
from PySide6.QtGui import (QMatrix4x4, QVector3D, QColor, QPainter,
                           QPen, QBrush, QFontMetrics, QSurfaceFormat)
from PySide6.QtOpenGL import (QOpenGLShader, QOpenGLShaderProgram,
                              QOpenGLBuffer, QOpenGLVertexArrayObject)
from OpenGL import GL

from app.theme import Theme
from app.config import config
from app.api.astronomy_api import sky, DEVICE_CONFIGS, compute_satellites_bg
from app.widgets.gl_shaders import (STAR_VERTEX_SHADER, STAR_FRAGMENT_SHADER,
                                    SKYBOX_VERTEX_SHADER, SKYBOX_FRAGMENT_SHADER)

_RAD = math.pi / 180.0
HOVER_R = 12

def _c(hex_color, a=255):
    c = QColor(hex_color)
    if a < 255: c.setAlpha(a)
    return c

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

class GLHybridChart(QOpenGLWidget):
    # GL 初始化失败时发出的信号，供 sky_view 在运行时无缝回退到 2D 渲染器 StarChart
    gl_init_failed = Signal()

    def __init__(self, parent=None):
        fmt = QSurfaceFormat(); fmt.setSamples(4); fmt.setSwapInterval(1)
        QSurfaceFormat.setDefaultFormat(fmt)
        super().__init__(parent)
        self.setMinimumSize(500, 400)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self._show_stars = self._show_planets = self._show_sun_moon = True
        self._show_satellites = self._show_aircraft = True
        self._show_dso = self._show_dso_nebula = self._show_dso_cluster = self._show_dso_galaxy = True
        self._show_constellations = True
        self._stars = []; self._planets = []; self._sun = None; self._moon = None
        self._satellites = []; self._aircraft = []; self._aircraft_warnings = []; self._dsos = []
        self._const_lines = {}; self._dso_visibility = []
        self._device_index = 0; self._device_config = DEVICE_CONFIGS[0]
        self._view_scale = 1.0; self._rot_x = 0.0; self._rot_z = 0.0
        self._proj = QMatrix4x4(); self._view = QMatrix4x4()
        self._hovered = None; self._selected = None
        self._mouse_pos = None; self._panning = False
        self._press = None; self._pan_sx = 0.0; self._pan_sy = 0.0
        self._hit_stars = []; self._hit_planets = []; self._hit_suns = []
        self._hit_moons = []; self._hit_sats = []; self._hit_ac = []; self._hit_dsos_list = []
        self._time = 0.0
        self._camera_fov = None
        self._tick = QTimer(self); self._tick.timeout.connect(self._on_tick); self._tick.start(33)
        self._idle = True
        self._refresh_timer = QTimer(self); self._refresh_timer.timeout.connect(self.refresh); self._refresh_timer.start(600000)
        self._net_timer = QTimer(self); self._net_timer.timeout.connect(self._refresh_net); self._net_timer.start(600000)
        QTimer.singleShot(3000, self._refresh_net)
        self._gl_ok = False
        self._fallback_emitted = False  # 保证 gl_init_failed 信号仅发射一次
        self._st_upload_ok = True       # 星星上传是否成功（失败仅跳过 GL 星星绘制）
        self._overlay_failed = False    # 叠加层是否曾失败（避免反复尝试）
        self._last_paint_ms = 0

    def set_show(self, k, v): setattr(self, f"_show_{k}", v); self.update()
    def set_device(self, i):
        self._device_index = i; self._device_config = DEVICE_CONFIGS[i]; self.refresh()

    def set_camera_fov(self, params):
        self._camera_fov = params
        self.update()

    def _emit_fallback(self):
        """线程 / GL 上下文安全地、且仅一次地通知上层回退到 2D 渲染器。

        在 GL 调用栈内直接 emit 信号在某些驱动/平台上可能引发二次异常，
        因此用 QTimer.singleShot(0, ...) 把 emit 延迟到 GL 上下文之外执行。
        """
        if self._fallback_emitted:
            return
        self._fallback_emitted = True
        self._gl_ok = False
        QTimer.singleShot(0, lambda: self.gl_init_failed.emit())

    def refresh(self):
        dt = datetime.now()
        self.update()
        self._refresh_async(dt)

    def _refresh_async(self, dt):
        from app.core.background_worker import run_in_background

        def _compute():
            mag_limit = self._device_config["mag_limit"]
            stars = sky.get_bright_stars_altaz(dt, mag_limit)
            planets = sky.get_planet_positions(dt)
            sun = sky.get_sun_position(dt)
            moon = sky.get_moon_position(dt)
            const_lines = sky.get_constellation_lines()
            dsos = sky.get_dso_list()
            dso_vis = sky.get_dso_visibility(dt) if config.is_pro else []
            return stars, planets, sun, moon, const_lines, dsos, dso_vis

        def _on_done(result):
            try:
                stars, planets, sun, moon, const_lines, dsos, dso_vis = result
                self._stars = stars
                self._planets = planets
                self._sun = sun
                self._moon = moon
                self._const_lines = const_lines
                self._dsos = dsos
                self._dso_visibility = dso_vis
                self._upload_pending = True
                self.update()
            except Exception:
                pass

        run_in_background(_compute, on_finished=_on_done)

    def _refresh_net(self):
        if not config.is_pro: return
        from app.core.background_worker import run_in_background

        def _fetch_and_compute():
            d = sky.get_satellite_positions_bg()
            return compute_satellites_bg(d)

        run_in_background(_fetch_and_compute,
                          on_finished=lambda r: (setattr(self, '_satellites', r or []), self.update()),
                          on_error=lambda e: None)

    def _on_tick(self):
        if not self._idle:
            self._time += 0.033
            self.update()

    def _start_animation(self):
        self._idle = False
        if not self._tick.isActive():
            self._tick.start(33)

    def _stop_animation(self):
        self._idle = True

    def guide_goto(self, alt, az):
        """Rotate view to center on given altitude/azimuth."""
        self._rot_x = 90 - alt
        self._rot_z = az - 180
        self._view_scale = 2.0
        self.update()

    # ═══ OpenGL ═══
    def initializeGL(self):
        # 整体包 try/except：任何 GL 上下文/着色器异常都不让其冒泡，
        # 而是置 _gl_ok=False、打印诊断并通知上层回退到 2D 渲染器。
        try:
            GL.glClearColor(0,0,0.02,1); GL.glEnable(GL.GL_DEPTH_TEST)
            GL.glEnable(GL.GL_PROGRAM_POINT_SIZE); GL.glEnable(GL.GL_BLEND)
            GL.glBlendFunc(GL.GL_SRC_ALPHA, GL.GL_ONE_MINUS_SRC_ALPHA)
            self._sp = QOpenGLShaderProgram()
            self._sp.addShaderFromSourceCode(QOpenGLShader.Vertex, STAR_VERTEX_SHADER)
            self._sp.addShaderFromSourceCode(QOpenGLShader.Fragment, STAR_FRAGMENT_SHADER); self._sp.link()
            self._skp = QOpenGLShaderProgram()
            self._skp.addShaderFromSourceCode(QOpenGLShader.Vertex, SKYBOX_VERTEX_SHADER)
            self._skp.addShaderFromSourceCode(QOpenGLShader.Fragment, SKYBOX_FRAGMENT_SHADER); self._skp.link()
            sb = np.array([-1,-1,-1,1,-1,-1,1,1,-1,-1,-1,-1,1,1,-1,-1,1,-1,
                -1,-1,1,1,-1,1,1,1,1,-1,-1,1,1,1,1,-1,1,1,
                -1,1,-1,1,1,-1,1,1,1,-1,1,-1,1,1,1,-1,1,1,
                -1,-1,-1,-1,1,-1,-1,1,1,-1,-1,-1,-1,1,1,-1,-1,1,
                1,-1,-1,1,1,-1,1,1,1,1,-1,-1,1,1,1,1,-1,1,
                -1,-1,-1,-1,-1,1,1,-1,1,-1,-1,-1,1,-1,1,1,-1,-1], dtype=np.float32)
            self._skvao = QOpenGLVertexArrayObject(); self._skvao.create(); self._skvao.bind()
            self._skvbo = QOpenGLBuffer(); self._skvbo.create(); self._skvbo.bind()
            self._skvbo.allocate(sb.tobytes(), sb.nbytes)
            GL.glVertexAttribPointer(0,3,GL.GL_FLOAT,GL.GL_FALSE,0,None); GL.glEnableVertexAttribArray(0)
            self._skvao.release()
            self._stvao = QOpenGLVertexArrayObject(); self._stvao.create()
            self._stvbo = QOpenGLBuffer(); self._stvbo.create()
            self._gl_ok = True
        except (Exception, OverflowError) as _err:
            self._gl_ok = False
            traceback.print_exc()
            # 延迟、且仅一次地通知上层回退（避免 GL 上下文内直接 emit 引发的二次异常）
            self._emit_fallback()

    def resizeGL(self,w,h): GL.glViewport(0,0,w,h)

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
                # hash() 可能返回很大的整数，先取模再乘，确保落入 float32 安全区间
                phase = (hash(s.get("name", "")) % 1000) * 0.00628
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
            self._st_upload_ok = True
        except (Exception, OverflowError):
            # 仅跳过 GL 星星绘制，不影响后续 skybox / overlay
            self._st_upload_ok = False
            self._st_cnt = 0
            traceback.print_exc()

    # ═══ Paint ═══
    def paintGL(self):
        w, h = self.width(), self.height()
        if w < 4 or h < 4:
            return
        # 注：不再因 _gl_ok=False 直接 return —— overlay 是 QPainter，不依赖 GL，
        # 应始终绘制，保证即使 GL 初始化失败未及回退也有天体叠加层可见（绝不黑屏）。
        try:
            if getattr(self, '_upload_pending', False):
                self._upload_pending = False
                if self._gl_ok:
                    self._upload_stars()
            self._setup_view(w, h)
            if self._gl_ok:
                GL.glClear(GL.GL_COLOR_BUFFER_BIT | GL.GL_DEPTH_BUFFER_BIT)
                self._draw_skybox()
                self._draw_stars_gl()
            self._draw_overlay()
            self._last_paint_ms = 16  # FPS tracking for HUD
        except (Exception, OverflowError):
            # GL 绘制阶段任何未预期异常（含 OverflowError）：
            # 关闭 GL 渲染并触发上层无缝回退到 2D 渲染器，避免未处理异常导致启动崩溃。
            traceback.print_exc()
            self._emit_fallback()
            # 即便 GL 失败，也尽量把天体叠加层画出来，避免黑屏
            if not self._overlay_failed:
                try:
                    self._draw_overlay()
                except Exception:
                    self._overlay_failed = True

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
            self._view.rotate(-self._rot_x + 30, 1, 0, 0)
            self._view.rotate(self._rot_z, 0, 1, 0)
        except (Exception, OverflowError):
            # 视图矩阵建立失败：退回默认单位矩阵，避免后续 map() 产生非有限坐标
            self._proj = QMatrix4x4()
            self._view = QMatrix4x4()
            traceback.print_exc()

    def _draw_skybox(self):
        if not hasattr(self, '_skp'): return
        GL.glDepthMask(GL.GL_FALSE); self._skp.bind()
        self._skp.setUniformValue("uProjection",self._proj); self._skp.setUniformValue("uView",self._view)
        self._skp.setUniformValue("uSunAltitude",self._sun["altitude"] if self._sun else -90)
        lp={"暗空区":0.1,"乡村":0.3,"郊区":0.5,"城市":0.8}.get(config.light_pollution,0.5)
        self._skp.setUniformValue("uMilkyWayAlpha",max(0,1-lp*1.2))
        self._skvao.bind(); GL.glDrawArrays(GL.GL_TRIANGLES,0,36); self._skvao.release()
        self._skp.release(); GL.glDepthMask(GL.GL_TRUE)

    def _draw_stars_gl(self):
        if not hasattr(self,'_st_cnt') or self._st_cnt==0: return
        if not hasattr(self, '_sp'): return
        self._sp.bind()
        self._sp.setUniformValue("uProjection",self._proj); self._sp.setUniformValue("uView",self._view)
        self._sp.setUniformValue("uPointScale",max(0.3,self._view_scale)); self._sp.setUniformValue("uTime",self._time)
        self._stvao.bind(); GL.glDrawArrays(GL.GL_POINTS,0,self._st_cnt); self._stvao.release()
        self._sp.release()

    # ═══ World → screen ═══
    def _w2s(self,alt,az,w,h):
        x,y,z=_altaz_to_xyz(max(0,alt),az)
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
                     self._hit_sats,self._hit_ac,self._hit_dsos_list]: lst.clear()
        try:
            self._ov_grid(p,w,h); self._ov_planets(p,w,h); self._ov_sun_moon(p,w,h)
            self._ov_sats(p,w,h); self._ov_ac(p,w,h); self._ov_dso(p,w,h)
            self._ov_hover(p); self._ov_info(p,w,h); self._ov_camera_fov(p,w,h); self._ov_status(p,w,h)
        except Exception: traceback.print_exc()
        p.end()

    def _ov_grid(self,p,w,h):
        c=self._w2s(0,0,w,h)
        if c:
            r=min(w,h)*.42*self._view_scale
            p.setPen(QPen(_c(Theme.TEXT_PRIMARY,40),1)); p.setBrush(Qt.NoBrush); p.drawEllipse(c,r,r)
        for az,lbl,col in [(0,"北",Theme.ACCENT),(90,"东",Theme.STAR_GOLD),
                           (180,"南",Theme.WARNING),(270,"西",Theme.ACCENT)]:
            pt=self._w2s(5,az,w,h)
            if pt: p.setPen(_c(col,160)); p.setFont(Theme.font(10,True)); p.drawText(int(pt.x()-10),int(pt.y()-4),lbl)

    def _ov_planets(self,p,w,h):
        if not self._show_planets: return
        for pl in self._planets:
            s=self._hit_pt(pl["altitude"],pl["azimuth"],w,h)
            if not s: continue
            self._hit_planets.append({**pl,"sx":s.x(),"sy":s.y(),"type":"planet"})
            col=QColor(pl.get("color","#6C8CFF"))
            p.setPen(col); p.setFont(Theme.font(10,True))
            p.drawText(int(s.x()-20),int(s.y()-12),pl["name"])
            p.setBrush(col); p.setPen(Qt.NoPen); p.drawEllipse(s,4,4)

    def _ov_sun_moon(self,p,w,h):
        if not self._show_sun_moon: return
        # Sun
        if self._sun:
            s=self._hit_pt(self._sun["altitude"],self._sun["azimuth"],w,h)
            if s:
                self._hit_suns.append({**self._sun,"sx":s.x(),"sy":s.y(),"type":"sun","name":"太阳"})
                p.setPen(QPen(QColor(255,200,50),2)); p.setBrush(QBrush(QColor(255,200,50,60)))
                p.drawEllipse(s,10,10); p.setBrush(QColor(255,220,50)); p.drawEllipse(s,5,5)
        # Moon
        if self._moon:
            s=self._hit_pt(self._moon["altitude"],self._moon["azimuth"],w,h)
            if s:
                ph=self._moon.get("phase",{})
                self._hit_moons.append({**self._moon,"sx":s.x(),"sy":s.y(),"type":"moon","name":f"月亮({ph.get('name','')})"})
                p.setPen(Qt.NoPen); p.setBrush(QColor(180,190,210,80)); p.drawEllipse(s,8,8)
                p.drawEllipse(s,6,6)

    def _ov_sats(self,p,w,h):
        if not self._show_satellites: return
        for sat in self._satellites:
            s=self._hit_pt(sat["altitude"],sat["azimuth"],w,h)
            if not s or sat["altitude"]<-5: continue
            self._hit_sats.append({**sat,"sx":s.x(),"sy":s.y(),"type":"satellite","name":sat["name"]})
            col=QColor(sat.get("color","#FFFFFF"))
            p.setPen(Qt.NoPen); p.setBrush(col); p.drawEllipse(s,3,3)
            p.setPen(_c(sat.get("color","#FFFFFF"),180)); p.setFont(Theme.caption())
            p.drawText(int(s.x()-15),int(s.y()-6),sat["name"])

    def _ov_ac(self,p,w,h):
        if not config.is_pro or not self._aircraft: return
        for ac in self._aircraft:
            s=self._hit_pt(ac["altitude"],ac["azimuth"],w,h)
            if not s or ac["altitude"]<0: continue
            self._hit_ac.append({**ac,"sx":s.x(),"sy":s.y(),"type":"aircraft","name":ac["callsign"]})
            p.setPen(Qt.NoPen); p.setBrush(QColor(255,120,50)); p.drawEllipse(s,3,3)
            p.setPen(_c(Theme.WARNING,200)); p.setFont(Theme.caption())
            p.drawText(int(s.x()-15),int(s.y()-6),f"✈{ac['callsign']}")

    def _ov_dso(self,p,w,h):
        if not self._show_dso or not config.is_pro: return
        lst=self._approx_lst()
        for obj in self._dsos:
            if isinstance(obj,(list,tuple)): continue
            oid=obj.get("id",""); name=obj.get("name","")
            ra=obj.get("ra",0); dec=obj.get("dec",0)
            ha=lst-ra/15.0; ha=ha%24
            if ha>12: ha-=24
            ha_deg=ha*15
            dec_r=math.radians(dec); lat_r=math.radians(config.latitude); ha_r=math.radians(ha_deg)
            alt_dso=math.degrees(math.asin(math.sin(lat_r)*math.sin(dec_r)+math.cos(lat_r)*math.cos(dec_r)*math.cos(ha_r)))
            if alt_dso<=0: continue
            az=math.degrees(math.atan2(-math.sin(ha_r),math.tan(dec_r)*math.cos(lat_r)-math.sin(lat_r)*math.cos(ha_r)))
            s=self._hit_pt(alt_dso,az,w,h)
            if not s: continue
            self._hit_dsos_list.append({"name":f"{oid}({name})","type":"dso","sx":s.x(),"sy":s.y()})
            p.setPen(QPen(_c(Theme.DANGER,180),1.5)); p.setBrush(Qt.NoBrush); p.drawEllipse(s,5,5)
            p.setPen(_c(Theme.DANGER,100)); p.setFont(Theme.caption())
            p.drawText(int(s.x()+7),int(s.y()+3),f"{oid}")

    def _approx_lst(self):
        from app.api.astronomy_api import SkyCalculator
        from app.config import config
        dt = datetime.now()
        jd = SkyCalculator._julian_day(dt)
        # 防御：拒绝非有限 JD，避免后续乘除产生溢出/NaN
        if not isinstance(jd, (int, float)) or not math.isfinite(jd):
            return 0.0
        gst = 280.46061837 + 360.98564736629 * (jd - 2451545.0)
        gst = gst % 360
        lst = gst + config.longitude
        return (lst / 15) % 24

    def _ov_hover(self,p):
        if not self._hovered: return
        px,py=self._hovered.get("sx",0),self._hovered.get("sy",0)
        p.setPen(QPen(_c(Theme.ACCENT,120),1.5)); p.setBrush(Qt.NoBrush); p.drawEllipse(QPointF(px,py),HOVER_R,HOVER_R)

    def _ov_info(self,p,w,h):
        if not self._selected and not self._hovered: return
        obj=self._selected or self._hovered
        name=obj.get("name","?"); lines=[f"{name}"]
        lines.append(f"Alt {obj.get('altitude',0):.1f}°  Az {obj.get('azimuth',0):.1f}°")
        p.setFont(Theme.caption()); fm=QFontMetrics(p.font())
        lh=fm.height()+2; bw=max(fm.horizontalAdvance(l) for l in lines)+20; bh=len(lines)*lh+12
        bx=max(8, min(20, w-bw-10)); by=20
        p.setBrush(QBrush(QColor(11,14,26,220))); p.setPen(QPen(_c(Theme.DIVIDER,100),1))
        p.drawRoundedRect(QRectF(bx,by,bw,bh),6,6)
        p.setPen(_c(Theme.TEXT_PRIMARY,200))
        for i,ln in enumerate(lines): p.drawText(int(bx+10),int(by+12+i*lh),ln)

    def _ov_status(self,p,w,h):
        dc=self._device_config; now=datetime.now()
        txt=f"{dc['icon']}{dc['name']} | {config.city_name} {now.strftime('%H:%M:%S')} | {self._view_scale:.1f}x"
        p.setPen(QPen(_c(Theme.TEXT_MUTED,60),1)); p.setFont(Theme.caption()); p.drawText(16,h-12,txt)

    def _ov_camera_fov(self,p,w,h):
        fov=getattr(self,"_camera_fov",None)
        if not fov: return
        cx,cy=w/2,h/2
        R=min(w,h)*0.42*self._view_scale      # 近似：天顶(90°)→半径 R
        scale=R/90.0
        fw=fov.get("fov_h_deg",0)*scale; fh=fov.get("fov_v_deg",0)*scale
        if fw<=0 or fh<=0: return
        rect=QRectF(cx-fw/2,cy-fh/2,fw,fh)
        p.setPen(QPen(_c(Theme.ACCENT,200),1.5,Qt.PenStyle.DashLine))
        p.setBrush(QBrush(_c(Theme.ACCENT,24))); p.drawRect(rect)

    # ═══ Events ═══
    def wheelEvent(self,e):
        f=1.1 if e.angleDelta().y()>0 else 1/1.1
        self._view_scale=max(0.3,min(8,self._view_scale*f)); self.update()
        self._start_animation()

    def mousePressEvent(self,e):
        self._press=e.position(); self._pan_sx=self._rot_z; self._pan_sy=self._rot_x
        self._start_animation()

    def mouseMoveEvent(self,e):
        self._mouse_pos=e.position()
        if e.buttons()&Qt.LeftButton:
            dx=e.position().x()-self._press.x(); dy=e.position().y()-self._press.y()
            self._rot_z=self._pan_sx+dx*.3; self._rot_x=max(-90,min(90,self._pan_sy-dy*.3))
            self.update()
        else:
            pos=e.position(); hit=self._hit_test(pos)
            if hit!=self._hovered: self._hovered=hit; self.update()

    def mouseReleaseEvent(self,e):
        w,h=self.width(),self.height()
        if e.button()==Qt.LeftButton and self._press:
            pos=e.position(); hit=self._hit_test(pos)
            if hit: self._selected=hit if hit!=self._selected else None
            else: self._selected=None
            self.update()
        self._press=None
        self._stop_animation()

    def mouseDoubleClickEvent(self,e):
        pos=e.position(); hit=self._hit_test(pos)
        if hit:
            import webbrowser
            from app.api.info_links import get_info_url
            url = get_info_url(hit)
            if url:
                webbrowser.open(url)
        self._view_scale=1; self._rot_x=self._rot_z=0; self.refresh()

    def _hit_test(self,pos):
        best=None; best_d=HOVER_R*2
        for item in self._hit_suns+self._hit_moons+self._hit_sats+self._hit_ac+self._hit_planets+self._hit_stars+self._hit_dsos_list:
            d=(QPointF(item["sx"],item["sy"])-pos).manhattanLength()
            if d<best_d: best_d=d; best=item
        return best
