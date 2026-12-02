import math
import os
import sys
from pathlib import Path

# 从 HYG v4.1 生成星迹专用的紧凑星表 hyg_stars.json
# 输出字段：n(名) ra dec mag spect ci con(星座) dist(ly) lum
# 只保留亮于 mag_limit_cutoff 的星，并按亮度分档，控制体积

# HYG 的 dist 字段单位是 **秒差距 (parsec)**，而 hyg_stars.json / 界面统一用光年。
# 必须在此转换：此前直接透传导致所有恒星距离偏小 3.26 倍
# （天狼星 2.64 ly、织女星 7.68 ly 而非 8.6 / 25 ly）。
PC_TO_LY = 3.26156

_SRC_CANDIDATES = [
    Path(os.environ.get("HYG_CSV", "")) if os.environ.get("HYG_CSV") else None,
    Path("C:/Users/sunxi/AppData/Local/Temp/hygdata_v41.csv"),
    Path("/tmp/HYG-Database-main/hyg/CURRENT/hygdata_v41.csv"),
]
SRC = next((p for p in _SRC_CANDIDATES if p and p.exists()), None)
OUT = str(Path(__file__).resolve().parents[1] / "data" / "hyg_stars.json")

CUTOFF = 10.0        # 亮于 10 等的才入库（肉眼+双筒基本覆盖；更暗的由设备过滤逻辑处理）
MAX_PER_FILE = 130000

