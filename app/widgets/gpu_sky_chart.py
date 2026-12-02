"""OpenGL paint surface for the same projections and navigation as the raster chart."""
from PySide6.QtCore import Signal
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from app.core.shutdown import safe_single_shot
from app.widgets.star_chart import ProjectedSkyChart


class GpuSkyChart(ProjectedSkyChart, QOpenGLWidget):
    uses_gpu_dome = True
    gl_init_failed = Signal()

    def __init__(self, parent=None, scene=None):
        super().__init__(parent, scene)
        fmt = self.format()
        fmt.setSamples(2)
        self.setFormat(fmt)
        self._failed = False
        self.frameSwapped.connect(self.record_swap)

    def _fallback(self):
        if not self._failed:
            self._failed = True
            safe_single_shot(0, lambda: self.gl_init_failed.emit() if self.accepts_updates() else None)

    def initializeGL(self):
        # Software OpenGL adds a compositor round trip without accelerating painting.
        try:
            # GL_RENDERER belongs to this Qt context. Importing PyOpenGL here
            # would load the separate 3D renderer's bindings on the first paint.
            renderer = (self.context().functions().glGetString(0x1F01) or "").lower()
        except Exception:
            renderer = ""
        if not renderer or any(name in renderer for name in ("llvmpipe", "softpipe", "gdi generic",
                                                              "swiftshader", "software rasterizer")):
            self._fallback()

    def paintGL(self):
        if not self._failed:
            self._paint_chart(use_cache=False)
            self._frame_drawn = True

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isValid() and self.isVisible() and not self.size().isEmpty():
            window = self.window().windowHandle()
            if window is not None and window.isExposed():
                self._fallback()
