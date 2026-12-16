from datetime import date

import pytest

from daizhang.core.calendar import builtin_calendar
from daizhang.core.status import (
    DONE,
    GREEN,
    GREY,
    NA,
    RECEIVED,
    RED,
    TODO,
    YELLOW,
    Thresholds,
    color,
    is_overdue,
    worst,
)

CAL = builtin_calendar()
DUE = date(2026, 12, 15)  # 周二


@pytest.mark.parametrize(
    "today, expected",
    [
        (date(2026, 12, 1), GREY),     # 还有 10 个工作日
        (date(2026, 12, 7), GREY),     # 6 个工作日
        (date(2026, 12, 8), YELLOW),   # 正好 5 个工作日
        (date(2026, 12, 10), YELLOW),  # 3 个工作日
        (date(2026, 12, 11), RED),     # 正好 2 个工作日
        (date(2026, 12, 15), RED),     # 当天
        (date(2026, 12, 16), RED),     # 过期
    ],
)
def test_color_boundaries(today, expected):
    assert color(TODO, DUE, today, CAL) == expected


def test_closed_is_green_even_if_overdue():
    assert color(DONE, DUE, date(2027, 1, 1), CAL) == GREEN
    assert color(NA, DUE, date(2027, 1, 1), CAL) == GREEN


def test_received_still_needs_attention():
    assert color(RECEIVED, DUE, date(2026, 12, 15), CAL) == RED


def test_weekend_counts_as_nothing():
    # 12/12 周六，离 12/15 只有 1 个工作日（12/14 周一）+ 当天 = 2 → 红
    assert color(TODO, DUE, date(2026, 12, 12), CAL) == RED


def test_custom_thresholds():
    th = Thresholds(red=0, yellow=1)
    assert color(TODO, DUE, date(2026, 12, 14), CAL, th) == YELLOW
    assert color(TODO, DUE, date(2026, 12, 11), CAL, th) == GREY
    with pytest.raises(ValueError):
        Thresholds(red=3, yellow=2)


def test_worst():
    assert worst([]) == GREEN
    assert worst([GREEN, GREY]) == GREY
    assert worst([GREY, YELLOW, GREEN]) == YELLOW
    assert worst([YELLOW, RED]) == RED


def test_is_overdue():
    assert is_overdue(TODO, DUE, date(2026, 12, 16))
    assert not is_overdue(TODO, DUE, DUE)
    assert not is_overdue(DONE, DUE, date(2026, 12, 16))
