# -*- coding: utf-8 -*-
"""从 Stellarium skycultures（AGPL-3.0）的 western/index.json 生成星迹星座连线数据。

输出 data/constellations.json：
  { "<中文星座名>": [[ra1, dec1, ra2, dec2], ...], ... }
坐标为**度**（与 astronomy_api.CONSTELLATION_LINES 一致），由 HIP 编号经 HYG 星表转换。

数据来源与许可：
- 连线端点：Stellarium/stellarium-skycultures  western/index.json（HIP 编号），AGPL-3.0
- HIP → ra/dec：HYG v4.1（CC BY-SA-4.0）
注意：Stellarium skycultures 是 AGPL-3.0，与 MIT 的星迹混用时需遵守其条款；
本文件为构建期一次性转换的产物数据。若需完全避开 AGPL，可改用 MIT 许可的
d3-celestial 星座数据（同为 HIP 坐标系）。
"""
import json
import math
import sys
from pathlib import Path

INDEX = Path("C:/Users/sunxi/AppData/Local/Temp/skycultures/western/index.json")
HYG = Path("C:/Users/sunxi/AppData/Local/Temp/hygdata_v41.csv")
OUT = Path("data/constellations.json")

# IAU 88 星座三字母缩写 → 中文名
CON_CN = {
    "And": "仙女座", "Ant": "唧筒座", "Aps": "天燕座", "Aqr": "宝瓶座",
    "Aql": "天鹰座", "Ara": "天坛座", "Ari": "白羊座", "Aur": "御夫座",
    "Boo": "牧夫座", "Cae": "雕具座", "Cam": "鹿豹座", "Cnc": "巨蟹座",
    "CVn": "猎犬座", "CMa": "大犬座", "CMi": "小犬座", "Cap": "摩羯座",
    "Car": "船底座", "Cas": "仙后座", "Cen": "半人马座", "Cep": "仙王座",
    "Cet": "鲸鱼座", "Cha": "堰蜒座", "Cir": "圆规座", "Col": "天鸽座",
    "Com": "后发座", "CrA": "南冕座", "CrB": "北冕座", "Crv": "乌鸦座",
    "Crt": "巨爵座", "Cru": "南十字座", "Cyg": "天鹅座", "Del": "海豚座",
    "Dor": "剑鱼座", "Dra": "天龙座", "Equ": "小马座", "Eri": "波江座",
    "For": "天炉座", "Gem": "双子座", "Gru": "天鹤座", "Her": "武仙座",
    "Hor": "时钟座", "Hya": "长蛇座", "Hyi": "水蛇座", "Ind": "印第安座",
    "Lac": "蝎虎座", "Leo": "狮子座", "LMi": "小狮座", "Lep": "天兔座",
    "Lib": "天秤座", "Lup": "豺狼座", "Lyn": "天猫座", "Lyr": "天琴座",
    "Men": "山案座", "Mic": "显微镜座", "Mon": "麒麟座", "Mus": "苍蝇座",
    "Nor": "矩尺座", "Oct": "南极座", "Oph": "蛇夫座", "Ori": "猎户座",
    "Pav": "孔雀座", "Peg": "飞马座", "Per": "英仙座", "Phe": "凤凰座",
    "Pic": "绘架座", "Psc": "双鱼座", "PsA": "南鱼座", "Pup": "船尾座",
    "Pyx": "罗盘座", "Ret": "网罟座", "Sge": "天箭座", "Sgr": "人马座",
    "Sco": "天蝎座", "Scl": "玉夫座", "Sct": "盾牌座", "Ser": "巨蛇座",
    "Sex": "六分仪座", "Tau": "金牛座", "Tel": "望远镜座", "Tri": "三角座",
    "TrA": "南三角座", "Tuc": "杜鹃座", "UMa": "大熊座", "UMi": "小熊座",
    "Vel": "船帆座", "Vir": "室女座", "Vol": "飞鱼座", "Vul": "狐狸座",
}


def build_hip_map():
    """HIP 编号 → (ra_hours, dec_deg)。

    HYG v4.1 的 ra 列单位是**小时**（小时角度），dec 列是度。
    返回保持小时，由调用方决定是否转度——本脚本输出度（×15）。
    """
    out = {}
    import csv
    with open(HYG, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        for r in rd:
            hip = (r.get("hip") or "").strip()
            if not hip:
                continue
            try:
                out[int(hip)] = (float(r["ra"]), float(r["dec"]))
            except (TypeError, ValueError):
                continue
    return out


def main():
    if not INDEX.exists():
        sys.exit(f"找不到 {INDEX}\n请先从 github.com/Stellarium/stellarium-skycultures 下载解压到 /tmp")
    data = json.loads(INDEX.read_text(encoding="utf-8"))
    hip_map = build_hip_map()
    print(f"HIP 映射 {len(hip_map)} 颗")

    result = {}
    missing_hips = set()
    names = {abbr.casefold(): name for abbr, name in CON_CN.items()}
    for con in data.get("constellations", []):
        cid = con.get("id", "")           # 形如 "CON western Ori"
        abbr = cid.split()[-1] if cid else ""
        # western 的南三角座写作 Tra，IAU 缩写为 TrA。
        cn = names.get(abbr.casefold())
        if not cn:
            continue
        lines = []
        for seg in con.get("lines", []):
            # segments: [[hip1, hip2, ...], ...] 或 [[hip1, hip2], ...]
            for i in range(len(seg) - 1):
                h1, h2 = seg[i], seg[i + 1]
                if h1 not in hip_map or h2 not in hip_map:
                    missing_hips.update((h1, h2))
                    continue
                ra1_h, dec1 = hip_map[h1]
                ra2_h, dec2 = hip_map[h2]
                # HYG ra 为小时 → 转度，与 hyg_stars.json / CONSTELLATION_LINES 口径一致
                lines.append([round(ra1_h * 15.0, 5), round(dec1, 5),
                              round(ra2_h * 15.0, 5), round(dec2, 5)])
        if lines:
            result[cn] = lines

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    print(f"写入 {len(result)} 个星座 → {OUT}")
    print(f"文件大小: {OUT.stat().st_size/1024:.1f} KB")
    if missing_hips:
        print(f"未解析的 HIP 端点: {len(missing_hips)} 个（星等过暗未入 HYG 亮星表）")
    big = sorted(result.items(), key=lambda kv: -len(kv[1]))[:6]
    print("连线最多的星座:", ", ".join(f"{k}({len(v)}条)" for k, v in big))
    # 与原实现的 6 个星座比对
    legacy = ["猎户座", "大熊座", "天鹅座", "天琴座", "天蝎座", "狮子座"]
    print("原 6 星座是否保留:", {k: k in result for k in legacy})


main()
