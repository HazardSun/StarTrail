import os
import sys
import csv
import json
from itertools import chain
from pathlib import Path

# 中文名/简介数据独立放置，便于维护与复用
sys_path = str(Path(__file__).parent)
if sys_path not in sys.path:
    sys.path.insert(0, sys_path)
from dso_cn_data import MESSIER_INFO, CALDWELL_CN, NEBULA_CN, CLUSTER_CN

# OpenNGC, CC BY-SA 4.0. The distributed catalog uses database_files from
# https://github.com/mattiaverga/OpenNGC/tree/4e2398a263de663d83f7b86be80c368c34335764
# Point OPENNGC_DIR at that directory to reproduce it offline.
SOURCE_DIR = Path(os.environ.get("OPENNGC_DIR", Path(__file__).parent))
OUT = Path(__file__).resolve().parents[1] / "data" / "dso_catalog.json"

# OpenNGC 类型码 → 星迹分类（决定星图颜色：nebula/cluster/galaxy/other）
# 同时给出中文类型名，供详情面板展示
TYPE_MAP = {
    "G": ("galaxy", "星系"), "GTrpl": ("galaxy", "三重星系"),
    "GPair": ("other", "星系对"), "GGroup": ("other", "星系群"), "GCl": ("cluster", "球状星团"),
    "PN": ("nebula", "行星状星云"), "Neb": ("nebula", "星云"), "EmN": ("nebula", "发射星云"),
    "RfN": ("nebula", "反射星云"), "HII": ("nebula", "电离氢区"),
    "Cl+N": ("nebula", "星团+星云"), "SNR": ("nebula", "超新星遗迹"),
    "OCl": ("cluster", "疏散星团"),
    "*": ("other", "恒星"), "*Ass": ("other", "星协"),
    "Dup": ("other", "重复条目"), "NonEx": ("other", "不存在"),
    "Other": ("other", "其他"), "**": ("other", "未确认"),
}

# 星座缩写 → 中文名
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

# 银河系内天体无法用红移测距（z=0 或负），这里内置常见目标的光年距离。
# 数据来源：公开天文数据库（ SIMBAD / NASA ），取整到百光年级。
GALACTIC_DISTANCES_LY = {
    "M031": 2500000, "M033": 2700000, "M110": 2680000, "M032": 2490000,
    "M042": 1344, "M043": 1344, "M078": 1600, "M045": 444, "M044": 577,
    "M001": 6500, "M008": 4100, "M016": 7000, "M017": 5500, "M020": 5200,
    "M027": 1227, "M057": 2283, "M076": 3400, "M097": 2599,
    "M006": 1590, "M007": 980, "M011": 6120, "M023": 2050, "M025": 2000,
    "M026": 5000, "M029": 4000, "M034": 1500, "M035": 2800, "M036": 4100,
    "M037": 4500, "M038": 4200, "M039": 1010, "M041": 2300,
    "M046": 5400, "M047": 1600, "M048": 1500, "M050": 3200, "M052": 5000,
    "M067": 2700, "M093": 3400, "M103": 10000,
    "M002": 55000, "M003": 33900, "M004": 7200, "M005": 24500, "M009": 26000,
    "M010": 14300, "M012": 18100, "M013": 22200, "M014": 30300, "M015": 33600,
    "M019": 28800, "M022": 10600, "M028": 18300, "M030": 26300, "M053": 58000,
    "M054": 87400, "M055": 17600, "M056": 32900, "M068": 33200, "M069": 29700,
    "M070": 33400, "M071": 13000, "M072": 55400, "M075": 67500, "M079": 41000,
    "M080": 32600, "M092": 26700, "M107": 20900,
    # 本星系群成员不能用红移测距（SMC 红移会算出 680 万光年，实际约 20 万光年）。
    "NGC0292": 200000, "NGC3372": 7600, "NGC6231": 5900,
    "NGC3532": 1640,
    "IC2391": 580, "NGC1980": 1500, "NGC0869": 7100, "NGC0884": 7100,
    "NGC2516": 1300, "NGC4755": 8500, "NGC2264": 2600, "IC4665": 1120,
}
# Bortle 估算：由 V 星等 + 面亮度反推。暗于 15 等的天体在城市基本不可见。
def estimate_bortle(vmag, surf_br, obj_type):
    if vmag is None:
        return 9
    if obj_type in ("cluster", "nebula"):
        # 延展天体看面亮度更准
        sb = surf_br if surf_br else 24.0
        if sb < 22:
            return 1
        if sb < 24:
            return 3
        if sb < 25.5:
            return 6
        return 9
    # 点源（星系按积分星等，仍偏乐观）
    if vmag <= 6:
        return 1
    if vmag <= 8:
        return 3
    if vmag <= 10:
        return 6
    if vmag <= 13:
        return 7
    return 9


