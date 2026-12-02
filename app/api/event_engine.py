"""动态天象事件引擎（E11）：用 Skyfield 实算未来 N 天事件。

计算事件类型
============
1. **行星冲日 / 合日**：行星与太阳的地心黄经差穿越 180° / 0°。
2. **行星合月**：行星与月亮的视夹角局部极小且小于阈值（默认 3°）。
   极近(<1°)时标为"月掩行星"候选。
3. **流星雨极大**：IMO 年度基准日；峰值由太阳黄经决定，Gregorian 日期
   在闰年周期中基本稳定，不再人为做线性漂移。

接口与静态事件表（EVENTS_2026）保持同构，便于合并去重。
"""

import math
from datetime import datetime, timedelta

from app.api.astronomy_api import sky, to_utc
from app.core.time_utils import site_now, to_site

# ── 流星雨表（IMO 基准，year=2026）─────────────────────────────────────
# 格式：(名称, 月, 日, 可见半球, 备注)
METEOR_SHOWERS = [
    ("象限仪座流星雨", 1, 3.5, "北半球", "ZHR≈110，1 月三大流星雨之一"),
    ("天琴座流星雨", 4, 22.0, "北天", "ZHR≈18，4 月下旬"),
    ("宝瓶座η流星雨", 5, 6.0, "南半球", "ZHR≈50，5 月上旬，源自哈雷彗星"),
    ("宝瓶座δ流星雨", 7, 28.0, "南半球", "ZHR≈25，7 月下旬"),
    ("英仙座流星雨", 8, 12.0, "北半球", "ZHR≈100，最著名流星雨，暑期最佳"),
    ("猎户座流星雨", 10, 21.0, "南北皆可", "ZHR≈25，10 月下旬"),
    ("狮子座流星雨", 11, 17.0, "北半球", "ZHR≈15，每约 33 年爆发"),
    ("双子座流星雨", 12, 14.0, "北半球", "ZHR≈150，年终最大最稳定"),
    ("小熊座流星雨", 12, 22.0, "北半球", "ZHR≈10，冬季补充"),
]

# 冲日/合日计算目标（中文名, ephemeris key）
_OPPOSITION_PLANETS = [
    ("火星", "mars"),
    ("木星", "jupiter barycenter"),
    ("土星", "saturn barycenter"),
    ("天王星", "uranus barycenter"),
    ("海王星", "neptune barycenter"),
]

# 合月计算目标（中文名, ephemeris key）
_CONJUNCTION_PLANETS = [
    ("水星", "mercury"), ("金星", "venus"), ("火星", "mars"),
    ("木星", "jupiter barycenter"), ("土星", "saturn barycenter"),
]

# 合月判定阈值。3° 太严：火星与月亮的地心角距在 5° 内已算"可见的同天区接近"，
# 且数值上会因浮点抖动反复穿越阈值，导致 find_discrete 找不到稳定区间。
CONJ_SEP_MIN_DEG = 5.0      # 阈值以内算"接近"
OCCULT_SEP_DEG = 1.2        # 阈值以内算"月掩"候选


def compute_meteor_showers(from_date=None, days=365):
    """流星雨极大日（固定 IMO 基准日，不做错误的逐年线性漂移）。"""
    if from_date is None:
        from_date = site_now()
    start = from_date if from_date.tzinfo is not None else to_site(from_date)
    end = start + timedelta(days=days)
    events = []
    for year in range(start.year, end.year + 1):
        for name, month, day, hemi, note in METEOR_SHOWERS:
            exact = datetime(year, month, 1) + timedelta(days=day - 1)
            d = exact.strftime("%Y-%m-%d")
            if start.strftime("%Y-%m-%d") <= d <= end.strftime("%Y-%m-%d"):
                events.append({
                    "date": d,
                    "title": f"{name}极大",
                    "type": "流星雨",
                    "detail": f"{note} · {hemi}可见",
                })
    return events


