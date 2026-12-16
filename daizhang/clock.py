"""北京时间。所有"今天""现在"都从这里取，不看服务器时区。"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")

_fixed_now: datetime | None = None


def now() -> datetime:
    """当前北京时间（不带时区信息，便于存库）。"""
    if _fixed_now is not None:
        return _fixed_now
    return datetime.now(TZ).replace(tzinfo=None, microsecond=0)


def today() -> date:
    return now().date()


def freeze(dt: datetime | None) -> None:
    """测试和演示用：把"现在"固定在某个时刻；传 None 恢复。"""
    global _fixed_now
    _fixed_now = dt
