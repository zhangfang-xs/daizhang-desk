from datetime import date

import pytest

from daizhang.core.calendar import (
    COMPUTED,
    OFFICIAL,
    Holiday,
    WorkCalendar,
    builtin_calendar,
)

# 国家税务总局办公厅关于明确2026年度申报纳税期限的通知（税总办征科函〔2025〕64号）
OFFICIAL_2026 = {
    1: date(2026, 1, 20),
    2: date(2026, 2, 24),
    3: date(2026, 3, 16),
    4: date(2026, 4, 20),
    5: date(2026, 5, 22),
    6: date(2026, 6, 15),
    7: date(2026, 7, 15),
    8: date(2026, 8, 17),
    9: date(2026, 9, 15),
    10: date(2026, 10, 26),
    11: date(2026, 11, 16),
    12: date(2026, 12, 15),
}


@pytest.fixture(scope="module")
def cal():
    return builtin_calendar()


def test_builtin_official_2026_matches_notice(cal):
    for m, d in OFFICIAL_2026.items():
        dl = cal.filing_deadline(2026, m)
        assert dl.source == OFFICIAL
        assert dl.date == d, m


@pytest.mark.parametrize("month", range(1, 13))
def test_computed_rule_reproduces_2026_official(cal, month):
    """推算方法必须与 2026 年官方 12 个月逐一一致。"""
    assert cal.compute_deadline(2026, month) == OFFICIAL_2026[month]


def test_2027_is_computed_and_marked(cal):
    dl = cal.filing_deadline(2027, 1)
    assert dl.source == COMPUTED
    assert "推算" in dl.note


@pytest.mark.parametrize(
    "month, expected",
    [
        (1, date(2027, 1, 20)),   # 元旦 1/1-3 放假 3 天，15 日（周五）后第 3 个工作日
        (2, date(2027, 2, 26)),   # 春节 2/5-13 共 9 天全在 1～15 日内
        (3, date(2027, 3, 15)),
        (4, date(2027, 4, 20)),   # 清明 4/3-5，15 日（周四）后第 3 个工作日
        (5, date(2027, 5, 21)),   # 劳动节 5/1-5，15 日（周六）后第 5 个工作日
        (6, date(2027, 6, 15)),   # 端午只放 1 天，不顺延
        (9, date(2027, 9, 16)),   # 中秋 9/15 当天放假，顺延到次日
        (8, date(2027, 8, 16)),   # 15 日是周日
        (10, date(2027, 10, 26)),  # 国庆 10/1-7，15 日（周五）后第 7 个工作日
        (11, date(2027, 11, 15)),
        (12, date(2027, 12, 15)),
    ],
)
def test_computed_2027(cal, month, expected):
    assert cal.compute_deadline(2027, month) == expected


def _cal(holidays, workdays=()):
    return WorkCalendar(
        holidays=[Holiday(n, date.fromisoformat(a), date.fromisoformat(b)) for n, a, b in holidays],
        extra_workdays={date.fromisoformat(w) for w in workdays},
    )


def test_rule_matches_2024_february_with_adjusted_workday():
    # 2024 年春节 2/10-17 放假，2/18（周日）上班；官方期限 2 月 23 日
    cal = _cal([("春节", "2024-02-10", "2024-02-17")], ["2024-02-04", "2024-02-18"])
    assert cal.compute_deadline(2024, 2) == date(2024, 2, 23)


def test_rule_matches_2024_october():
    # 2024 年国庆 10/1-7；官方期限 10 月 24 日
    cal = _cal([("国庆节", "2024-10-01", "2024-10-07")], ["2024-09-29", "2024-10-12"])
    assert cal.compute_deadline(2024, 10) == date(2024, 10, 24)


def test_rule_matches_2025_february_partial_overlap():
    # 2025 年春节 1/28-2/4，2 月内占 4 天；15 日是周六；官方期限 2 月 20 日
    cal = _cal([("春节", "2025-01-28", "2025-02-04")], ["2025-01-26", "2025-02-08"])
    assert cal.long_holiday_days_in_window(2025, 2) == 4
    assert cal.compute_deadline(2025, 2) == date(2025, 2, 20)


def test_rule_matches_2025_october():
    # 2025 年国庆中秋 10/1-8；官方期限 10 月 27 日
    cal = _cal([("国庆节、中秋节", "2025-10-01", "2025-10-08")], ["2025-09-28", "2025-10-11"])
    assert cal.compute_deadline(2025, 10) == date(2025, 10, 27)


def test_unknown_year_only_weekends(cal):
    dl = cal.filing_deadline(2030, 6)  # 2030-06-15 周六
    assert dl.source == COMPUTED
    assert dl.date == date(2030, 6, 17)
    assert "缺少" in dl.note


def test_is_workday_adjusted_weekend(cal):
    assert cal.is_workday(date(2026, 2, 14))  # 周六调休上班
    assert not cal.is_workday(date(2026, 2, 16))  # 春节
    assert not cal.is_workday(date(2026, 3, 14))  # 普通周六
    assert cal.is_workday(date(2026, 3, 13))


def test_next_and_prev_workday_across_holiday(cal):
    assert cal.next_workday(date(2026, 9, 30)) == date(2026, 10, 8)
    assert cal.prev_workday(date(2026, 10, 8)) == date(2026, 9, 30)
    assert cal.next_workday(date(2026, 10, 9)) == date(2026, 10, 10)  # 调休周六
    with pytest.raises(ValueError):
        cal.next_workday(date(2026, 1, 1), 0)


def test_workdays_until(cal):
    today = date(2026, 12, 10)  # 周四
    assert cal.workdays_until(today, today) == 0
    assert cal.workdays_until(today, date(2026, 12, 11)) == 1
    assert cal.workdays_until(today, date(2026, 12, 14)) == 2  # 跨周末
    assert cal.workdays_until(today, date(2026, 12, 15)) == 3
    assert cal.workdays_until(date(2026, 12, 16), date(2026, 12, 15)) == -1
    # 周六看周五到期：过期，至少算 1
    assert cal.workdays_until(date(2026, 12, 12), date(2026, 12, 11)) == -1
    # 跨国庆长假
    assert cal.workdays_until(date(2026, 9, 30), date(2026, 10, 9)) == 2
