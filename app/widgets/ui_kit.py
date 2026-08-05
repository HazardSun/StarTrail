"""可复用的轻量 UI 组件（深空紫蓝玻璃态风格）。

提供统一的评分条、状态胶囊、分段控件等，保证全局视觉一致、
层级清晰，并自带正确的自适应宽度。
"""

from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QGridLayout,
                               QLabel, QFrame, QPushButton, QButtonGroup)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor

from app.theme import Theme


class MetricBar(QWidget):
    """0-100 的横向评分条，圆角胶囊形，自动随父容器宽度缩放。"""

    def __init__(self, value: int = 0, color: str = None, height: int = 6, parent=None):
        super().__init__(parent)
        self._value = max(0, min(100, int(value)))
        self._color = color or Theme.ACCENT
        self._height = max(4, height)
        self._build()

    def _build(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.bg = QFrame()
        self.bg.setFixedHeight(self._height)
        r = self._height // 2
        self.bg.setStyleSheet(
            f"background: rgba(255,255,255,0.06); border-radius: {r}px;"
        )
        self.fill = QFrame(self.bg)
        self.fill.setFixedHeight(self._height)
        self.fill.setFixedWidth(0)
        self._paint_fill()
        layout.addWidget(self.bg, 1)

    def _paint_fill(self):
        r = self._height // 2
        self.fill.setStyleSheet(
            f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0,"
            f"stop:0 {self._color}, stop:1 {Theme._lighten(self._color, 20)});"
            f"border-radius: {r}px;"
        )

    def setValue(self, value: int):
        self._value = max(0, min(100, int(value)))
        self._apply_width()

    def setColor(self, color: str):
        self._color = color
        self._paint_fill()

    def value(self) -> int:
        return self._value

    def _apply_width(self):
        # 控件尚未布局时 width() 为 0，此时不能写死 0 宽度——
        # 否则 setValue 在 show 之前调用会导致进度条永远空白。
        # 真实宽度会在 showEvent / resizeEvent 时补偿。
        w = self.bg.width()
        if w > 0:
            self.fill.setFixedWidth(int(w * self._value / 100.0))

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_width()


class StatusPill(QFrame):
    """圆角状态药丸标签（半透明底 + 彩色边框 + 彩色字）。"""

    def __init__(self, text: str = "", color: str = None, parent=None):
        super().__init__(parent)
        self.setObjectName("pill")
        self._color = color or Theme.ACCENT
        self._label = QLabel(text)
        self._label.setFont(Theme.caption())
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        layout.setSpacing(4)
        layout.addStretch()
        layout.addWidget(self._label)
        layout.addStretch()
        self._apply()

    def _apply(self):
        c = self._color
        # 颜色可能是 "#rrggbb" / "red" / "rgba(...)"，统一交给 QColor 解析，
        # 避免直接 int(h[0:2],16) 在非 hex 输入上抛 ValueError。
        qc = Theme.qcolor(c) if hasattr(Theme, "qcolor") else QColor(c)
        if not qc.isValid():
            qc = QColor(Theme.ACCENT)
        cr, cg, cb = qc.red(), qc.green(), qc.blue()
        c = qc.name()
        self.setStyleSheet(
            f"QFrame#pill {{"
            f"  background: rgba(255,255,255,0.03);"
            f"  border: 1px solid rgba({cr},{cg},{cb},0.20);"
            f"  border-radius: 12px;"
            f"}}"
        )
        self._label.setStyleSheet(f"color: {c}; background: transparent;")

    def setText(self, text: str):
        self._label.setText(text)

    def setColor(self, color: str):
        self._color = color
        self._apply()


class SegmentedControl(QFrame):
    """分段选择器（如 新手/专业 切换），玻璃态卡片风格。"""

    currentChanged = Signal(str)

    def __init__(self, options, parent=None, columns: int = 0):
        """columns=0 时全部排成一行；>0 时按指定列数换行排布。

        选项较多（如 4 个）而容器较窄时，单行会把每个按钮压到 70px 以下，
        标题文字被裁切；此时传 columns=2 分两行更稳。
        """
        super().__init__(parent)
        self.setObjectName("segmented")
        self._options = options  # list of (key, title, desc)
        self._buttons = {}
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.idClicked.connect(self._on_click)
        self.setStyleSheet("QFrame#segmented { background: transparent; border: none; }")

        if columns and columns > 0:
            layout = QGridLayout(self)
            layout.setContentsMargins(4, 4, 4, 4)
            layout.setHorizontalSpacing(8)
            layout.setVerticalSpacing(8)
            for c in range(columns):
                layout.setColumnStretch(c, 1)
        else:
            layout = QHBoxLayout(self)
            layout.setContentsMargins(4, 4, 4, 4)
            layout.setSpacing(8)

        for idx, (key, title, desc) in enumerate(options):
            btn = self._make_button(key, title, desc)
            self._group.addButton(btn, idx)
            if columns and columns > 0:
                layout.addWidget(btn, idx // columns, idx % columns)
            else:
                layout.addWidget(btn, 1)
            self._buttons[key] = btn

    def _make_button(self, key, title, desc):
        btn = QPushButton()
        btn.setObjectName("segBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setText("")
        # 必须 checkable，否则 QButtonGroup 的互斥与 setChecked 全部失效
        btn.setCheckable(True)
        btn.setMinimumHeight(64)
        fl = QVBoxLayout(btn)
        fl.setContentsMargins(16, 12, 16, 12)
        fl.setSpacing(4)
        tl = QLabel(title)
        tl.setFont(Theme.h3())
        tl.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; background: transparent;")
        dl = QLabel(desc)
        dl.setFont(Theme.caption())
        dl.setWordWrap(True)
        dl.setStyleSheet(f"color: {Theme.TEXT_MUTED}; background: transparent;")
        fl.addWidget(tl)
        fl.addWidget(dl)
        # QPushButton 的 minimumSizeHint 只按自身 text 计算，不会考虑内嵌布局，
        # 描述文字含换行时固定 64px 会把第二行裁掉，这里按内容需要抬高下限。
        btn.setMinimumHeight(max(64, fl.sizeHint().height()))
        btn._key = key
        # 直接保存标签引用，避免后续用 layout().itemAt(n).widget()
        # 硬编码布局位置（布局一变即返回 None → AttributeError）
        btn._title_label = tl
        btn._desc_label = dl
        return btn

    def _on_click(self, idx):
        if idx < 0 or idx >= len(self._options):
            return
        key = self._options[idx][0]
        self.set_current(key, emit=True)

    def set_current(self, key, emit: bool = False):
        """切换选中项。程序化调用默认不发信号，避免回调循环；
        需要通知外部时显式传 emit=True。"""
        if key not in self._buttons:
            # 传入未知 key（如配置文件里的历史值）时回落到第一项，
            # 避免所有分段都失去选中样式。
            if not self._options:
                return
            key = self._options[0][0]
        for k, btn in self._buttons.items():
            active = (k == key)
            if active:
                btn.setStyleSheet(
                    f"QPushButton#segBtn {{"
                    f"  background: {Theme.BG_ELEVATED};"
                    f"  border: 1.5px solid {Theme.ACCENT};"
                    f"  border-radius: 12px;"
                    f"}}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton#segBtn {{"
                    f"  background: transparent;"
                    f"  border: 1px solid {Theme.DIVIDER};"
                    f"  border-radius: 12px;"
                    f"}}"
                )
            tl = getattr(btn, "_title_label", None)
            dl = getattr(btn, "_desc_label", None)
            if tl is not None:
                tl.setStyleSheet(
                    f"color: {Theme.TEXT_HEADING if active else Theme.TEXT_SECONDARY}; "
                    f"background: transparent;"
                )
            if dl is not None:
                dl.setStyleSheet(
                    f"color: {Theme.TEXT_SECONDARY if active else Theme.TEXT_MUTED}; "
                    f"background: transparent;"
                )
        self._current = key
        for k, btn in self._buttons.items():
            btn.setChecked(k == key)
        if emit:
            self.currentChanged.emit(key)

    def current(self):
        return getattr(self, "_current", None)


# ── 工具函数 ───────────────────────────────

def _lighten(hex_color: str, amount: int = 20) -> str:
    """将 hex 颜色提亮 amount (0-255)。"""
    from PySide6.QtGui import QColor
    c = QColor(hex_color)
    r = min(255, c.red() + amount)
    g = min(255, c.green() + amount)
    b = min(255, c.blue() + amount)
    return f"rgb({r},{g},{b})"


# 挂到 Theme 上方便全局使用
Theme._lighten = staticmethod(_lighten)
