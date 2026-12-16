"""申报月与所属期。

看板按"申报月"（work_month，形如 2026-12）组织；每条事项另记"所属期"：
月度事项所属期为上月（2026-11），季度为上季（2026-Q4），年度为上年（2026）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MONTH = "month"
QUARTER = "quarter"
YEAR = "year"

PERIOD_NAMES = {MONTH: "月", QUARTER: "季", YEAR: "年"}
QUARTER_FILING_MONTHS = (1, 4, 7, 10)

_WM_RE = re.compile(r"^(\d{4})-(\d{2})$")


@dataclass(frozen=True, order=True)
class WorkMonth:
    year: int
    month: int

    @classmethod
    def parse(cls, s: str) -> WorkMonth:
        m = _WM_RE.match(s.strip())
        if not m:
            raise ValueError(f"申报月格式应为 YYYY-MM：{s!r}")
        year, month = int(m.group(1)), int(m.group(2))
        if not 1 <= month <= 12:
            raise ValueError(f"月份不对：{s!r}")
        return cls(year, month)

    def __str__(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"

    def add(self, n: int) -> WorkMonth:
        idx = self.year * 12 + (self.month - 1) + n
        return WorkMonth(idx // 12, idx % 12 + 1)

    @property
    def label(self) -> str:
        return f"{self.year}年{self.month}月"


def applies(frequency: str, wm: WorkMonth, annual_month: int | None = None) -> bool:
    """某周期的事项在这个申报月是否要做。"""
    if frequency == MONTH:
        return True
    if frequency == QUARTER:
        return wm.month in QUARTER_FILING_MONTHS
    if frequency == YEAR:
        return wm.month == (annual_month or 5)
    raise ValueError(f"未知周期：{frequency}")


def belong_period(frequency: str, wm: WorkMonth) -> str:
    """申报月对应的所属期。"""
    prev = wm.add(-1)
    if frequency == MONTH:
        return str(prev)
    if frequency == QUARTER:
        q = (prev.month - 1) // 3 + 1
        return f"{prev.year}-Q{q}"
    if frequency == YEAR:
        return str(wm.year - 1)
    raise ValueError(f"未知周期：{frequency}")


def belong_label(period: str) -> str:
    if re.fullmatch(r"\d{4}", period):
        return f"{period}年度"
    m = re.fullmatch(r"(\d{4})-Q(\d)", period)
    if m:
        return f"{m.group(1)}年第{m.group(2)}季度"
    m = re.fullmatch(r"(\d{4})-(\d{2})", period)
    if m:
        return f"{m.group(1)}年{int(m.group(2))}月"
    return period
