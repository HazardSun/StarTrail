import tempfile
"""Render guide panel exactly as nested in real app: CollapsibleCard > GuidePanel > GuideCards."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QScrollArea
from PySide6.QtCore import Qt

from app.widgets.collapsible_card import CollapsibleCard
from app.widgets.guide_card import GuidePanel

SAMPLE = {
    "rating": 2,
    "rating_text": "不太理想",
    "advice": "天气不佳，建议改日再观测。",
    "stargazing_index": 25,
    "conditions": {
        "cloud": {"value": "100%", "detail": "阴天"},
        "seeing": {"value": '1.96"', "detail": "一般"},
        "transparency": {"value": "0.7", "detail": "一般"},
    },
    "targets": [
        {"name": "木星", "description": "今晚木星在北方天空温暖金黄，它是众神之王。", "detail": "星等 -2.5，适合小型望远镜观测", "type": "planet"},
        {"name": "火星", "description": "今晚火星在北方天空微微发红，它是战神的象征。", "detail": "星等 -1.5，适合小型望远镜观测", "type": "planet"},
        {"name": "天狼星", "description": "今晚天狼星在南方高空闪耀，大犬座的主星。", "detail": "星等 -1.5，即使在城市中也能看到", "type": "star"},
    ],
}

def render(width, label):
    app = QApplication.instance() or QApplication(sys.argv)

    # Simulate real nesting: QScrollArea > QWidget > CollapsibleCard > GuidePanel
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setStyleSheet("background: transparent; border: none;")

    container = QWidget()
    container.setStyleSheet("background: transparent;")
    cl = QVBoxLayout(container)
    cl.setContentsMargins(4, 6, 4, 4)
    cl.setSpacing(6)

    card = CollapsibleCard("🌟 今晚观星指南")
    panel = GuidePanel(SAMPLE)
    panel.goto_signal.connect(lambda d: None)
    card.content_layout().addWidget(panel)

    cl.addWidget(card)
    scroll.setWidget(container)
    scroll.setFixedWidth(width)
    scroll.setFixedHeight(900)

    scroll.show()
    app.processEvents()

    # Grab the full scroll area
    pix = scroll.grab()
    out = os.path.join(tempfile.gettempdir(), f"guide_real_{label}.png")
    pix.save(out)

    # Also grab just the card for detail
    pix2 = card.grab()
    out2 = os.path.join(tempfile.gettempdir(), f"guide_card_{label}.png")
    pix2.save(out2)

    print(f"[{label}] w={width} -> {out} ({pix.width()}x{pix.height()}) | card={out2} ({pix2.width()}x{pix2.height()})")

    # Debug: print sizes of key widgets
    print(f"  card size: {card.size().width()}x{card.size().height()}")
    print(f"  panel size: {panel.size().width()}x{panel.size().height()}")
    print(f"  gauge size: {panel.gauge.size().width()}x{panel.gauge.size().height()}")
    for i in range(panel.layout().count()):
        item = panel.layout().itemAt(i)
        w = item.widget()
        if w:
            vis = "VISIBLE" if w.isVisible() else "HIDDEN"
            sz = w.size()
            sh = w.sizeHint()
            print(f"  panel.child[{i}] {w.__class__.__name__} {vis} size={sz.width()}x{sz.height()} hint={sh.width()}x{sh.height()}")

app = QApplication(sys.argv)
for w, lbl in [(228, "228"), (240, "240"), (260, "260")]:
    render(w, lbl)
print("DONE")
