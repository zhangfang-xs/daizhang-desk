"""定时任务与导出：每日待办推送、月末汇总。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import clock, services
from .core import digest as digest_mod
from .core.export_xlsx import Sheet, build_workbook
from .core.generator import BOOKKEEP, CATEGORY_NAMES, CLOSE, COLLECT, FILE
from .core.periods import WorkMonth, belong_label
from .core.status import CLOSED, COLOR_NAMES, STATUS_NAMES, is_overdue
from .models import Client, DocKind, Document, NotifyLog, Task, User
from .notify import CHANNELS, NotifyError, Recipient, channel_list, make_notifier

TAXPAYER_NAMES = {"small": "小规模纳税人", "general": "一般纳税人", "individual": "个体工商户"}


# ---------- 每日待办 ----------


@dataclass
class NotifyOutcome:
    user: str
    status: str  # sent / failed / skipped / dry-run
    detail: str
    channel: str = ""


def digest_for_user(s: Session, user: User, today: date) -> digest_mod.Digest:
    st = services.get_settings(s)
    lookahead = int(st["notify_lookahead"])
    cal = services.load_calendar(s)
    q = (select(Task).join(Client).where(Task.status.not_in(CLOSED), Client.status == "active",
                                         Task.due_date <= cal.next_workday(today, max(lookahead, 1))))
    if user.is_admin:
        q = q.where(or_(Client.owner_user_id == user.id, Client.owner_user_id.is_(None)))
    else:
        q = q.where(Client.owner_user_id == user.id)
    items = [
        digest_mod.DigestItem(t.client.display_name, t.title, belong_label(t.belong_period), t.due_date,
                              STATUS_NAMES[t.status], cal.workdays_until(today, t.due_date))
        for t in s.scalars(q)
    ]
    return digest_mod.build(user.display_name, today, items, lookahead, st["firm_name"])


def _recipient(user: User) -> Recipient:
    return Recipient(user.display_name, user.email, wecom_id=user.wecom_id or "", feishu_id=user.feishu_id or "")


def send_daily_digests(s: Session, today: date | None = None, dry_run: bool = False,
                       only_user_id: int | None = None, channels: list[str] | None = None) -> list[NotifyOutcome]:
    """给每位开启推送的账号按所有已开渠道发当天待办。"""
    today = today or clock.today()
    st = services.get_settings(s)
    outcomes: list[NotifyOutcome] = []
    notifiers = []
    for ch in channels or channel_list(st):
        try:
            notifiers.append(make_notifier(st, ch))
        except NotifyError as e:
            outcomes.append(NotifyOutcome("-", "failed", str(e), ch))
    q = select(User).where(User.active.is_(True), User.notify_enabled.is_(True)).order_by(User.id)
    if only_user_id is not None:
        q = select(User).where(User.id == only_user_id)
    for user in s.scalars(q):
        d = digest_for_user(s, user, today)
        recipient = _recipient(user)
        for notifier in notifiers:
            if d.is_empty:
                o = NotifyOutcome(user.display_name, "skipped", "今天没有待办", notifier.channel)
            elif problem := notifier.can_send_to(recipient):
                o = NotifyOutcome(user.display_name, "skipped", problem, notifier.channel)
            elif dry_run:
                o = NotifyOutcome(user.display_name, "dry-run", d.subject, notifier.channel)
            else:
                try:
                    notifier.send(recipient, d)
                    o = NotifyOutcome(user.display_name, "sent", d.subject, notifier.channel)
                except NotifyError as e:
                    o = NotifyOutcome(user.display_name, "failed", str(e), notifier.channel)
            outcomes.append(o)
            if not dry_run:
                s.add(NotifyLog(user_id=user.id, channel=notifier.channel, sent_at=clock.now(),
                                status=o.status, detail=o.detail))
    s.flush()
    return outcomes


def send_test(s: Session, to_user: User, channel: str) -> str:
    """按某个渠道给自己发一条测试消息。"""
    st = services.get_settings(s)
    notifier = make_notifier(st, channel)
    d = digest_mod.Digest(recipient=to_user.display_name, today=clock.today(), firm_name=st["firm_name"])
    d.upcoming.append(digest_mod.DigestItem("测试客户（示例）", "这是一条测试消息", "-", clock.today(),
                                            "未开始", 1))
    r = _recipient(to_user)
    problem = notifier.can_send_to(r)
    if problem:
        raise NotifyError(problem)
    notifier.send(r, d)
    return f"已发到 {to_user.email}" if channel == "email" else f"已发到{CHANNELS.get(channel, channel)}"


def send_test_email(s: Session, to_user: User) -> str:
    return send_test(s, to_user, "email")


# ---------- 月末汇总 ----------


def _summary_status(tasks: list[Task]) -> str:
    if not tasks:
        return "-"
    done = sum(1 for t in tasks if t.status in CLOSED)
    if done == len(tasks):
        return "已完成"
    return f"{done}/{len(tasks)}"


def _summary_color(tasks: list[Task], today: date) -> str:
    if not tasks:
        return ""
    if all(t.status in CLOSED for t in tasks):
        return "green"
    if any(is_overdue(t.status, t.due_date, today) for t in tasks):
        return "red"
    return "yellow"


def export_month(s: Session, user: User, wm: WorkMonth, today: date | None = None) -> tuple[str, bytes]:
    today = today or clock.today()
    rows = services.board(s, user, wm, today)
    rows.sort(key=lambda r: r.client.code)
    doc_names = {d.code: d.name for d in s.scalars(select(DocKind))}
    users = {u.id: u.display_name for u in s.scalars(select(User))}

    summary = Sheet("汇总", ["客户编号", "客户", "纳税人类型", "负责会计", "资料", "记账", "报税", "结账",
                            "总体", "最后完成时间"])
    detail = Sheet("明细", ["客户编号", "客户", "类别", "事项", "所属期", "截止日", "状态", "完成人",
                           "完成时间", "备注"])
    overdue = Sheet("逾期", ["客户编号", "客户", "事项", "所属期", "截止日", "状态", "超期说明"])
    docs = Sheet("资料清单", ["客户编号", "客户", "所属期", "类别", "文件名", "大小(KB)", "来源", "上传时间"])

    for r in rows:
        c = r.client
        tasks_by_cat = {cat: [tv.task for tv in r.cells[cat].tasks] for cat in (COLLECT, BOOKKEEP, FILE, CLOSE)}
        all_tasks = [t for ts in tasks_by_cat.values() for t in ts]
        if not all_tasks:
            continue
        cats = [tasks_by_cat[k] for k in (COLLECT, BOOKKEEP, FILE, CLOSE)]
        done_times = [t.done_at for t in all_tasks if t.done_at]
        overall = "已完成" if all(t.status in CLOSED for t in all_tasks) else COLOR_NAMES.get(r.color, "")
        summary.rows.append([c.code, c.name, TAXPAYER_NAMES.get(c.taxpayer_type, c.taxpayer_type),
                             c.owner.display_name if c.owner else "",
                             *[_summary_status(ts) for ts in cats], overall,
                             max(done_times).strftime("%Y-%m-%d %H:%M") if done_times else ""])
        summary.colors.append({4 + i: _summary_color(ts, today) for i, ts in enumerate(cats)}
                              | {8: r.color if r.color in ("red", "yellow", "green", "grey") else ""})
        for t in all_tasks:
            col = "green" if t.status in CLOSED else ("red" if is_overdue(t.status, t.due_date, today) else "")
            detail.rows.append([c.code, c.name, CATEGORY_NAMES[t.category], t.title,
                                belong_label(t.belong_period), t.due_date, STATUS_NAMES[t.status],
                                users.get(t.done_by, "") if t.done_by else "",
                                t.done_at.strftime("%Y-%m-%d %H:%M") if t.done_at else "", t.note])
            detail.colors.append({6: col})
            late = (t.done_at and t.done_at.date() > t.due_date)
            if is_overdue(t.status, t.due_date, today) or late:
                note = "完成晚于截止日" if late else f"已过期，截至 {today:%Y-%m-%d} 未完成"
                overdue.rows.append([c.code, c.name, t.title, belong_label(t.belong_period), t.due_date,
                                     STATUS_NAMES[t.status], note])
                overdue.colors.append({5: "red"})

    visible_ids = [r.client.id for r in rows]
    if visible_ids:
        q = (select(Document).where(Document.work_month == str(wm), Document.client_id.in_(visible_ids),
                                    Document.deleted_at.is_(None))
             .order_by(Document.client_id, Document.uploaded_at))
        for d in s.scalars(q):
            docs.rows.append([d.client.code, d.client.name, belong_label(d.belong_period),
                              doc_names.get(d.doc_kind, d.doc_kind), d.original_name,
                              round(d.size / 1024, 1), "客户上传" if d.source == "link" else "会计上传",
                              d.uploaded_at.strftime("%Y-%m-%d %H:%M")])

    st = services.get_settings(s)
    firm = f"{st['firm_name']} " if st["firm_name"] else ""
    title = f"{firm}{wm.label}申报月 月结汇总（导出时间 {clock.now():%Y-%m-%d %H:%M}）"
    data = build_workbook([summary, detail, docs, overdue], title)
    return f"代账月结汇总_{wm}.xlsx", data
