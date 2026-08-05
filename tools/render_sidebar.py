import tempfile
import os, sys
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QLabel,
                               QFrame, QScrollArea)
from PySide6.QtCore import Qt

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.theme import Theme
from app.widgets.collapsible_card import CollapsibleCard
from app.widgets.guide_card import GuidePanel

sample = {
    "rating": 2,
    "rating_text": "较差",
    "advice": "今晚阴云密布，大气透明度与视宁度均不佳，不太适合观测。建议改日再观测。",
    "stargazing_index": 20,
    "conditions": {
        "cloud": {"value": "100%", "detail": "阴天"},
        "seeing": {"value": "2.1\"", "detail": "一般"},
        "transparency": {"value": "0.6", "detail": "一般"},
    },
    "targets": [
        {"name": "木星", "description": "今晚木星在北方天空温暖金黄，它是众神之王，是夜空中最亮的行星之一。", "detail": "星等 -2.5，适合小型望远镜观测", "type": "planet"},
        {"name": "火星", "description": "今晚火星在北方天空微微发红，是战神的象征，肉眼可见但偏暗。", "detail": "星等 -1.5，适合小型望远镜观测", "type": "planet"},
        {"name": "天狼星", "description": "今晚天狼星在南方高空闪耀，是大犬座的主星，也是全天最亮的恒星。", "detail": "星等 -1.5，即使在城市中也能看到", "type": "star"},
    ],
}

def build_sidebar(width, with_scroll=True):
    sidebar = QWidget()
    sidebar.setFixedWidth(width)
    sidebar.setStyleSheet(f"background: {Theme.BG_SIDEBAR}; border-right: 1px solid {Theme.DIVIDER};")
    layout = QVBoxLayout(sidebar)
    layout.setContentsMargins(12, 14, 12, 16)
    layout.setSpacing(2)

    logo = QLabel("✨ 星迹")
    logo.setFont(Theme.font(18, bold=True))
    logo.setStyleSheet(f"color: {Theme.TEXT_PRIMARY}; padding: 0 10px 8px;")
    layout.addWidget(logo)

    mode = QLabel("🔰 新手模式 ▾")
    mode.setStyleSheet(f"color:{Theme.TEXT_SECONDARY}; padding: 4px 10px; background:{Theme.BG_CARD}; border-radius:6px;")
    layout.addWidget(mode)
    layout.addSpacing(6)

    for t in ("🌌 星图", "📅 天象日历", "⚙️ 设置"):
        b = QLabel(t)
        b.setStyleSheet(f"color:{Theme.TEXT_SECONDARY}; padding: 6px 10px;")
        layout.addWidget(b)

    div = QFrame()
    div.setFixedHeight(1)
    div.setStyleSheet(f"background: {Theme.DIVIDER}; margin: 6px 8px 0;")
    layout.addWidget(div)

    panel = QWidget()
    pl = QVBoxLayout(panel)
    pl.setContentsMargins(4, 6, 4, 4)
    pl.setSpacing(6)

    guide_card = CollapsibleCard("🌟 今晚观星指南")
    guide = GuidePanel(sample)
    guide_card.content_layout().addWidget(guide)
    pl.addWidget(guide_card)

    if with_scroll:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(Theme.scroll_style())
        scroll.setWidget(panel)
        layout.addWidget(scroll, 1)
    else:
        layout.addWidget(panel, 1)

    version = QLabel("v1.2.0")
    version.setStyleSheet(f"color: {Theme.TEXT_MUTED}; padding: 8px;")
    version.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(version)
    return sidebar

app = QApplication(sys.argv)
for w in (240, 300):
    sb = build_sidebar(w, with_scroll=True)
    sb.resize(w, 1200)
    sb.show()
    QApplication.processEvents()
    pix = sb.grab()
    path = os.path.join(tempfile.gettempdir(), f"sidebar_guide_{w}.png")
    pix.save(path)
    print("saved", path, pix.width(), "x", pix.height())
print("DONE")
