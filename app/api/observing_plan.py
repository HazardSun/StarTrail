"""Compute per-target observing windows on an absolute 10-minute time grid."""
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from math import ceil, isfinite

from app.api.observing_sites import ObservingSite, site_timezone
from app.api.twilight import night_bounds

STEP = timedelta(minutes=10)


@dataclass(frozen=True)
class Constraints:
    minimum_alt: float = 25
    moon_distance: float = 25
    max_cloud: float = 50
    max_precip: float = 30
    max_sun_alt: float | None = None

    def __post_init__(self):
        for value, limit in ((self.minimum_alt, 90), (self.moon_distance, 180),
                             (self.max_cloud, 100), (self.max_precip, 100)):
            if not 0 <= value <= limit:
                raise ValueError("目标限制超出范围")
        if self.max_sun_alt is not None and not -90 <= self.max_sun_alt <= 90:
            raise ValueError("太阳高度限制超出范围")


def segments(edges, flags):
    start = None
    out = []
    for i, yes in enumerate(flags):
        if yes and start is None:
            start = edges[i]
        if not yes and start is not None:
            out.append((start, edges[i]))
            start = None
    if start is not None:
        out.append((start, edges[-1]))
    return out


@dataclass
class TargetNight:
    site: ObservingSite
    day: date
    target: dict
    edges: list
    altitude: list
    horizon: list
    geometric: list
    usable: list
    unconfirmed: list
    transit: list
    moon_min: float | None
    reasons: Counter
    light_condition: str

    def intervals(self, field):
        return segments(self.edges, getattr(self, field))


def _target_body(eph, target):
    from skyfield.api import Star
    if target.get("ephemeris_key"):
        return eph[target["ephemeris_key"]]
    ra, dec = float(target["ra_deg"]), float(target["dec_deg"])
    if not (isfinite(ra) and -90 <= dec <= 90):
        raise ValueError(f"{target['name']} 的赤经或赤纬无效")
    return Star(ra_hours=(ra % 360) / 15, dec_degrees=dec)