# Star names indexed by the Hipparcos identifier, independent of HYG spelling.
# Source: Stellarium Chinese sky culture, revision 023040b5241badc9ea0b29428e3ef3f35d2fc65b.
# First name is displayed. Other attested names are indexed for search. See data/hyg_stars.json.LICENSE.txt.
HIP_NAMES = {
    677: ('壁宿二',),
    746: ('王良一',),
    1067: ('壁宿一',),
    2081: ('火鸟六',),
    2599: ('王良二',),
    3179: ('王良四',),
    3419: ('土司空',),
    3821: ('王良三',),
    4427: ('策',),
    5447: ('奎宿九',),
    6686: ('阁道三',),
    7588: ('水委一',),
    8832: ('娄宿二',),
    8903: ('娄宿一',),
    9640: ('天大将军一',),
    9884: ('娄宿三',),
    10826: ('刍藁增二',),
    11767: ('北极星', '勾陈一'),
    13847: ('天园六',),
    14879: ('天苑增三', '天苑增四', '天苑增十七'),
    17378: ('天苑三',),
    18543: ('天苑一',),
    21421: ('毕宿五',),
    23875: ('玉井三',),
    24436: ('参宿七',),
    24608: ('五车二',),
    25336: ('参宿五',),
    25606: ('厕二',),
    25930: ('参宿三',),
    25985: ('厕一',),
    26311: ('参宿二',),
    26366: ('觜宿三',),
    26727: ('参宿一',),
    27366: ('参宿六',),
    27989: ('参宿四',),
    30122: ('孙增一',),
    30277: ('孙增三', '孙增四'),
    30324: ('军市一',),
    30419: ('四渎四',),
    30438: ('老人星', '老人'),
    31681: ('井宿三',),
    32349: ('天狼星', '天狼'),
    33579: ('弧矢七',),
    34444: ('弧矢一',),
    35412: ('弧矢增七',),
    35904: ('弧矢二',),
    36850: ('北河二',),
    37279: ('南河三',),
    37826: ('北河三',),
    39429: ('弧矢增廿二',),
    39953: ('天社一',),
    41037: ('海石一',),
    42913: ('天社三',),
    43783: ('海石增二',),
    44816: ('天记',),
    45238: ('南船五',),
    45556: ('海石二',),
    45941: ('天社五',),
    46701: ('天社六',),
    49669: ('轩辕十四',),
    50583: ('轩辕十二',),
    52419: ('南船三',),
    53910: ('北斗二', '天璇'),
    54061: ('北斗一', '天枢'),
    54872: ('太微右垣五', '西上相'),
    57632: ('五帝座一',),
    57757: ('太微右垣一', '右执法'),
    58001: ('北斗三', '天玑'),
    59199: ('右辖',),
    59747: ('十字架四',),
    59774: ('北斗四', '天权'),
    59803: ('轸宿一',),
    60129: ('太微左垣一', '左执法'),
    60718: ('十字架二',),
    60965: ('轸宿三',),
    61084: ('十字架一',),
    61317: ('常陈四',),
    61359: ('轸宿四',),
    61932: ('库楼七',),
    61941: ('东上相', '太微左垣二'),
    62434: ('十字架三',),
    62572: ('北极五', '天枢', '纽星'),
    62956: ('北斗五', '玉衡'),
    63125: ('常陈一',),
    63608: ('东次将', '太微左垣四'),
    64241: ('太微左垣五', '东上将'),
    65378: ('北斗六', '开阳'),
    65474: ('角宿一',),
    65477: ('辅', '开阳增一'),
    66249: ('角宿二',),
    67301: ('北斗七', '摇光'),
    68002: ('库楼一',),
    68702: ('马腹一',),
    68933: ('库楼三',),
    69112: ('北极四', '后宫'),
    69673: ('大角星', '大角'),
    70692: ('北极三', '庶子'),
    71683: ('南门二',),
    72607: ('北极二', '帝'),
    72622: ('氐宿一',),
    74785: ('氐宿四',),
    75097: ('北极一', '太子'),
    76333: ('氐宿三',),
    77055: ('勾陈四',),
    77070: ('蜀', '天市右垣七'),
    78104: ('房宿二',),
    78265: ('房宿一',),
    78401: ('房宿三',),
    78820: ('房宿四',),
    79374: ('键闭',),
    79593: ('天市右垣九', '梁'),
    79882: ('天市右垣十', '楚'),
    80112: ('心宿一',),
    80473: ('心宿增四', '心宿增九'),
    80763: ('心宿二', '大火'),
    81266: ('心宿三',),
    82080: ('勾陈三',),
    82273: ('三角形三',),
    82396: ('尾宿二',),
    84345: ('帝座',),
    85670: ('天棓三',),
    85696: ('尾宿九',),
    85822: ('勾陈二',),
    85927: ('尾宿八',),
    86032: ('候',),
    86228: ('尾宿五',),
    86670: ('尾宿七',),
    86742: ('宗正一',),
    87833: ('天棓四',),
    88048: ('天市左垣九', '燕'),
    88635: ('箕宿一',),
    89931: ('箕宿二',),
    89937: ('御女四',),
    90185: ('箕宿三',),
    91262: ('织女星', '织女一', '织女'),
    92420: ('渐台二',),
    92855: ('斗宿四',),
    92946: ('天市左垣七', '徐'),
    93194: ('渐台三',),
    93506: ('斗宿六',),
    94376: ('天厨一',),
    95501: ('右旗三',),
    95947: ('辇道增七',),
    97165: ('天津二',),
    97278: ('河鼓三',),
    97365: ('左旗三',),
    97649: ('牛郎星', '河鼓二', '牛郎'),
    98036: ('河鼓一',),
    100453: ('天津一',),
    100751: ('孔雀十一',),
    101769: ('瓠瓜四',),
    101772: ('波斯二',),
    101958: ('瓠瓜一',),
    102098: ('天津四',),
    102488: ('天津九',),
    104987: ('虚宿二',),
    105199: ('天钩五',),
    106985: ('垒壁阵三',),
    107315: ('危宿三',),
    107556: ('垒壁阵四',),
    108661: ('天钱增一',),
    109074: ('危宿一',),
    109268: ('鹤一',),
    110991: ('造父一',),
    113368: ('北落师门',),
    113881: ('室宿二',),
    113963: ('室宿一',),
}

