from datetime import date

import pytest

from daizhang.core import due_rules
from daizhang.core.calendar import builtin_calendar
from daizhang.core.generator import (
    BOOKKEEP,
    CLOSE,
    COLLECT,
    FILE,
    ClientConfig,
    ItemConfig,
    generate,
)
from daizhang.core.periods import WorkMonth, applies, belong_label, belong_period


@pytest.fixture(scope="module")
def cal():
    return builtin_calendar()


# ---------- 申报月、所属期 ----------


def test_workmonth_parse_and_add():
    wm = WorkMonth.parse("2026-12")
    assert str(wm.add(1)) == "2027-01"
    assert str(wm.add(-12)) == "2025-12"
    assert wm.label == "2026年12月"
    for bad in ["2026-13", "2026-1", "26-01", "abc"]:
        with pytest.raises(ValueError):
            WorkMonth.parse(bad)


def test_belong_period():
    assert belong_period("month", WorkMonth(2027, 1)) == "2026-12"
    assert belong_period("quarter", WorkMonth(2027, 1)) == "2026-Q4"
    assert belong_period("quarter", WorkMonth(2026, 4)) == "2026-Q1"
    assert belong_period("year", WorkMonth(2027, 5)) == "2026"
    assert belong_label("2026-Q4") == "2026年第4季度"
    assert belong_label("2026-11") == "2026年11月"
    assert belong_label("2026") == "2026年度"


def test_applies():
    assert applies("month", WorkMonth(2026, 2))
    assert [m for m in range(1, 13) if applies("quarter", WorkMonth(2026, m))] == [1, 4, 7, 10]
    assert [m for m in range(1, 13) if applies("year", WorkMonth(2026, m), 5)] == [5]
    assert [m for m in range(1, 13) if applies("year", WorkMonth(2026, m), 3)] == [3]


# ---------- 截止规则 ----------


def test_due_rules(cal):
    wm = WorkMonth(2026, 12)
    assert due_rules.due_date("deadline", wm, cal) == date(2026, 12, 15)
    assert due_rules.due_date("deadline-3wd", wm, cal) == date(2026, 12, 10)
    assert due_rules.due_date("deadline+2wd", wm, cal) == date(2026, 12, 17)
    assert due_rules.due_date("deadline-0wd", wm, cal) == date(2026, 12, 15)
    assert due_rules.due_date("day:5", wm, cal) == date(2026, 12, 4)  # 12/5 周六，提前
    assert due_rules.due_date("month_end", wm, cal) == date(2026, 12, 31)
    assert due_rules.due_date("month_end", WorkMonth(2027, 1), cal) == date(2027, 1, 31)  # 周日，调休上班
    assert due_rules.due_date("month_end", WorkMonth(2027, 2), cal) == date(2027, 2, 26)  # 2/28 周日，提前
    assert due_rules.due_date("fixed:05-31", WorkMonth(2026, 5), cal) == date(2026, 6, 1)  # 5/31 周日顺延


def test_due_rule_deadline_minus_across_holiday(cal):
    # 2026 年 10 月期限 10/26（周一），前 3 个工作日跨周末
    assert due_rules.due_date("deadline-3wd", WorkMonth(2026, 10), cal) == date(2026, 10, 21)


def test_due_rule_day_in_holiday(cal):
    # 2026-10-05 在国庆假期内，提前到 9/30
    assert due_rules.due_date("day:5", WorkMonth(2026, 10), cal) == date(2026, 9, 30)


@pytest.mark.parametrize("bad", ["", "deadline-3", "day:0", "day:31", "fixed:02-30", "tomorrow"])
def test_due_rule_invalid(bad):
    with pytest.raises(due_rules.RuleError):
        due_rules.validate(bad)


def test_due_rule_describe():
    assert due_rules.describe("deadline") == "申报截止日"
    assert due_rules.describe("deadline-3wd") == "申报截止日前 3 个工作日"
    assert due_rules.describe("day:5") == "每月 5 日"
    assert due_rules.describe("fixed:05-31") == "5 月 31 日"


