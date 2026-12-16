"""截止规则。

规则写法：

- ``deadline``          当月申报截止日
- ``deadline-3wd``      截止日前 3 个工作日（``deadline+2wd`` 为之后 2 个工作日）
- ``day:5``             申报月 5 日，非工作日提前到前一个工作日
- ``month_end``         申报月最后一个工作日
- ``fixed:05-31``       申报月所在年的固定日期，非工作日顺延到下一个工作日
"""

from __future__ import annotations

import re
from datetime import date

from .calendar import WorkCalendar, month_last_day
from .periods import WorkMonth

_DEADLINE_RE = re.compile(r"^deadline(?:([+-])(\d+)wd)?$")
_DAY_RE = re.compile(r"^day:(\d{1,2})$")
_FIXED_RE = re.compile(r"^fixed:(\d{2})-(\d{2})$")


class RuleError(ValueError):
    pass


def validate(rule: str) -> str:
    rule = rule.strip()
    if rule == "month_end" or _DEADLINE_RE.match(rule):
        return rule
    m = _DAY_RE.match(rule)
    if m:
        if not 1 <= int(m.group(1)) <= 28:
            raise RuleError("day:N 的 N 应在 1～28 之间")
        return rule
    m = _FIXED_RE.match(rule)
    if m:
        try:
            date(2000, int(m.group(1)), int(m.group(2)))
        except ValueError as e:
            raise RuleError(f"日期不对：{rule}") from e
        return rule
    raise RuleError(f"看不懂的截止规则：{rule!r}")


def due_date(rule: str, wm: WorkMonth, cal: WorkCalendar) -> date:
    rule = validate(rule)
    m = _DEADLINE_RE.match(rule)
    if m:
        base = cal.filing_deadline(wm.year, wm.month).date
        if not m.group(1):
            return base
        n = int(m.group(2))
        if n == 0:
            return base
        return cal.prev_workday(base, n) if m.group(1) == "-" else cal.next_workday(base, n)
    if rule == "month_end":
        return cal.on_or_before(month_last_day(wm.year, wm.month))
    m = _DAY_RE.match(rule)
    if m:
        return cal.on_or_before(date(wm.year, wm.month, int(m.group(1))))
    m = _FIXED_RE.match(rule)
    assert m
    return cal.on_or_after(date(wm.year, int(m.group(1)), int(m.group(2))))


def describe(rule: str) -> str:
    rule = validate(rule)
    m = _DEADLINE_RE.match(rule)
    if m:
        if not m.group(1) or m.group(2) == "0":
            return "申报截止日"
        word = "前" if m.group(1) == "-" else "后"
        return f"申报截止日{word} {m.group(2)} 个工作日"
    if rule == "month_end":
        return "月末最后一个工作日"
    m = _DAY_RE.match(rule)
    if m:
        return f"每月 {m.group(1)} 日"
    m = _FIXED_RE.match(rule)
    assert m
    return f"{int(m.group(1))} 月 {int(m.group(2))} 日"
