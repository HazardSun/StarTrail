import tempfile
"""Headless render of the stargazing guide to PNG so we can SEE the layout."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout
from PySide6.QtCore import Qt

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.widgets.collapsible_card import CollapsibleCard
from app.widgets.guide_card import GuidePanel

SAMPLE = {
    "rating": 2,
    "rating_text": "较差",
    "advice": "天气不佳，建议改日再观测。",
    "stargazing_index": 25,
    "conditions": {
        "cloud": {"value": "100%", "detail": "阴天"},
        "seeing": {"value": '1.99"', "detail": "一般"},
        "transparency": {"value": "0.6", "detail": "一般"},
    },
    "targets": [
        {"name": "木星", "description": "今晚木星在北方天空温暖金黄，它是众神之王。", "detail": "星等 -2.5，适合小型望远镜观测", "type": "planet"},
        {"name": "火星", "description": "今晚火星在北方天空微微发红，它是战神的象征。", "detail": "星等 -1.5，适合小型望远镜观测", "type": "planet"},
        {"name": "天狼星", "description": "今晚天狼星在南方高空闪耀，大犬座的主星，是夜空中最亮的恒星。", "detail": "星等 -1.5，即使在城市中也能看到", "type": "star"},
    ],
}

def render(width):
    app = QApplication.instance() or QApplication(sys.argv)
    win = QWidget()
    lay = QVBoxLayout(win)
    lay.setContentsMargins(0, 0, 0, 0)
    card = CollapsibleCard("🌟 今晚观星指南")
    panel = GuidePanel(SAMPLE)
    panel.goto_signal.connect(lambda d: None)
    card.content_layout().addWidget(panel)
    card.setFixedWidth(width)
    lay.addWidget(card)
    win.resize(width, 800)
    win.show()
    app.processEvents()
    pix = card.grab()
    out = os.path.join(tempfile.gettempdir(), f"guide_render_{width}.png")
    pix.save(out)
    print(f"width={width} -> saved {out}  ({pix.width()}x{pix.height()})")

app = QApplication(sys.argv)
for w in (228, 240, 260):
    render(w)
print("DONE")