def parse_hms(s):
    """'00:08:27.05' → 小时小数"""
    if not s:
        return 0.0
    try:
        h, m_, sec = s.split(":")
        return int(h) + int(m_) / 60.0 + float(sec) / 3600.0
    except ValueError:
        return 0.0


def parse_dms(s):
    """'+27:43:03.6' → 度"""
    if not s:
        return 0.0
    try:
        sign = -1 if s.strip().startswith("-") else 1
        d, m_, sec = s.strip().lstrip("+-").split(":")
        return sign * (int(d) + int(m_) / 60.0 + float(sec) / 3600.0)
    except ValueError:
        return 0.0


def fnum(s):
    try:
        if s is None or s == "":
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


def main():
    rows = []
    seen = set()
    messier = set()
    source = SOURCE_DIR / "NGC.csv"
    if not source.exists():
        source = SOURCE_DIR / "_NGC.csv"
    addendum = SOURCE_DIR / "addendum.csv"
    if not source.is_file() or not addendum.is_file():
        sys.exit("请将 OPENNGC_DIR 设为包含 NGC.csv 和 addendum.csv 的 OpenNGC 数据目录")
    with source.open(newline="", encoding="utf-8-sig") as core, addendum.open(newline="", encoding="utf-8-sig") as extra:
        rd = chain(csv.DictReader(core, delimiter=";"),
                   (r for r in csv.DictReader(extra, delimiter=";") if r["M"]))
        for r in rd:
            name = (r.get("Name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)

            typ = (r.get("Type") or "").strip()
            if typ in ("NonEx", "Dup"):
                continue
            m_num = int(r["M"]) if r.get("M") else None
            # The OpenNGC addendum lists the disputed M102 as a duplicate of
            # M101. Retain the NGC5866 identification used by NASA and by
            # existing observing lists; describe the alternative on the object.
            if name == "NGC5866":
                m_num = 102
            if not m_num and typ in ("*", "**", "*Ass"):
                continue
            cat, type_cn = TYPE_MAP.get(typ, ("other", "其他"))
            if m_num == 24:
                cat, type_cn = "other", "银河恒星云"
            elif m_num == 40:
                cat, type_cn = "other", "光学双星"
            elif m_num == 73:
                cat, type_cn = "other", "星群"

            ra_h = parse_hms(r.get("RA"))
            dec_d = parse_dms(r.get("Dec"))
            if ra_h == 0 and dec_d == 0:
                continue

            vmag = fnum(r.get("V-Mag"))
            bmag = fnum(r.get("B-Mag"))
            mag = vmag if vmag is not None else (bmag + 0.3 if bmag is not None else 99.0)
            maj = fnum(r.get("MajAx"))
            mn = fnum(r.get("MinAx"))
            posang = fnum(r.get("PosAng"))
            surf = fnum(r.get("SurfBr"))
            hubble = (r.get("Hubble") or "").strip()
            common = (r.get("Common names") or "").strip()
            ident = (r.get("Identifiers") or "").strip()
            const_en = (r.get("Const") or "").strip()

            obj_id = f"M{m_num:03d}" if m_num else name
            dist_ly = GALACTIC_DISTANCES_LY.get(obj_id) or GALACTIC_DISTANCES_LY.get(name)
            # Galactic stellar velocities are not cosmological recession.
            if not dist_ly and typ in ("G", "GPair", "GTrpl", "GGroup"):
                z = fnum(r.get("Redshift"))
                if z and z > 0:
                    c_km_s = 299792.458
                    H0 = 70.0
                    v = z * c_km_s
                    d_mpc = v / H0
                    dist_ly = round(d_mpc * 3.26156e6, 0)

            bortle = estimate_bortle(vmag, surf, cat)

            # 中文名解析顺序：Messier > Caldwell > 星云 > 星团 > 空
            cn = ""
            if not cn:
                cn = CALDWELL_CN.get(name, "")
            if not cn:
                cn = NEBULA_CN.get(name, "")
            if not cn:
                cn = CLUSTER_CN.get(name, "")
            desc_parts = []
            if m_num:
                info = MESSIER_INFO.get(m_num, ("", ""))
                cn = info[0]
                if info[1]:
                    desc_parts.append(info[1])

            # 描述：中文名 + 通用名 + 类型
            desc = "；".join(desc_parts)
            if common and not desc:
                desc = common
            if not desc:
                desc = f"{type_cn}，位于{CON_CN.get(const_en, const_en or '未知天区')}"

            if m_num:
                if m_num in messier:
                    raise ValueError(f"OpenNGC has duplicate M{m_num} records")
                messier.add(m_num)
            name_disp = f"M{m_num} ({name})" if m_num and name != obj_id else name

            rows.append({
                "id": obj_id,
                "name": name_disp,
                "type": type_cn,
                "cat": cat,
                "const": CON_CN.get(const_en, const_en or ""),
                "ra": round(ra_h * 15.0, 5),   # HH:MM:SS → 小时 → 度
                "dec": round(dec_d, 5),
                "mag": round(mag, 2),
                "size": round(maj, 2) if maj else 0,
                "dist_ly": int(dist_ly) if dist_ly else 0,
                "bortle": bortle,
                "desc": desc,
                # 新增字段
                "cn": cn,
                "min_ax": round(mn, 2) if mn else 0,
                "pos_ang": round(posang, 1) if posang else 0,
                "surf_br": round(surf, 2) if surf else 0,
                "hubble": hubble,
                "ids": ident,
                "common": common,
            })

    if messier != set(range(1, 111)):
        raise ValueError(f"Unexpected Messier inventory: {sorted(messier ^ set(range(1, 111)))}")
    rows.sort(key=lambda x: (x["mag"] if x["mag"] < 99 else 50, x["id"]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))

    print(f"写入 {len(rows)} 个 DSO → {OUT}")
    print(f"文件大小: {os.path.getsize(OUT)/1048576:.2f} MB")
    with_cn = sum(1 for r in rows if r["cn"])
    with_desc = sum(1 for r in rows if r["desc"])
    with_dist = sum(1 for r in rows if r["dist_ly"] > 0)
    m_count = sum(1 for r in rows if r["id"].startswith("M"))
    print(f"Messier 天体: {m_count}")
    print(f"有中文名: {with_cn} | 有描述: {with_desc} | 有距离: {with_dist}")
    cats = {}
    for r in rows:
        cats[r["cat"]] = cats.get(r["cat"], 0) + 1
    print("分类:", cats)
    print("最亮的 12 个:")
    for r in rows[:12]:
        print(f"  {r['id']:9s} {r['cn'] or r['common'] or '':10s} "
              f"mag={r['mag']:6.2f} {r['type']} {r['const']} "
              f"{'%dkly' % (r['dist_ly']//1000) if r['dist_ly'] else '距离未知'}")


if __name__ == "__main__":
    main()
