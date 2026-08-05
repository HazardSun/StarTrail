"""实时端到端验证 fetch_wiki_summary 对「此前空白」星体的命中情况（需联网）。

覆盖：DSO 编号规范化(M031/NGC0292/IC4592)、新增恒星映射、天琴增一搜索兜底。
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api import wiki_api as w

# 模拟真实双击传入的 hit 字典（name 含 emoji 前缀，与星图一致）
CASES = [
    ("DSO·M31",      {"type": "dso", "name": "M031(M031)"}),
    ("DSO·NGC292",   {"type": "dso", "name": "NGC0292(NGC0292)"}),
    ("DSO·IC4592",   {"type": "dso", "name": "IC4592(IC4592)"}),
    ("恒星·老人星",   {"type": "star", "name": "⭐ 老人星"}),
    ("恒星·北斗一",   {"type": "star", "name": "⭐ 北斗一"}),
    ("恒星·十字架二", {"type": "star", "name": "⭐ 十字架二"}),
    ("恒星·天琴增一", {"type": "star", "name": "⭐ 天琴增一"}),  # 应触发搜索兜底
    ("行星·木星",     {"type": "planet", "name": "🪐 木星"}),
    ("卫星·ISS",      {"type": "satellite", "name": "国际空间站"}),
]

all_ok = True
for label, body in CASES:
    res = w.fetch_wiki_summary(body)
    if res.get("ok"):
        ext = res.get("extract", "")[:48].replace("\n", " ")
        img = "有图" if res.get("image_url") else "无图"
        print(f"[命中] {label:12} {res['lang']}:{res['title']!r} | {img} | {ext}")
    else:
        all_ok = False
        print(f"[空白] {label:12} reason={res.get('reason')} tried={res.get('detail','')[:80]}")

print("\n全部命中 ✅" if all_ok else "\n仍有空白 ⚠️")
