"""催资料：文案、发邮件给客户、自动催。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import clock, services
from .core.generator import COLLECT
from .core.periods import WorkMonth, belong_label
from .core.status import DOING, TODO
from .models import Client, NotifyLog, Task, User
from .notify import EmailNotifier, NotifyError, SmtpConfig

DEFAULT_TEMPLATE = services.DEFAULT_SETTINGS["remind_template"]
PLACEHOLDERS = ("客户", "所属期", "缺少", "截止", "链接", "机构")
CHANNEL = "client_email"


@dataclass
class Pending:
    client: Client
    missing: list[Task]

    @property
    def due(self) -> date:
        return min(t.due_date for t in self.missing)

    @property
    def belong(self) -> str:
        return self.missing[0].belong_period

    @property
    def names(self) -> list[str]:
        return [t.title.replace("催资料：", "") for t in self.missing]


def render(template: str, *, client: str, belong: str, missing: list[str], due: date, link: str, firm: str,
           today: date | None = None) -> str:
    """{截止} 显示为"在12月4日前"；已过截止日显示为"尽快"。"""
    text = template or DEFAULT_TEMPLATE
    today = today or clock.today()
    values = {
        "客户": client,
        "所属期": belong_label(belong),
        "缺少": "、".join(missing) if missing else "（暂无）",
        "截止": f"在{due.month}月{due.day}日前" if due >= today else "尽快",
        "链接": link,
        "机构": firm,
    }
    for k, v in values.items():
        text = text.replace("{" + k + "}", v)
    return text.strip()


def template_problem(template: str) -> str | None:
    if "{链接}" not in template:
        return "文案里要有 {链接}"
    return None


def pending_clients(s: Session, user: User, wm: WorkMonth) -> list[Pending]:
    """这个月还有资料没交的客户（会计只看自己的），按最早截止排序。"""
    q = (select(Task).join(Client).where(Task.work_month == str(wm), Task.category == COLLECT,
                                         Task.status.in_((TODO, DOING)), Client.status == "active")
         .order_by(Client.code, Task.sort))
    if not user.is_admin:
        q = q.where(Client.owner_user_id == user.id)
    by_client: dict[int, Pending] = {}
    for t in s.scalars(q):
        by_client.setdefault(t.client_id, Pending(t.client, [])).missing.append(t)
    return sorted(by_client.values(), key=lambda p: (p.due, p.client.code))


def is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def message_for(s: Session, p: Pending, wm: WorkMonth, *, user: User | None, secret: str, base_url: str,
                link_days: int) -> tuple[str, str]:
    """拼催资料文案，必要时生成链接。返回 (文案, 链接)。"""
    _link, token, _new = services.get_or_create_link(s, p.client, wm, user, link_days, secret)
    url = f"{base_url.rstrip('/')}/u/{token}"
    st = services.get_settings(s)
    text = render(st["remind_template"], client=p.client.name, belong=p.belong, missing=p.names, due=p.due,
                  link=url, firm=st["firm_name"])
    return text, url


def _log(s: Session, client: Client, wm: WorkMonth, user: User | None, status: str, detail: str) -> None:
    s.add(NotifyLog(user_id=user.id if user else None, client_id=client.id, work_month=str(wm), channel=CHANNEL,
                    sent_at=clock.now(), status=status, detail=detail))


def send_email(s: Session, p: Pending, wm: WorkMonth, *, user: User | None, secret: str, base_url: str,
               link_days: int) -> str:
    """给客户联系人发催资料邮件。失败抛 NotifyError，并记日志。"""
    c = p.client
    if not c.contact_email:
        raise NotifyError(f"{c.display_name} 没有填写联系邮箱")
    if is_local_url(base_url):
        raise NotifyError("链接是本机地址，客户打不开。请在配置里填写对外访问地址（base_url）")
    st = services.get_settings(s)
    text, _ = message_for(s, p, wm, user=user, secret=secret, base_url=base_url, link_days=link_days)
    firm = st["firm_name"] or "代账月结工作台"
    subject = f"{belong_label(p.belong)}账务资料请上传（{c.display_name}）"
    try:
        EmailNotifier(SmtpConfig.from_settings(st)).send_mail(c.contact_name or c.name, c.contact_email, subject,
                                                              text, from_name=firm)
    except NotifyError as e:
        _log(s, c, wm, user, "failed", str(e))
        raise
    _log(s, c, wm, user, "sent", f"发到 {c.contact_email}")
    services.audit(s, user, "发催资料邮件", c.code, f"{wm} → {c.contact_email}")
    return c.contact_email


def sent_today(s: Session, client_id: int, today: date) -> bool:
    n = s.scalar(select(func.count()).select_from(NotifyLog).where(
        NotifyLog.client_id == client_id, NotifyLog.channel == CHANNEL, NotifyLog.status == "sent",
        func.date(NotifyLog.sent_at) == today.isoformat()))
    return bool(n)


def remind_days(st: dict[str, str]) -> list[int]:
    out = []
    for part in st.get("client_remind_days", "").replace("，", ",").split(","):
        part = part.strip()
        if part.isdigit() and 1 <= int(part) <= 28:
            out.append(int(part))
    return sorted(set(out))


def is_remind_day(s: Session, today: date) -> bool:
    """今天是不是设定的催资料日（设定日不是工作日时，顺延到下一个工作日）。"""
    cal = services.load_calendar(s)
    st = services.get_settings(s)
    return any(cal.on_or_after(date(today.year, today.month, d)) == today for d in remind_days(st))


@dataclass
class AutoResult:
    client: str
    status: str  # sent / failed / skipped
    detail: str


def auto_remind(s: Session, *, secret: str, base_url: str, link_days: int,
                today: date | None = None) -> list[AutoResult]:
    """自动催资料：开了总开关、今天是催资料日、客户开了自动催、资料没齐、今天没发过。"""
    today = today or clock.today()
    st = services.get_settings(s)
    if st.get("client_remind_enabled") != "1" or not is_remind_day(s, today):
        return []
    wm = WorkMonth(today.year, today.month)
    admin = s.scalar(select(User).where(User.role == "admin", User.active.is_(True)).order_by(User.id))
    if admin is None:
        return []
    results = []
    for p in pending_clients(s, admin, wm):
        c = p.client
        if not c.remind_enabled:
            continue
        if sent_today(s, c.id, today):
            results.append(AutoResult(c.display_name, "skipped", "今天已发过"))
            continue
        if not c.contact_email:
            results.append(AutoResult(c.display_name, "skipped", "没有联系邮箱"))
            continue
        try:
            to = send_email(s, p, wm, user=None, secret=secret, base_url=base_url, link_days=link_days)
            results.append(AutoResult(c.display_name, "sent", to))
        except NotifyError as e:
            results.append(AutoResult(c.display_name, "failed", str(e)))
    s.flush()
    return results
