"""每户每月清单生成（纯逻辑）。

输入客户的事项配置和申报月，输出该月应有的事项。写库由 services 层负责，
按 (客户, 申报月, 事项键) 唯一，重复生成不会重复，也不覆盖已改的状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from . import due_rules
from .calendar import WorkCalendar
from .periods import MONTH, PERIOD_NAMES, WorkMonth, applies, belong_period

COLLECT = "collect"
BOOKKEEP = "bookkeep"
FILE = "file"
CLOSE = "close"

CATEGORIES = (COLLECT, BOOKKEEP, FILE, CLOSE)
CATEGORY_NAMES = {COLLECT: "资料", BOOKKEEP: "记账", FILE: "报税", CLOSE: "结账"}

DEFAULT_RULES = {
    COLLECT: "day:5",
    BOOKKEEP: "deadline-3wd",
    FILE: "deadline",
    CLOSE: "month_end",
}


@dataclass(frozen=True)
class ItemConfig:
    """客户的一项配置。item_type 为 collect（ref_code 是资料类别）或 file（ref_code 是税种）。"""

    item_type: str
    ref_code: str
    ref_name: str
    period: str = MONTH
    due_rule: str | None = None
    annual_month: int | None = None
    active_from: str | None = None  # 申报月，含
    active_to: str | None = None  # 申报月，含


@dataclass(frozen=True)
class ClientConfig:
    client_id: int
    active: bool
    items: tuple[ItemConfig, ...]
    service_start: str | None = None  # 申报月
    service_end: str | None = None
    bookkeep_rule: str | None = None
    close_rule: str | None = None


@dataclass(frozen=True)
class TaskSpec:
    client_id: int
    work_month: str
    belong_period: str
    category: str
    item_key: str
    title: str
    due_date: date
    sort: int


def _in_range(wm: WorkMonth, start: str | None, end: str | None) -> bool:
    if start and wm < WorkMonth.parse(start):
        return False
    if end and wm > WorkMonth.parse(end):
        return False
    return True


def generate(client: ClientConfig, wm: WorkMonth, cal: WorkCalendar,
             defaults: dict[str, str] | None = None) -> list[TaskSpec]:
    rules = dict(DEFAULT_RULES)
    if defaults:
        rules.update({k: v for k, v in defaults.items() if v})
    if not client.active or not _in_range(wm, client.service_start, client.service_end):
        return []

    specs: list[TaskSpec] = []
    wm_s = str(wm)
    month_belong = belong_period(MONTH, wm)

    sort = 0
    for item in client.items:
        if item.item_type != COLLECT:
            continue
        if not _in_range(wm, item.active_from, item.active_to):
            continue
        if not applies(item.period, wm, item.annual_month):
            continue
        sort += 1
        specs.append(TaskSpec(
            client.client_id, wm_s, belong_period(item.period, wm), COLLECT,
            f"collect:{item.ref_code}", f"催资料：{item.ref_name}",
            due_rules.due_date(item.due_rule or rules[COLLECT], wm, cal), sort,
        ))

    specs.append(TaskSpec(
        client.client_id, wm_s, month_belong, BOOKKEEP, "bookkeep", "记账",
        due_rules.due_date(client.bookkeep_rule or rules[BOOKKEEP], wm, cal), 100,
    ))

    sort = 200
    for item in client.items:
        if item.item_type != FILE:
            continue
        if not _in_range(wm, item.active_from, item.active_to):
            continue
        if not applies(item.period, wm, item.annual_month):
            continue
        sort += 1
        title = item.ref_name
        if item.period != "year":
            title = f"{item.ref_name}（{PERIOD_NAMES[item.period]}报）"
        specs.append(TaskSpec(
            client.client_id, wm_s, belong_period(item.period, wm), FILE,
            f"file:{item.ref_code}", title,
            due_rules.due_date(item.due_rule or rules[FILE], wm, cal), sort,
        ))

    specs.append(TaskSpec(
        client.client_id, wm_s, month_belong, CLOSE, "close", "结账归档",
        due_rules.due_date(client.close_rule or rules[CLOSE], wm, cal), 900,
    ))
    return specs