def compute_planetary_events(from_date=None, days=400):
    """行星冲日 / 合日 / 合月 / 月掩（Skyfield 实算）。

    Skyfield 不可用或星历缺失时返回 []（调用方降级到静态事件表）。
    """
    if from_date is None:
        from_date = site_now()
    tz = from_date.tzinfo or site_now().tzinfo
    start = to_utc(from_date)
    end = start + timedelta(days=days)
    if not sky._ensure_loaded():
        return []

    events = []
    ts = sky._ts
    eph = sky._eph
    earth = eph["earth"]

    def _body(key):
        """安全取星历分段。SpiceKernel 对不存在的键抛 KeyError，
        但内部也可能抛 AttributeError/IOError，统一兜底。"""
        try:
            return eph[key]
        except Exception:
            return None

    # ── 1. 冲日 / 合日：行星相对太阳的地心黄经差穿越 180° / 0° ──
    try:
        sample_times = ts.from_datetimes([start + timedelta(days=i)
                                          for i in range((end - start).days + 1)])
        observer = earth.at(sample_times)
        sun_lon = observer.observe(eph["sun"]).apparent().ecliptic_latlon()[1].degrees
    except Exception:
        sun_lon = None

    if sun_lon is not None:
        for cn, key in _OPPOSITION_PLANETS:
            body = _body(key)
            if body is None:
                continue
            try:
                lon = observer.observe(body).apparent().ecliptic_latlon()[1].degrees
                samples = (lon - sun_lon) % 360.0
                for i in range(1, len(samples)):
                    prev, cur = samples[i - 1], samples[i]
                    # 该步"前进"量，规范到 (-180, 180]
                    step = (cur - prev + 180.0) % 360.0 - 180.0
                    if abs(step) < 1e-12:
                        continue                     # 黄经差几乎不变（外行星常态）
                    # 用"沿前进方向到 target 的距离"判定是否跨越，避免 wrap 假穿越
                    for target, label, relation, note in (
                            (180.0, "冲日", "相对", "整夜可见，视直径与亮度最大"),
                            (0.0, "合日", "相同", "与太阳同方向，不可见")):
                        # 取有符号的最短弧；外行星相对太阳的黄经差通常递减。
                        to_target = (target - prev + 180.0) % 360.0 - 180.0
                        frac = to_target / step
                        if 0 <= frac < 1:
                            d = start + timedelta(days=i - 1 + frac)
                            ev = {
                                "date": d.astimezone(tz).strftime("%Y-%m-%d"),
                                "title": f"{cn}{label}",
                                "type": "行星动态",
                                "detail": f"{cn}与太阳地心黄经{relation}，{note}",
                            }
                            dup = any(e["title"] == ev["title"] and
                                      abs((datetime.strptime(e["date"], "%Y-%m-%d")
                                           - datetime.strptime(ev["date"], "%Y-%m-%d")).days) < 30
                                      for e in events)
                            if not dup:
                                events.append(ev)
            except Exception:
                continue

    # ── 2. 合月 / 月掩 ──
    moon = _body("moon")
    if moon is not None:
        # find_discrete 需要 skyfield Time 对象作为搜索区间
        t0 = ts.from_datetime(start)
        t1 = ts.from_datetime(end)
        # 用 almanac.find_discrete 搜索"行星与月亮地心角距 < 阈值"的区间，
        # 区间中点即最接近时刻（合月/月掩）。比每 2 小时全量采样快一个数量级。
        try:
            from skyfield.almanac import find_discrete

            for cn, key in _CONJUNCTION_PLANETS:
                body = _body(key)
                if body is None:
                    continue
                try:
                    def _sep_deg(t, body=body):
                        p = earth.at(t).observe(body).apparent()
                        mo = earth.at(t).observe(moon).apparent()
                        return p.separation_from(mo)

                    def is_far(t, f=_sep_deg):
                        return f(t).degrees > CONJ_SEP_MIN_DEG

                    # skyfield 的 find_discrete 要求判据函数带 step_days 属性
                    # （提示搜索步长，避免漏检）。月球会合周期约 29.5 天，
                    # 取 0.25 天足够密，又不至于太慢。
                    is_far.step_days = 0.25

                    times, is_far_flag = find_discrete(t0, t1, is_far)
                    # is_far_flag 在 True/False 间翻转；False 段即"够近"
                    for k, far in enumerate(is_far_flag):
                        if far or k + 1 >= len(times):
                            continue
                        t_a, t_b = times[k], times[k + 1]
                        # 区间中点即角距最接近时刻
                        t_mid = ts.tt_jd((t_a.tt + t_b.tt) / 2.0)
                        sep = _sep_deg(t_mid).degrees
                        label = "合月（月掩候选）" if sep < OCCULT_SEP_DEG else "合月"
                        events.append({
                            "date": t_mid.utc_datetime().astimezone(tz).strftime("%Y-%m-%d"),
                            "title": f"{cn}{label}",
                            "type": "行星动态",
                            "detail": f"{cn}与月亮角距约 {sep:.1f}°",
                        })
                except Exception:
                    continue
        except ImportError:
            pass

    return events


def get_dynamic_events(days=365, from_date=None):
    """动态事件（流星雨 + 行星）。后台线程调用。失败返回 []。"""
    out = []
    try:
        out.extend(compute_meteor_showers(from_date=from_date, days=days))
    except Exception:
        pass
    try:
        out.extend(compute_planetary_events(from_date=from_date, days=days))
    except Exception:
        pass
    return out
