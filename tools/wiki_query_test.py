"""离线验证 wiki_api.get_body_wiki_query 的候选词推导（不联网）。

重点覆盖此前「信息空白」的星体类型：
- DSO 编号规范化（M031 -> Messier 31；NGC0292 -> NGC 292；IC4592 -> IC 4592）
- 新增中文恒星的英文候选（老人星/北斗一/十字架二等）
- 细分星官（天琴增一）只给中文候选，靠搜索兜底
- 纯编号恒星（HIP 32349）直接放弃在线查询
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.api import wiki_api as w

CASES = [
    ({"type": "sun", "name": "太阳"}, [("太阳", "zh"), ("Sun", "en")]),
    ({"type": "moon", "name": "月亮(满月)"}, [("月球", "zh"), ("Moon", "en")]),
    ({"type": "planet", "name": "🪐 木星"}, [("木星", "zh"), ("Jupiter", "en")]),
    ({"type": "star", "name": "⭐ 天狼星"}, [("天狼星", "zh"), ("Sirius", "en")]),
    ({"type": "star", "name": "⭐ Vega"}, [("Vega", "en")]),
    ({"type": "star", "name": "⭐ 老人星"}, [("老人星", "zh"), ("Canopus", "en")]),
    ({"type": "star", "name": "⭐ 北斗一"}, [("北斗一", "zh"), ("Dubhe", "en")]),
    ({"type": "star", "name": "⭐ 十字架二"}, [("十字架二", "zh"), ("Acrux", "en")]),
    ({"type": "star", "name": "⭐ 天琴增一"}, [("天琴增一", "zh")]),
    ({"type": "star", "name": "HIP 32349"}, []),
    # DSO：真实数据形态（dso_catalog.json 的 name == id）
    ({"type": "dso", "name": "M031(M031)"},
     [("Messier 31", "en"), ("梅西耶31", "zh")]),
    ({"type": "dso", "name": "NGC0292(NGC0292)"},
     [("NGC 292", "en"), ("NGC 292", "zh"), ("NGC0292", "en")]),
    ({"type": "dso", "name": "IC4592(IC4592)"},
     [("IC 4592", "en"), ("IC 4592", "zh"), ("IC4592", "en")]),
    # DSO：带常见英文名（未来数据可能有）
    ({"type": "dso", "name": "M1(Crab Nebula)"},
     [("Messier 1", "en"), ("梅西耶1", "zh"), ("Crab Nebula", "en")]),
    ({"type": "dso", "name": "NGC 1976(Orion Nebula)"},
     [("NGC 1976", "en"), ("NGC 1976", "zh"), ("NGC 1976", "en"), ("Orion Nebula", "en")]),
    ({"type": "satellite", "name": "国际空间站"},
     [("国际空间站", "zh"), ("International Space Station", "en")]),
    ({"type": "aircraft", "name": "CCA123"}, []),
]

def main():
    ok = True
    for body, expected in CASES:
        got = w.get_body_wiki_query(body)
        status = "OK " if got == expected else "FAIL"
        if got != expected:
            ok = False
        print(f"{status} {body.get('type'):9} {body.get('name'):18} -> {got}")

    print("\nALL PASS" if ok else "\nSOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
