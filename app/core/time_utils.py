"""观测点本地时区辅助。

使用手动设置的 UTC 偏移或操作系统选定的地区时区及其夏令时规则。
"""
from datetime import datetime, timedelta, timezone
from tzlocal import get_localzone

from app.config import config


def site_tz():
    minutes = getattr(config, "utc_offset_minutes", None)
    if isinstance(minutes, bool):
        minutes = None
    if isinstance(minutes, (int, float)):
        return timezone(timedelta(minutes=int(minutes)))
    try:
        return get_localzone()
    except (LookupError, OSError, ValueError):
        # Custom Windows zones without an IANA mapping still have a usable offset.
        return datetime.now().astimezone().tzinfo


def site_now() -> datetime:
    return datetime.now(site_tz())


def to_site(dt: datetime) -> datetime:
    """任意 datetime → 观测点本地 aware 时间；naive 视为观测点墙钟。"""
    tz = site_tz()
    if dt is None:
        return datetime.now(tz)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def site_date_now():
    return site_now().date()
