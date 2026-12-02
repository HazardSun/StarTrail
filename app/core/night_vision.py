"""A reversible dim red display filter for the application's Qt windows."""
from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import QImage, qRgb
from PySide6.QtWidgets import QApplication, QGraphicsEffect, QWidget


class RedDisplayEffect(QGraphicsEffect):
    # Preserve luminance contrast while capping emitted red even on a white form.
    colors = [qRgb(i * 150 // 255, 0, 0) for i in range(256)]

    def draw(self, painter):
        origin = QPoint()
        source = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, origin,
                                   QGraphicsEffect.PixmapPadMode.NoPad)
        if source.isNull():
            return
        image = source.toImage()
        gray = image.convertToFormat(QImage.Format.Format_Grayscale8)
        gray.reinterpretAsFormat(QImage.Format.Format_Indexed8)
        gray.setColorTable(self.colors)
        if self.parent().testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground):
            gray.setAlphaChannel(image.convertToFormat(QImage.Format.Format_Alpha8))
        gray.setDevicePixelRatio(source.devicePixelRatio())
        painter.drawImage(origin, gray)


def _caption(widget, enabled):
    """Use Windows DWM caption colors when the window has native decorations."""
    if QApplication.platformName() != "windows" or widget.windowType() not in (
            Qt.WindowType.Window, Qt.WindowType.Dialog, Qt.WindowType.Tool):
        return
    if widget.windowFlags() & Qt.WindowType.FramelessWindowHint or not widget.windowHandle():
        return
    import ctypes
    try:
        setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
        hwnd = ctypes.c_void_p(int(widget.winId()))
        for attribute, tint in ((35, 14), (36, 150)):
            color = ctypes.c_uint32(tint if enabled else 0xFFFFFFFF)
            setter(hwnd, attribute, ctypes.byref(color), ctypes.sizeof(color))
    except (AttributeError, OSError):
        pass  # Older Windows builds do not implement custom caption colors.


class NightVision(QObject):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.enabled = False
        self._native_dialog_setting = None

    @classmethod
    def instance(cls):
        app = QApplication.instance()
        if not hasattr(app, "_startrail_night_vision"):
            app._startrail_night_vision = cls(app)
        return app._startrail_night_vision

    def set_enabled(self, enabled):
        if self.enabled == enabled:
            return
        self.enabled = enabled
        attr = Qt.ApplicationAttribute.AA_DontUseNativeDialogs
        if enabled:
            self._native_dialog_setting = self.app.testAttribute(attr)
            self.app.setAttribute(attr, True)
            self.app.installEventFilter(self)
        else:
            self.app.removeEventFilter(self)
            self.app.setAttribute(attr, self._native_dialog_setting)
        for window in self.app.topLevelWidgets():
            if not enabled or window.isVisible():
                self._apply(window)

    def _apply(self, window):
        effect = window.graphicsEffect()
        if self.enabled:
            if not isinstance(effect, RedDisplayEffect):
                window.setGraphicsEffect(RedDisplayEffect(window))
        elif isinstance(effect, RedDisplayEffect):
            window.setGraphicsEffect(None)
        _caption(window, self.enabled)

    def eventFilter(self, obj, event):
        if isinstance(obj, QWidget):
            if event.type() == QEvent.Type.Show and obj.isWindow():
                self._apply(obj)
            elif event.type() == QEvent.Type.ParentChange and not obj.isWindow():
                if isinstance(obj.graphicsEffect(), RedDisplayEffect):
                    obj.setGraphicsEffect(None)
        return False