# ---------- 清单生成 ----------


def _small_quarterly(client_id=1, **kw):
    items = (
        ItemConfig("collect", "bank", "银行流水"),
        ItemConfig("collect", "invoice_in", "进项发票"),
        ItemConfig("file", "vat", "增值税", "quarter"),
        ItemConfig("file", "iit", "个人所得税（扣缴）", "month"),
        ItemConfig("file", "cit_q", "企业所得税（季度预缴）", "quarter"),
        ItemConfig("file", "cit_y", "企业所得税年度汇算", "year", "fixed:05-31", 5),
    )
    return ClientConfig(client_id, True, items, **kw)


def test_generate_quarter_month(cal):
    specs = generate(_small_quarterly(), WorkMonth(2027, 1), cal)
    keys = [s.item_key for s in specs]
    assert keys == [
        "collect:bank", "collect:invoice_in", "bookkeep",
        "file:vat", "file:iit", "file:cit_q", "close",
    ]
    by_key = {s.item_key: s for s in specs}
    assert by_key["file:vat"].belong_period == "2026-Q4"
    assert by_key["file:vat"].title == "增值税（季报）"
    assert by_key["file:iit"].belong_period == "2026-12"
    assert by_key["file:vat"].due_date == date(2027, 1, 20)
    assert by_key["bookkeep"].due_date == date(2027, 1, 15)
    assert by_key["collect:bank"].due_date == date(2027, 1, 5)
    assert {s.category for s in specs} == {COLLECT, BOOKKEEP, FILE, CLOSE}


def test_generate_non_quarter_month_skips_quarterly(cal):
    keys = [s.item_key for s in generate(_small_quarterly(), WorkMonth(2026, 12), cal)]
    assert "file:vat" not in keys and "file:cit_q" not in keys
    assert "file:iit" in keys


def test_generate_annual_in_may(cal):
    specs = {s.item_key: s for s in generate(_small_quarterly(), WorkMonth(2026, 5), cal)}
    assert specs["file:cit_y"].belong_period == "2025"
    assert specs["file:cit_y"].due_date == date(2026, 6, 1)
    assert specs["file:cit_y"].title == "企业所得税年度汇算"


def test_generate_paused_or_out_of_service(cal):
    paused = ClientConfig(1, False, _small_quarterly().items)
    assert generate(paused, WorkMonth(2026, 12), cal) == []
    later = _small_quarterly(service_start="2027-02")
    assert generate(later, WorkMonth(2027, 1), cal) == []
    assert generate(later, WorkMonth(2027, 2), cal)
    ended = _small_quarterly(service_end="2026-11")
    assert generate(ended, WorkMonth(2026, 12), cal) == []


def test_generate_item_active_range(cal):
    # 小规模转一般纳税人：增值税从 2027-02 起按月
    items = (
        ItemConfig("file", "vat", "增值税", "quarter", active_to="2027-01"),
        ItemConfig("file", "vat_m", "增值税", "month", active_from="2027-02"),
    )
    c = ClientConfig(1, True, items)
    assert [s.item_key for s in generate(c, WorkMonth(2027, 1), cal) if s.category == FILE] == ["file:vat"]
    assert [s.item_key for s in generate(c, WorkMonth(2027, 2), cal) if s.category == FILE] == ["file:vat_m"]


def test_generate_custom_rules(cal):
    c = _small_quarterly(bookkeep_rule="day:10", close_rule="deadline+2wd")
    specs = {s.item_key: s for s in generate(c, WorkMonth(2026, 12), cal, {"collect": "day:3"})}
    assert specs["bookkeep"].due_date == date(2026, 12, 10)
    assert specs["close"].due_date == date(2026, 12, 17)
    assert specs["collect:bank"].due_date == date(2026, 12, 3)


def test_generate_unique_keys(cal):
    for m in range(1, 13):
        specs = generate(_small_quarterly(), WorkMonth(2026, m), cal)
        keys = [s.item_key for s in specs]
        assert len(keys) == len(set(keys))