# 星座缩写 → 中文名（HYG 用 IAU 三字母缩写）
CON_CN = {
    "And": "仙女座", "Ant": "唧筒座", "Aps": "天燕座", "Aqr": "宝瓶座",
    "Aql": "天鹰座", "Ara": "天坛座", "Ari": "白羊座", "Aur": "御夫座",
    "Boo": "牧夫座", "Cae": "雕具座", "Cam": "鹿豹座", "Cnc": "巨蟹座",
    "CVn": "猎犬座", "CMa": "大犬座", "CMi": "小犬座", "Cap": "摩羯座",
    "Car": "船底座", "Cas": "仙后座", "Cen": "半人马座", "Cep": "仙王座",
    "Cet": "鲸鱼座", "Cha": "蝘蜓座", "Cir": "圆规座", "Col": "天鸽座",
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

# 颜色：由色指数 ci 反推（HYG ci = Johnson B-V）
def star_color(ci, mag):
    if ci is None or ci != ci:
        return "#FFFFFF"
    c = ci
    # O/B 蓝白 → M 红
    if c < -0.02:
        return "#A8C8FF"   # 蓝白
    if c < 0.15:
        return "#BFD4FF"   # 白
    if c < 0.40:
        return "#FFF3C4"   # 黄白
    if c < 0.60:
        return "#FFE9A8"   # 黄
    if c < 0.80:
        return "#FFC97A"   # 橙
    return "#FF9A7A"       # 红橙

def main():
    import csv, json, os
    rows = []
    with open(SRC, newline='', encoding='utf-8') as f:
        rd = csv.DictReader(f)
        seen_hip = set()
        for r in rd:
            try:
                mag = float(r["mag"]) if r["mag"] else None
            except ValueError:
                continue
            if mag is None or mag > CUTOFF:
                continue
            try:
                ra = float(r["ra"]) if r["ra"] else 0.0
                dec = float(r["dec"]) if r["dec"] else 0.0
            except ValueError:
                continue
            hip = r["hip"].strip()
            if hip and hip in seen_hip:
                continue
            if hip:
                seen_hip.add(hip)
            # 排除太阳（HYG id=0）
            if r["proper"] == "Sol":
                continue
            names = HIP_NAMES.get(int(hip), ()) if hip else ()
            if names:
                name = names[0]
            elif r["proper"]:
                name = r["proper"]
            elif r["bayer"] and r["con"]:
                name = f"{r['bayer']} {CON_CN.get(r['con'], r['con'])}"
            elif hip:
                name = f"HIP {hip}"
            else:
                name = f"HD {r['hd']}" if r["hd"] else "?"

            ci = None
            try:
                ci = float(r["ci"]) if r["ci"] else None
            except ValueError:
                pass
            dist = None
            try:
                dist = float(r["dist"]) if r["dist"] else None
            except ValueError:
                pass
            lum = None
            try:
                lum = float(r["lum"]) if r["lum"] else None
            except ValueError:
                pass

            # HYG dist >= 100000 pc 表示没有可靠视差，对应的绝对光度也不可靠。
            if dist is None or not 0 < dist < 100000:
                dist = lum = None

            rows.append({
                "n": name,
                **({"aliases": names[1:]} if len(names) > 1 else {}),
                "hip": int(hip) if hip else None,
                "hd": int(r["hd"]) if r["hd"] else None,
                "ra": round(ra * 15.0, 6),   # HYG ra 为小时 → 转度（与 DSO/星座口径统一）
                "dec": round(dec, 6),
                "m": round(mag, 3),
                "c": star_color(ci, mag),
                "s": (r["spect"] or "")[:12],
                "con": CON_CN.get(r["con"], r["con"] or ""),
                "d": round(dist * PC_TO_LY, 2) if dist else None,
                "l": round(lum, 4) if lum else None,
                "e": r["proper"] or "",   # 英文专名（维基查询用）
            })

    rows.sort(key=lambda x: (x["m"], x["n"]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))
    print(f"写入 {len(rows)} 颗 → {OUT}")
    print(f"文件大小: {os.path.getsize(OUT)/1048576:.2f} MB")
    named = sum(1 for r in rows if any('\u4e00' <= ch <= '\u9fff' for ch in r["n"]))
    print(f"其中中文名: {named}")
    cn = [r for r in rows if any('\u4e00' <= ch <= '\u9fff' for ch in r["n"])]
    print("最亮的 25 颗中文名星:")
    for r in cn[:25]:
        print(f"  {r['n']:12s} mag={r['m']:6.2f} {r['con']} {r['s']}")
    # 验证原有 24 颗亮星都在
    legacy = ["天狼星","老人星","大角星","织女星","五车二","参宿七","南河三","参宿四",
              "水委一","牛郎星","毕宿五","角宿一","心宿二","北河三","北落师门","天津四",
              "轩辕十四","土司空","马腹一","十字架二","尾宿八",
              "北斗一","北斗二","北斗三","北斗四","北斗五","北斗六","北斗七"]
    have = {r["n"] for r in rows}
    missing = [n for n in legacy if n not in have]
    print("原亮星缺失:", missing if missing else "无")

def build_display_index():
    import hashlib
    import json
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.api import astronomy_api as aa

    tiers = aa._derive_device_star_tiers()
    source = aa.DATA_DIR / aa.HYG_STARS_FILE
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    index = dict(source_sha256=digest, tiers=aa._display_tier_policy(), rows=tiers["大型望远镜"])
    (source.parent / "hyg_display.json").write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    if "--display-only" not in sys.argv:
        if SRC is None:
            sys.exit("找不到 HYG 源 CSV，请设 HYG_CSV 环境变量")
        print(f"源文件: {SRC}")
        main()
    build_display_index()
