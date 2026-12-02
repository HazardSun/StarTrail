"""今晚观星指南面板 — 稳健版。

设计原则：
- 零自定义 paintEvent（避免 GPU/GL 兼容性问题）
- 所有 objectName 唯一（避免 Qt CSS 级联冲突）
- 纯 QSS + 标准控件实现视觉效果
- 自适应宽度（200px~800px 均可读）
"""

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                               QFrame, QPushButton, QProgressBar)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont

from app.theme import Theme


# ── 辅助：创建带显式颜色的 QLabel ──

def _label(text, font=None, color_key=None, color_val=None, wrap=False):
    """创建 QLabel，颜色通过内联 style 显式指定（不依赖继承）。"""
    lbl = QLabel(text)
    if font:
        lbl.setFont(font)
    c = color_val or getattr(Theme, color_key, "#fff") if color_key else (color_val or "#ccc")
    # 同时设 foreground 和 background，防止被父级 QSS 覆盖
    lbl.setStyleSheet(f"color: {c}; background: transparent; border: none;")
    if wrap:
        lbl.setWordWrap(True)
    return lbl


class GuideCard(QFrame):
    """推荐目标卡片 — 左色条 + 名称/描述/详情/按钮。"""
    goto_signal = Signal(dict)

    def __init__(self, data, parent=None):
        super().__init__(parent)
        self._data = data
        self.setObjectName("sgGuideCard")   # 唯一名称，不冲突

        type_color = {
            "moon": Theme.STAR_GOLD,
            "planet": Theme.ACCENT,
            "star": Theme.STAR_WARM,
        }.get(data.get("type", ""), Theme.ACCENT)

        # 用 QSS border-left 实现彩色竖条（不用 paintEvent）
        r = Theme.CORNER_RADIUS_MD
        self.setStyleSheet(f"""
            QFrame#sgGuideCard {{
                background: {Theme.BG_CARD};
                border: 1px solid {Theme.CARD_BORDER};
                border-left: 3px solid {type_color};
                border-radius: {r}px;
            }}
            QFrame#sgGuideCard:hover {{
                border: 1px solid {Theme.CARD_BORDER_HOVER};
                border-left: 3px solid {type_color};
                background: {Theme.BG_ELEVATED};
            }}
        """)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 10, 8)
        layout.setSpacing(4)

        # ── 名称行 + 按钮（同行）──
        header = QHBoxLayout()
        header.setSpacing(8)
        name_lbl = _label(data.get("name", ""), font=Theme.h3(), color_key="TEXT_PRIMARY")
        header.addWidget(name_lbl)
        header.addStretch()

        btn = QPushButton("🔭 定位到星图")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda: self.goto_signal.emit(data))
        btn.setStyleSheet(f"""
            QPushButton {{
                color: {Theme.ACCENT};
                background: transparent;
                border: 1px solid {Theme.ACCENT_DIM};
                border-radius: 4px;
                padding: 4px 12px;
                font-size: 11px;
            }}
            QPushButton:hover {{
                background: {Theme.ACCENT_DIM};
            }}
            QPushButton:pressed {{
                background: {Theme.ACCENT};
                color: #ffffff;
            }}
        """)
        header.addWidget(btn)
        layout.addLayout(header)

        # ── 描述（允许换行）──
        desc = _label(data.get("description", ""), font=Theme.body(),
                      color_key="TEXT_SECONDARY", wrap=True)
        layout.addWidget(desc)

        # ── 详情 ──
        detail = _label(data.get("detail", ""), font=Theme.caption(),
                        color_key="TEXT_MUTED")
        layout.addWidget(detail)


