"""无头校验：DSO 按观测设备星等上限的可见数量差异（直接读 JSON，避免依赖链）。"""
import json, os

base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cat = json.loads(open(os.path.join(base, "data", "dso_catalog.json"), encoding="utf-8").read())
print(f"DSO 目录总数: {len(cat)}")

devices = [("肉眼", 5.5), ("双筒望远镜", 9.0), ("小型望远镜", 12.0), ("大型望远镜", 99.0), ("相机", 99.0)]
DSO_MAX_MAG = 99

def cat_of(t):
    for kw in ("发射", "反射", "行星状", "暗星云", "超新星"):
        if kw in t: return "星云"
    for kw in ("疏散星团", "球状星团"):
        if kw in t: return "星团"
    for kw in ("旋涡", "椭圆", "棒旋", "透镜", "星暴", "塞弗特"):
        if kw in t: return "星系"
    return "其他"

print("\n=== 各设备可见 DSO（cutoff = min(device, dso_max_mag=99)）===")
for name, lim in devices:
    cutoff = min(lim, DSO_MAX_MAG)
    vis = [o for o in cat if o.get("mag", 99) <= cutoff]
    by = {}
    for o in vis:
        c = cat_of(o.get("type", "")); by[c] = by.get(c, 0) + 1
    print(f"{name:8s} (≤{cutoff:5.1f}): {len(vis):3d} 个  {by}")

print("\n=== 肉眼可见(≤5.5)的著名目标 ===")
for o in sorted([o for o in cat if o.get("mag", 99) <= 5.5], key=lambda x: x.get("mag", 99)):
    print(f"  {o.get('id',''):6s} {o.get('name',''):12s} mag={o.get('mag'):.1f} {o.get('type','')}")

# 亮度归一化检查（cutoff 5.5 vs 12）
print("\n=== 亮度归一化 b=(cutoff-mag)/6 示例 ===")
for name, lim in [("肉眼", 5.5), ("小型望远镜", 12.0)]:
    print(f"  {name}: 取目录中最亮/最暗各一例")
    for o in sorted(cat, key=lambda x: x.get("mag", 99))[:1] + sorted(cat, key=lambda x: -x.get("mag", 99))[:1]:
        mag = o.get("mag", 99)
        b = max(0.0, min(1.0, (lim - mag) / 6.0))
        print(f"    {o.get('id',''):6s} mag={mag:.1f} -> b={b:.2f}")
