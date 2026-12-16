"""工作日与申报征期计算。

征期以国家税务总局每年发布的官方期限为准；没有官方数据的月份按节假日推算：

- 统计当月 1～15 日中，属于"连续 3 天以上法定节假日"的天数 N；
- N > 0：截止日为 15 日之后的第 N 个工作日；
- N = 0：15 日是工作日即为 15 日，否则顺延到下一个工作日。

该方法与 2024～2026 年官方期限逐月一致，详见 docs/设计说明.md 第三节。
"""

from __future__ import annotations

import calendar as _cal
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from importlib import resources

OFFICIAL = "official"
COMPUTED = "computed"

# 连续放假达到这个天数，才按休假天数顺延
LONG_HOLIDAY_DAYS = 3


@dataclass(frozen=True)
class Holiday:
    name: str
    start: date
    end: date

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


@dataclass(frozen=True)
class Deadline:
    date: date
    source: str  # OFFICIAL / COMPUTED
    note: str = ""

    @property
    def is_official(self) -> bool:
        return self.source == OFFICIAL


@dataclass
class WorkCalendar:
    """节假日、调休上班日、官方征期的集合。不访问数据库，便于测试。"""

    holidays: list[Holiday] = field(default_factory=list)
    extra_workdays: set[date] = field(default_factory=set)
    official_deadlines: dict[tuple[int, int], date] = field(default_factory=dict)
    known_years: set[int] = field(default_factory=set)

    # ---------- 工作日 ----------

    def holiday_of(self, d: date) -> Holiday | None:
        for h in self.holidays:
            if h.contains(d):
                return h
        return None

    def is_workday(self, d: date) -> bool:
        if d in self.extra_workdays:
            return True
        if self.holiday_of(d) is not None:
            return False
        return d.weekday() < 5

    def next_workday(self, d: date, n: int = 1) -> date:
        """d 之后（不含 d）的第 n 个工作日。"""
        if n < 1:
            raise ValueError("n 必须 ≥ 1")
        cur = d
        count = 0
        while count < n:
            cur += timedelta(days=1)
            if self.is_workday(cur):
                count += 1
        return cur

    def prev_workday(self, d: date, n: int = 1) -> date:
        """d 之前（不含 d）的第 n 个工作日。"""
        if n < 1:
            raise ValueError("n 必须 ≥ 1")
        cur = d
        count = 0
        while count < n:
            cur -= timedelta(days=1)
            if self.is_workday(cur):
                count += 1
        return cur

    def on_or_after(self, d: date) -> date:
        return d if self.is_workday(d) else self.next_workday(d)

    def on_or_before(self, d: date) -> date:
        return d if self.is_workday(d) else self.prev_workday(d)

    def workdays_until(self, today: date, due: date) -> int:
        """离截止还有几个工作日：(today, due] 中的工作日数。

        当天到期为 0；已过期返回负数，绝对值为 (due, today] 中的工作日数（至少 1）。
        """
        if due == today:
            return 0
        if due > today:
            return self._count_workdays(today, due)
        return -max(1, self._count_workdays(due, today))

    def _count_workdays(self, a: date, b: date) -> int:
        """(a, b] 中的工作日数，要求 a < b。"""
        n = 0
        cur = a
        while cur < b:
            cur += timedelta(days=1)
            if self.is_workday(cur):
                n += 1
        return n

    # ---------- 征期 ----------

    def filing_deadline(self, year: int, month: int) -> Deadline:
        official = self.official_deadlines.get((year, month))
        if official is not None:
            return Deadline(official, OFFICIAL)
        computed = self.compute_deadline(year, month)
        note = "按节假日推算，待官方通知"
        if year not in self.known_years:
            note = "缺少该年节假日数据，只按周末推算"
        return Deadline(computed, COMPUTED, note)

    def long_holiday_days_in_window(self, year: int, month: int) -> int:
        """当月 1～15 日中属于连续 3 天以上法定节假日的天数。"""
        first = date(year, month, 1)
        fifteenth = date(year, month, 15)
        total = 0
        for h in self.holidays:
            if h.days < LONG_HOLIDAY_DAYS:
                continue
            lo = max(h.start, first)
            hi = min(h.end, fifteenth)
            if lo <= hi:
                total += (hi - lo).days + 1
        return total

    def compute_deadline(self, year: int, month: int) -> date:
        fifteenth = date(year, month, 15)
        n = self.long_holiday_days_in_window(year, month)
        if n > 0:
            return self.next_workday(fifteenth, n)
        return self.on_or_after(fifteenth)


# ---------- 内置数据 ----------


def _parse(d: str) -> date:
    return date.fromisoformat(d)


def load_builtin_years() -> list[dict]:
    """读取包内 data/calendar/*.json，按年份排序。"""
    folder = resources.files("daizhang").joinpath("data", "calendar")
    years = []
    for entry in folder.iterdir():
        if entry.name.endswith(".json"):
            years.append(json.loads(entry.read_text(encoding="utf-8")))
    years.sort(key=lambda y: y["year"])
    return years


def calendar_from_year_data(years: list[dict]) -> WorkCalendar:
    cal = WorkCalendar()
    for y in years:
        cal.known_years.add(int(y["year"]))
        for h in y.get("holidays", []):
            cal.holidays.append(Holiday(h["name"], _parse(h["start"]), _parse(h["end"])))
        for w in y.get("workdays", []):
            cal.extra_workdays.add(_parse(w))
        for m, d in (y.get("deadlines") or {}).items():
            cal.official_deadlines[(int(y["year"]), int(m))] = _parse(d)
    return cal


def builtin_calendar() -> WorkCalendar:
    return calendar_from_year_data(load_builtin_years())


def month_last_day(year: int, month: int) -> date:
    return date(year, month, _cal.monthrange(year, month)[1])