class GuidePanel(QFrame):
    """今晚观星指南主面板。"""
    goto_signal = Signal(dict)

    def __init__(self, data, parent=None):
        super().__init__(parent)
        self.setObjectName("sgGuidePanel")   # 唯一名称，不与 CollapsibleCard 的 "card" 冲突

        r = Theme.CORNER_RADIUS_LG
        self.setStyleSheet(f"""
            QFrame#sgGuidePanel {{
                background: {Theme.BG_CARD};
                border: 1px solid {Theme.CARD_BORDER};
                border-radius: {r}px;
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 14, 12)
        layout.setSpacing(10)

        # ═══ 标题行 ═══
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(_label("🌟 今晚观星指南", font=Theme.h2(),
                                   color_val=Theme.STAR_GOLD))

        rating = data.get("rating", 3)
        known = data.get("score_known", True)
        rt_text = data.get("rating_text", "")
        if known:
            rt_text = f"{'★' * int(rating)}{'☆' * int(5 - rating)}  {rt_text}"
        rt_color = Theme.STAR_GOLD if rating >= 4 else (Theme.WARNING if rating >= 3 else Theme.TEXT_MUTED)
        title_row.addWidget(_label(rt_text, font=Theme.font(11, bold=True),
                                   color_val=rt_color))
        title_row.addStretch()
        layout.addLayout(title_row)

        if data.get("reference_time"):
            reference = "观测地参考时刻 " + data["reference_time"]
            if data.get("weather_source"):
                reference += " · " + data["weather_source"]
            layout.addWidget(_label(reference, font=Theme.caption(), color_key="TEXT_MUTED"))

        # ═══ 建议 ═══
        advice = _label(data.get("advice", ""), font=Theme.body(),
                        color_key="TEXT_SECONDARY", wrap=True)
        layout.addWidget(advice)

        # ═══ 观星指数（文字+进度条，不用自定义 paintEvent 的 Gauge）═══
        idx_value = data.get("stargazing_index", data.get("rating", 3) * 20)
        idx_row = QHBoxLayout()
        idx_row.setSpacing(10)

        # 分数大字
        idx_label = _label(str(idx_value) if known else "—", font=Theme.font(28, bold=True),
                           color_val=self._idx_color(idx_value) if known else Theme.TEXT_MUTED)
        idx_row.addWidget(idx_label)

        # 右侧：标签 + 进度条
        info_col = QVBoxLayout()
        info_col.setSpacing(2)
        info_col.addWidget(_label("观星指数", font=Theme.caption(), color_key="TEXT_MUTED"))

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(int(idx_value))
        bar.setFixedHeight(6)
        bar.setTextVisible(False)
        bar.setStyleSheet(f"""
            QProgressBar {{
                background: {Theme.BG_ELEVATED};
                border: none;
                border-radius: 3px;
            }}
            QProgressBar::chunk {{
                background: {self._idx_color(idx_value)};
                border-radius: 3px;
            }}
        """)
        info_col.addWidget(bar)
        bar.setVisible(known)
        idx_row.addLayout(info_col)
        idx_row.addStretch()
        layout.addLayout(idx_row)

        # ═══ 气象指标（紧凑行）═══
        conditions = data.get("conditions", {})
        for icon, label, info_dict, color in [
            ("☁️", "云量", conditions.get("cloud", {}), Theme.INFO),
            ("👁️", "视宁度", conditions.get("seeing", {}), Theme.SUCCESS),
            ("🔭", "透明度", conditions.get("transparency", {}), Theme.ACCENT_PURPLE),
        ]:
            row = QHBoxLayout()
            row.setSpacing(6)
            row.setContentsMargins(4, 2, 4, 2)
            row.addWidget(_label(icon, color_val=color))
            row.addWidget(_label(label, font=Theme.caption(), color_key="TEXT_MUTED"))
            row.addWidget(_label(info_dict.get("value", "--"),
                                font=Theme.font(12, bold=True), color_key="TEXT_PRIMARY"))
            det = info_dict.get("detail", "")
            if det:
                row.addWidget(_label(det, font=Theme.caption(), color_key="TEXT_SECONDARY"))
            row.addStretch()
            layout.addLayout(row)

        # ═══ 分割线 ═══
        div = QFrame()
        div.setFixedHeight(1)
        div.setStyleSheet(f"background: {Theme.DIVIDER}; border: none;")
        layout.addWidget(div)

        self._goto_message = _label("", font=Theme.caption(), color_key="TEXT_MUTED", wrap=True)
        self._goto_message.hide()
        layout.addWidget(self._goto_message)

        # ═══ 目标卡片列表 ═══
        for t in data.get("targets", []):
            card = GuideCard(t)
            card.goto_signal.connect(lambda d: self.goto_signal.emit(d))
            layout.addWidget(card)

        if not data.get("targets"):
            layout.addWidget(_label("暂无推荐目标", font=Theme.body(),
                                   color_key="TEXT_MUTED"),
                            alignment=Qt.AlignmentFlag.AlignCenter)

    def set_goto_message(self, message):
        self._goto_message.setText(message)
        self._goto_message.setVisible(bool(message))

    @staticmethod
    def _idx_color(v):
        if v >= 75:
            return Theme.SG_EXCELLENT
        elif v >= 50:
            return Theme.SG_GOOD
        elif v >= 25:
            return Theme.WARNING
        return Theme.DANGER
