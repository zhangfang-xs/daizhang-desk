"""事项状态与红黄绿判定。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .calendar import WorkCalendar

TODO = "todo"
DOING = "doing"
RECEIVED = "received"  # 客户已上传，待会计核对
DONE = "done"
NA = "na"

STATUSES = (TODO, DOING, RECEIVED, DONE, NA)
STATUS_NAMES = {
    TODO: "未开始",
    DOING: "进行中",
    RECEIVED: "已收到待核对",
    DONE: "已完成",
    NA: "本月不适用",
}
CLOSED = (DONE, NA)

GREEN = "green"
YELLOW = "yellow"
RED = "red"
GREY = "grey"

COLOR_NAMES = {GREEN: "已完成", YELLOW: "临近", RED: "紧急", GREY: "未到期"}
_RANK = {GREEN: 0, GREY: 1, YELLOW: 2, RED: 3}


@dataclass(frozen=True)
class Thresholds:
    red: int = 2  # 离截止 ≤ 这么多个工作日标红
    yellow: int = 5  # 离截止 ≤ 这么多个工作日标黄

    def __post_init__(self) -> None:
        if self.red < 0 or self.yellow < self.red:
            raise ValueError("阈值应满足 0 ≤ 红 ≤ 黄")


def color(status: str, due: date, today: date, cal: WorkCalendar,
          th: Thresholds = Thresholds()) -> str:
    if status in CLOSED:
        return GREEN
    left = cal.workdays_until(today, due)
    if left <= th.red:
        return RED
    if left <= th.yellow:
        return YELLOW
    return GREY


def worst(colors) -> str:
    """多条事项合起来的颜色：取最差的。没有事项算绿。"""
    result = GREEN
    for c in colors:
        if _RANK[c] > _RANK[result]:
            result = c
    return result


def is_overdue(status: str, due: date, today: date) -> bool:
    return status not in CLOSED and today > due
