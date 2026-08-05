# -*- coding: utf-8 -*-
"""防回归：小行星/彗星详情面板必须有实质本地内容（轨道数据块），且维基候选标题规范化。

验证两件事：
1. get_body_wiki_query 对 "谷神星 1 Ceres" 等目录名能产出规范维基标题
   （"1 Ceres"/"Ceres"/"谷神星"），而不是把整串当标题导致全 404。
2. 即使没有维基数据，BodyDetailPanel 对小天体也始终渲染出轨道数据块
   （含 类型/分类/半长轴/偏心率/轨道周期/近日远日点/倾角/赤经赤纬），
   面板不为空 —— 对标航空器实时数据块的「永不空白」原则。
"""
import os
import sys

# 无头环境初始化
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api import wiki_api  # noqa: E402
from app.config import config  # noqa: E402
from app.widgets.body_detail_panel import BodyDetailPanel  # noqa: E402

app = QApplication.instance() or QApplication([])


def check_wiki_candidates():
    cases = {
        "谷神星 1 Ceres": [("1 Ceres", "en"), ("Ceres", "en"), ("谷神星", "zh")],
        "灶神星 4 Vesta": [("4 Vesta", "en"), ("Vesta", "en"), ("灶神星", "zh")],
        "C/2020 F3 (NEOWISE)": [("C/2020 F3", "en"), ("NEOWISE", "en")],
        "": [],
    }
    failures = []
    for name, expect in cases.items():
        obj = {"type": "asteroid", "name": name}
        got = wiki_api.get_body_wiki_query(obj)
        if got != expect:
            failures.append(f"[wiki] {name!r} 应得 {expect}，实际 {got}")
    return failures


def check_minor_block():
    # 近地小行星（q = a(1-e) < 1.3 应为 NEA 分类）
    near_earth = {
        "type": "asteroid", "name": "近地样本 99942 Apophis",
        "altitude": 30.0, "azimuth": 120.0, "ra": 5.1, "dec": -10.3,
        "mag": 19.0, "color": "#C9A66B", "distance_au": 0.9,
        "a": 0.922, "e": 0.191, "i": 2.0, "om": 204.0, "w": 126.0,
    }
    # 主带小行星
    main_belt = {
        "type": "asteroid", "name": "谷神星 1 Ceres",
        "altitude": 45.0, "azimuth": 200.0, "ra": 12.0, "dec": 10.0,
        "mag": 7.0, "color": "#C9A66B", "distance_au": 2.7,
        "a": 2.77, "e": 0.0797, "i": 10.6, "om": 80.2, "w": 73.3,
    }
    # 彗星
    comet = {
        "type": "comet", "name": "C/2020 F3 (NEOWISE)",
        "altitude": 20.0, "azimuth": 300.0, "ra": 3.5, "dec": 40.0,
        "mag": 1.0, "color": "#9FE0FF", "distance_au": 1.2,
        "a": 362.0, "e": 0.9992, "i": 128.9, "om": 61.0, "w": 37.0,
    }
    failures = []
    for label, body in (("近地", near_earth), ("主带", main_belt), ("彗星", comet)):
        panel = BodyDetailPanel(body)
        block = panel._build_minor_block()
        if block is None:
            failures.append(f"[{label}] 轨道数据块为 None（面板会空白）")
            continue
        # 把卡片里所有 QLabel 文本抓出来，断言关键字段都在
        texts = []

        def collect(w):
            from PySide6.QtWidgets import QLabel
            if isinstance(w, QLabel):
                texts.append(w.text())
            for c in w.children():
                collect(c)

        collect(block)
        joined = " | ".join(texts)
        must = ["类型", "半长轴 a", "偏心率 e", "轨道周期", "近日点 q", "远日点 Q",
                "轨道倾角", "赤经 RA", "赤纬 Dec", "分类"]
        missing = [m for m in must if m not in joined]
        if missing:
            failures.append(f"[{label}] 轨道数据块缺少字段 {missing}（抓到文本：{texts}）")
        # 近地小行星必须被识别为 NEA
        if label == "近地" and "近地小行星" not in joined:
            failures.append(f"[近地] 未识别为近地小行星（NEA），文本：{texts}")
        # 彗星类型标注正确
        if label == "彗星" and "彗星" not in joined:
            failures.append(f"[彗星] 类型未标注为彗星，文本：{texts}")
    return failures


if __name__ == "__main__":
    fails = []
    fails += check_wiki_candidates()
    fails += check_minor_block()
    if fails:
        print("FAIL")
        for f in fails:
            print(" -", f)
        sys.exit(1)
    print("PASS: 小行星/彗星详情面板本地轨道数据块 + 维基候选标题 均正确")