def plan_night(site, day, targets, weather, limits=Constraints(), *, calculator=None, cancel=None):
    """Each span uses local timestamps. Midpoint sampling sets resolution to 10 min.

    Geometry is always available offline. Weather-confirmed and weather-unknown
    spans are disjoint; the latter must never count towards usable time.
    """
    from skyfield import almanac
    from skyfield.api import wgs84
    from app.api.astronomy_api import sky

    calc = calculator or sky
    if not calc._ensure_loaded():
        raise ValueError("本地 DE421 星历未就绪，无法计算目标窗口")
    tz = site_timezone(site.zone)
    start, end = night_bounds(day, tz)
    edges = [start]
    while edges[-1] < end:
        edges.append(min(edges[-1] + STEP, end))
    mid = [a + (b - a) / 2 for a, b in zip(edges, edges[1:])]
    times = calc._ts.from_datetimes(mid)
    place = wgs84.latlon(site.lat, site.lon, elevation_m=site.elevation)
    observer = calc._earth + place
    obs = observer.at(times)
    sun_alt = obs.observe(calc._planets["sun"]).apparent().altaz()[0].degrees
    moon = obs.observe(calc._planets["moon"]).apparent()
    moon_alt, moon_az, _ = moon.altaz()
    moon_up = [a > site.obstruction(z) for a, z in zip(moon_alt.degrees, moon_az.degrees)]
    by_hour = {int(row["time"].timestamp()) // 3600: row for row in weather}
    samples = [by_hour.get(int(t.timestamp()) // 3600, {}) for t in mid]
    t0, t1 = (calc._ts.from_datetime(t) for t in (start, end))
    local_edges = [t.astimezone(tz) for t in edges]

    results = []
    for target in targets:
        if cancel is not None and cancel.is_set():
            break
        key = target.get("ephemeris_key")
        limit = limits.max_sun_alt
        if limit is None:
            limit = -6 if key in ("moon", "mercury", "venus", "mars", "jupiter barycenter",
                                  "saturn barycenter") else -18
        daylight_target = key == "sun"
        condition = ("太阳中心高于地平线" if daylight_target else
                     "全天" if limit == 90 else f"太阳高度低于 {limit:g}°")
        if key and key.startswith("horizons:"):
            from app.api.minor_ephemeris import directions as minor_directions
            command = key.removeprefix("horizons:")
            position = minor_directions(calc, place, times, command, obs)
            edge_times = calc._ts.from_datetimes(edges)
            hour_angles = minor_directions(calc, place, edge_times, command).hadec()[0].hours
            transit = []
            for j, (a, b) in enumerate(zip(hour_angles, hour_angles[1:])):
                if a <= 0 < b and b-a < 12:
                    crossing = edges[j] + (edges[j+1] - edges[j]) * float(-a / (b-a))
                    transit.append(crossing.astimezone(tz))
        else:
            body = _target_body(calc._eph, target)
            position = obs.observe(body).apparent()
            transit_times, crossing_directions = almanac.find_discrete(
                t0, t1, almanac.meridian_transits(calc._eph, body, place))
            transit = [t.utc_datetime().astimezone(tz)
                       for t, west in zip(transit_times, crossing_directions) if west]
        alt, az, _ = position.altaz()
        altitudes = alt.degrees.tolist()
        horizon = [site.obstruction(a) if isfinite(a) else float("nan") for a in az.degrees]
        distance = position.separation_from(moon).degrees
        geom, usable, unknown = [], [], []
        reasons = Counter()
        night_moon_distances = []
        for i, row in enumerate(samples):
            blocking = []
            if not isfinite(altitudes[i]):
                blocking.append("缺少目标星历，请在小天体专题更新对应年份")
            elif daylight_target and sun_alt[i] <= 0:
                blocking.append("太阳在地平线下")
            elif not daylight_target and sun_alt[i] >= limit:
                blocking.append("天空亮度限制")
            else:
                if altitudes[i] < limits.minimum_alt:
                    blocking.append("目标低于最低高度")
                if altitudes[i] <= horizon[i]:
                    blocking.append("目标被地平线或遮挡阻挡")
                if key not in ("moon", "sun") and moon_up[i] and altitudes[i] > horizon[i]:
                    night_moon_distances.append(float(distance[i]))
                    if distance[i] < limits.moon_distance:
                        blocking.append("离月亮太近")
            geometry_ok = not blocking
            geom.append(geometry_ok)
            cloud, precip = row.get("cloud"), row.get("pop")
            weather_rejected = False
            if geometry_ok:
                if cloud is not None and cloud > limits.max_cloud:
                    blocking.append("云量超过上限")
                    weather_rejected = True
                if precip is not None and precip > limits.max_precip:
                    blocking.append("降水概率超过上限")
                    weather_rejected = True
                if (cloud is None or precip is None) and not weather_rejected:
                    blocking.append("缺少天气预报")
            unknown.append(geometry_ok and not weather_rejected and (cloud is None or precip is None))
            usable.append(not blocking)
            reasons.update(blocking)
        results.append(TargetNight(site, day, target, local_edges, altitudes, horizon, geom,
                                   usable, unknown, transit, min(night_moon_distances, default=None), reasons,
                                   condition))
    return results


def compare_nights(sites, day, nights, targets, limits, with_weather=True, *, cancel=None):
    from app.api.stargazing_forecast import get_hourly_forecast
    if not 1 <= nights <= 7:
        raise ValueError("一次可比较 1–7 夜")
    out = []
    now = datetime.now(timezone.utc)
    for site in sites:
        if cancel is not None and cancel.is_set():
            break
        zone = site_timezone(site.zone)
        start = night_bounds(day, zone)[0]
        end = night_bounds(day + timedelta(days=nights - 1), zone)[1]
        weather = []
        if with_weather and end > now and start < now + timedelta(days=16):
            hours = min(384, max(1, int((end - now).total_seconds() // 3600) + 2))
            weather = get_hourly_forecast(site.lat, site.lon, hours=hours, timeout=8)
        for n in range(nights):
            if cancel is not None and cancel.is_set():
                break
            out.extend(plan_night(site, day + timedelta(days=n), targets, weather, limits, cancel=cancel))
    return out


@dataclass(frozen=True)
class ScheduledSlot:
    target: dict
    start: datetime
    end: datetime


@dataclass
class NightSchedule:
    site: ObservingSite
    day: date
    slots: list
    unassigned: list
    exact: bool
    retrospective: bool


def _first_fit(windows, seconds, after):
    for start, end in windows:
        start = max(start, after)
        if start + seconds <= end:
            return start
    return None


def _allocate(jobs, cancel):
    """For small lists keep the earliest finish for each subset of completed jobs.

    An earlier finish dominates all later finishes of the same subset since the
    telescope can wait. For long lists avoid exponential runtime using two
    deterministic greedy passes, then retain the one scheduling more targets.
    """
    count = len(jobs)
    if count > 14:
        alternatives = []
        for earliest_deadline in (True, False):
            slots, remaining, after = [], set(range(count)), float("-inf")
            while remaining:
                if cancel is not None and cancel.is_set():
                    return []
                choices = []
                for j in remaining:
                    _, duration, windows = jobs[j]
                    start = _first_fit(windows, duration, after)
                    if start is not None:
                        end = start + duration
                        priority = (windows[-1][1], end, j) if earliest_deadline else (end, windows[-1][1], j)
                        choices.append((priority, j, start, end))
                if not choices:
                    break
                _, j, start, after = min(choices)
                slots.append((j, start, after))
                remaining.remove(j)
            alternatives.append(slots)
        slots = max(alternatives, key=len)
        assigned = {j for j, _, _ in slots}
        # Deadline-first can leave unused time before its first choice. Insert
        # any other complete exposures that fit a hole without moving a slot.
        for j, (_, duration, windows) in enumerate(jobs):
            if j in assigned:
                continue
            if cancel is not None and cancel.is_set():
                return []
            after = float("-inf")
            for _, start, end in [*slots, (None, float("inf"), float("inf"))]:
                candidate = _first_fit(windows, duration, after)
                if candidate is None:
                    break
                if candidate + duration <= start:
                    slots.append((j, candidate, candidate + duration))
                    slots.sort(key=lambda s: s[1])
                    break
                after = end
        return slots

    # Integer masks index target subsets; predecessors are processed before a state.
    state = {0: (float("-inf"), None, None)}
    best = 0
    for mask in range(1 << count):
        if mask not in state:
            continue
        if cancel is not None and cancel.is_set():
            return []
        if mask.bit_count() > best.bit_count():
            best = mask
        after = state[mask][0]
        for j, (_, duration, windows) in enumerate(jobs):
            bit = 1 << j
            if mask & bit:
                continue
            start = _first_fit(windows, duration, after)
            if start is None:
                continue
            end = start + duration
            updated = mask | bit
            if updated not in state or end < state[updated][0]:
                state[updated] = (end, mask, j)
    slots = []
    while best:
        end, previous, j = state[best]
        slots.append((j, end - jobs[j][1], end))
        best = previous
    return slots[::-1]


def schedule_targets(results, durations, mode="weather", *, as_of=None, cancel=None):
    """Assign at most one uninterrupted block per target, independently per site/night."""
    if mode not in ("weather", "geometry"):
        raise ValueError("选择天气通过或仅几何排程")
    if as_of is not None and as_of.tzinfo is None:
        raise ValueError("排程起算时刻必须包含时区")
    now = (as_of or datetime.now(timezone.utc)).timestamp()
    groups = {}
    for row in results:
        groups.setdefault((row.site, row.day), []).append(row)
    schedules = []
    for (site, day), rows in sorted(groups.items(), key=lambda pair: (pair[0][1], pair[0][0].name)):
        if cancel is not None and cancel.is_set():
            break
        zone = site_timezone(site.zone)
        first, last = night_bounds(day, zone)
        cutoff = first.timestamp()
        current = cutoff <= now < last.timestamp()
        if current:
            cutoff = ceil(now / 60) * 60
        jobs, unassigned = [], []
        for row in rows:
            minutes = durations.get(row.target["id"], 30)
            if type(minutes) is not int or not 1 <= minutes <= 1440:
                raise ValueError("每个目标持续时长须为 1–1440 整分钟")
            field = "usable" if mode == "weather" else "geometric"
            spans = row.intervals(field)
            remaining = [(max(a.timestamp(), cutoff), b.timestamp()) for a, b in spans if b.timestamp() > cutoff]
            seconds = minutes * 60
            windows = [(a, b) for a, b in remaining if b - a >= seconds]
            if windows:
                jobs.append((row.target, seconds, windows))
                continue
            if remaining:
                longest = max(b - a for a, b in remaining) / 60
                reason = f"最长连续窗口 {longest:g} 分钟，少于所需 {minutes} 分钟"
            elif spans and current:
                reason = "本夜符合条件的窗口已经结束"
            elif mode == "weather" and any(row.geometric):
                reason = ("几何窗口天气待确认" if any(row.unconfirmed) else "几何窗口的天气未通过")
            else:
                reason = "无几何窗口：" + "、".join(list(row.reasons) or ["无适用采样"])
            unassigned.append((row.target, reason))
        assigned = _allocate(jobs, cancel)
        if cancel is not None and cancel.is_set():
            break
        used = {i for i, _, _ in assigned}
        slots = [ScheduledSlot(jobs[i][0], datetime.fromtimestamp(a, zone), datetime.fromtimestamp(b, zone))
                 for i, a, b in assigned]
        unassigned.extend((target, "分配其他目标后没有足够的连续时段")
                          for i, (target, _, _) in enumerate(jobs) if i not in used)
        schedules.append(NightSchedule(site, day, slots, unassigned, len(jobs) <= 14, now >= last.timestamp()))
    return schedules
