import tempfile
"""无头渲染天体详情面板，验证构造/布局/无黑框（不联网，fake 数据）。"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QPixmap

from app.api import wiki_api

# 用假数据替换联网，避免无头环境网络依赖
FAKE_OK = {
    "ok": True, "lang": "zh", "title": "木星",
    "description": "太阳系中体积最大的行星",
    "extract": "木星（Jupiter）是太阳系中体积和质量最大的行星，"
               "距离太阳第五远。它是一颗气态巨行星，主要由氢和氦组成，"
               "最著名的特征是大红斑——一个持续了数百年的巨型风暴。",
    "image_url": "https://example.com/fake.png", "page_url": "https://zh.wikipedia.org/wiki/木星",
}
FAKE_FAIL = {"ok": False, "reason": "not_found", "detail": "zh:木星"}

def _fake_summary(body):
    return FAKE_OK if body.get("_ok") else FAKE_FAIL

wiki_api.fetch_wiki_summary = _fake_summary
wiki_api.fetch_image_bytes = lambda url, timeout=20: None  # 走「暂无图片」分支

app = QApplication([])

from app.widgets.body_detail_panel import BodyDetailPanel

def render(body, path):
    dlg = BodyDetailPanel(body, parent=None)
    for _ in range(60):
        app.processEvents()
        time.sleep(0.03)
    pix = QPixmap(dlg.size())
    pix.fill()
    dlg.render(pix)
    pix.save(path)
    dlg.close()
    print("rendered", path, pix.width(), "x", pix.height())

render({"type": "planet", "name": "🪐 木星", "_ok": True,
        "altitude": 42.3, "azimuth": 188.5, "mag": -2.2}, os.path.join(tempfile.gettempdir(), "panel_success.png"))
render({"type": "dso", "name": "M1(Crab Nebula)", "_ok": False,
        "altitude": 30.1, "azimuth": 90.0}, os.path.join(tempfile.gettempdir(), "panel_fallback.png"))

print("DONE")
