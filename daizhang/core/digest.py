"""每日待办摘要：已过期、今天到期、未来几个工作日到期。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from html import escape


def cn_date(d: date) -> str:
    """2026年12月10日。不用 strftime 拼中文：Windows 上 Python 3.11 会报 UnicodeEncodeError。"""
    return f"{d:%Y}年{d:%m}月{d:%d}日"


@dataclass(frozen=True)
class DigestItem:
    client: str
    title: str
    belong_period: str
    due_date: date
    status_name: str
    days_left: int  # 负数为已过期


@dataclass
class Digest:
    recipient: str
    today: date
    overdue: list[DigestItem] = field(default_factory=list)
    due_today: list[DigestItem] = field(default_factory=list)
    upcoming: list[DigestItem] = field(default_factory=list)
    firm_name: str = ""

    @property
    def total(self) -> int:
        return len(self.overdue) + len(self.due_today) + len(self.upcoming)

    @property
    def is_empty(self) -> bool:
        return self.total == 0

    @property
    def subject(self) -> str:
        parts = []
        if self.overdue:
            parts.append(f"过期 {len(self.overdue)}")
        if self.due_today:
            parts.append(f"今天到期 {len(self.due_today)}")
        if self.upcoming:
            parts.append(f"近期 {len(self.upcoming)}")
        head = f"{self.today:%m}月{self.today:%d}日待办"
        return f"{head}：{'，'.join(parts)}" if parts else head

    def sections(self):
        return [
            ("已过期", self.overdue),
            ("今天到期", self.due_today),
            ("近期到期", self.upcoming),
        ]

    def to_text(self) -> str:
        lines = [f"{self.recipient}，你好：", "", f"{cn_date(self.today)} 待办如下。", ""]
        for name, items in self.sections():
            if not items:
                continue
            lines.append(f"【{name}】{len(items)} 项")
            for it in items:
                lines.append(f"  {it.due_date:%m-%d}  {it.client}  {it.title}（{it.belong_period}）  {it.status_name}")
            lines.append("")
        if self.firm_name:
            lines.append(self.firm_name)
        lines.append("代账月结工作台")
        return "\n".join(lines)

    def to_html(self) -> str:
        parts = [
            '<div style="font-family:-apple-system,Segoe UI,Microsoft YaHei,sans-serif;font-size:14px;color:#1f2329">',
            f"<p>{escape(self.recipient)}，你好：</p>",
            f"<p>{cn_date(self.today)} 待办如下。</p>",
        ]
        colors = {"已过期": "#d83931", "今天到期": "#d83931", "近期到期": "#c27c0e"}
        for name, items in self.sections():
            if not items:
                continue
            parts.append(f'<h3 style="font-size:15px;margin:18px 0 6px;color:{colors[name]}">'
                         f"{name}（{len(items)} 项）</h3>")
            parts.append('<table style="border-collapse:collapse;width:100%">')
            parts.append('<tr style="background:#f5f6f7;text-align:left">'
                         + "".join(f'<th style="padding:6px 8px;border:1px solid #e5e6eb">{h}</th>'
                                   for h in ("截止", "客户", "事项", "所属期", "状态"))
                         + "</tr>")
            for it in items:
                cells = (f"{it.due_date:%m-%d}", it.client, it.title, it.belong_period, it.status_name)
                parts.append("<tr>" + "".join(
                    f'<td style="padding:6px 8px;border:1px solid #e5e6eb">{escape(c)}</td>' for c in cells
                ) + "</tr>")
            parts.append("</table>")
        sign = escape(self.firm_name) + "<br>" if self.firm_name else ""
        parts.append(f'<p style="color:#8f959e;margin-top:20px">{sign}代账月结工作台</p></div>')
        return "".join(parts)


def build(recipient: str, today: date, items: list[DigestItem], lookahead_workdays: int,
          firm_name: str = "") -> Digest:
    d = Digest(recipient=recipient, today=today, firm_name=firm_name)
    for it in sorted(items, key=lambda x: (x.due_date, x.client, x.title)):
        if it.due_date < today:
            d.overdue.append(it)
        elif it.due_date == today:
            d.due_today.append(it)
        elif 0 < it.days_left <= lookahead_workdays:
            d.upcoming.append(it)
    return d
