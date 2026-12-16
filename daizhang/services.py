"""业务层：读写数据库，调用 core 里的纯逻辑。"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from importlib import resources
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from . import clock
from .core import due_rules, generator, uploads
from .core.calendar import Holiday, WorkCalendar, load_builtin_years
from .core.periods import MONTH, WorkMonth, belong_period
from .core.status import (
    CLOSED,
    DOING,
    DONE,
    GREEN,
    RECEIVED,
    STATUSES,
    TODO,
    Thresholds,
    color,
    worst,
)
from .models import (
    AuditLog,
    Client,
    ClientItem,
    DocKind,
    Document,
    HolidayRow,
    Setting,
    Task,
    TaxDeadline,
    TaxKind,
    Template,
    UploadLink,
    User,
)
from .security import hash_password, verify_password

# ---------- 设置 ----------

DEFAULT_SETTINGS = {
    "firm_name": "",
    "th_red": "2",
    "th_yellow": "5",
    "rule_collect": "day:5",
    "rule_bookkeep": "deadline-3wd",
    "rule_close": "month_end",
    "notify_time": "08:30",
    "notify_lookahead": "3",
    "notify_channels": "email",  # 逗号分隔：email,wecom,feishu
    "upload_notify_enabled": "1",  # 客户上传后马上通知负责会计
    "smtp_host": "",
    "smtp_port": "465",
    "smtp_security": "ssl",  # ssl / starttls / none
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from": "",
    "wecom_webhook": "",
    "feishu_webhook": "",
    "feishu_secret": "",
    "remind_template": (
        "{客户}您好：\n"
        "{所属期}的账务资料还缺：{缺少}。\n"
        "请{截止}通过下面的链接上传（手机可直接拍照）：\n"
        "{链接}\n"
        "{机构}"
    ),
    "client_remind_enabled": "0",
    "client_remind_days": "1,3,5",
    "backup_enabled": "1",
    "backup_keep": "14",
}


def get_settings(s: Session) -> dict[str, str]:
    out = dict(DEFAULT_SETTINGS)
    for row in s.scalars(select(Setting)):
        out[row.key] = row.value
    return out


def set_settings(s: Session, values: dict[str, str]) -> None:
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            raise KeyError(k)
        row = s.get(Setting, k)
        if row is None:
            s.add(Setting(key=k, value=v))
        else:
            row.value = v


def thresholds(settings: dict[str, str]) -> Thresholds:
    return Thresholds(red=int(settings["th_red"]), yellow=int(settings["th_yellow"]))


def default_rules(settings: dict[str, str]) -> dict[str, str]:
    return {
        generator.COLLECT: settings["rule_collect"],
        generator.BOOKKEEP: settings["rule_bookkeep"],
        generator.CLOSE: settings["rule_close"],
    }


def audit(s: Session, user: User | None, action: str, target: str = "", detail: str = "") -> None:
    s.add(AuditLog(user_id=user.id if user else None, action=action, target=target,
                   detail=detail, at=clock.now()))


# ---------- 内置数据 ----------


def load_catalog() -> dict:
    text = resources.files("daizhang").joinpath("data", "catalog.json").read_text(encoding="utf-8")
    return json.loads(text)


def seed(s: Session) -> None:
    """写入内置税种、资料类别、模板、节假日、官方征期。已有的不覆盖。"""
    cat = load_catalog()
    for i, t in enumerate(cat["tax_kinds"]):
        if s.get(TaxKind, t["code"]) is None:
            s.add(TaxKind(code=t["code"], name=t["name"], periods=",".join(t["periods"]),
                          due_rule=t["due_rule"], annual_month=t.get("annual_month"),
                          builtin=True, sort=i))
    for i, d in enumerate(cat["doc_kinds"]):
        if s.get(DocKind, d["code"]) is None:
            s.add(DocKind(code=d["code"], name=d["name"], sort=i))
    for i, t in enumerate(cat["templates"]):
        if s.get(Template, t["code"]) is None:
            s.add(Template(code=t["code"], name=t["name"], taxpayer_type=t["taxpayer_type"],
                           content=json.dumps({"taxes": t["taxes"], "docs": t["docs"]}, ensure_ascii=False),
                           sort=i))
    for y in load_builtin_years():
        import_year(s, y, overwrite=False)
    s.flush()


def import_year(s: Session, y: dict, overwrite: bool) -> str:
    """导入一年的节假日和官方征期（JSON 格式同 data/calendar/*.json）。"""
    year = int(y["year"])
    has_holidays = s.scalar(select(func.count()).select_from(HolidayRow).where(HolidayRow.year == year))
    msgs = []
    if overwrite or not has_holidays:
        s.execute(delete(HolidayRow).where(HolidayRow.year == year))
        src = y.get("holidays_source") or ""
        for h in y.get("holidays", []):
            s.add(HolidayRow(year=year, kind="holiday", name=h["name"],
                             start=date.fromisoformat(h["start"]), end=date.fromisoformat(h["end"]),
                             source=src))
        for w in y.get("workdays", []):
            d = date.fromisoformat(w)
            s.add(HolidayRow(year=year, kind="workday", name="调休上班", start=d, end=d, source=src))
        msgs.append(f"{year} 年节假日 {len(y.get('holidays', []))} 段")
    deadlines = y.get("deadlines") or {}
    src = y.get("deadlines_source") or ""
    n = 0
    for m, d in deadlines.items():
        row = s.scalar(select(TaxDeadline).where(TaxDeadline.year == year, TaxDeadline.month == int(m)))
        if row is None:
            s.add(TaxDeadline(year=year, month=int(m), deadline=date.fromisoformat(d), source=src))
            n += 1
        elif overwrite:
            row.deadline = date.fromisoformat(d)
            row.source = src
            n += 1
    if n:
        msgs.append(f"{year} 年官方征期 {n} 个月")
    return "，".join(msgs) or "没有变化"


def load_calendar(s: Session) -> WorkCalendar:
    cal = WorkCalendar()
    for row in s.scalars(select(HolidayRow)):
        cal.known_years.add(row.year)
        if row.kind == "holiday":
            cal.holidays.append(Holiday(row.name, row.start, row.end))
        else:
            d = row.start
            while d <= row.end:
                cal.extra_workdays.add(d)
                d += timedelta(days=1)
    for row in s.scalars(select(TaxDeadline)):
        cal.official_deadlines[(row.year, row.month)] = row.deadline
    return cal


# ---------- 用户 ----------


def create_user(s: Session, username: str, display_name: str, password: str, role: str = "accountant",
                email: str = "", must_change: bool = False) -> User:
    if role not in ("admin", "accountant"):
        raise ValueError("角色只能是 admin 或 accountant")
    username = username.strip()
    if not username:
        raise ValueError("用户名不能为空")
    if s.scalar(select(User).where(User.username == username)):
        raise ValueError(f"用户名已存在：{username}")
    u = User(username=username, display_name=display_name.strip() or username, email=email.strip(),
             password_hash=hash_password(password), role=role, must_change_password=must_change,
             created_at=clock.now())
    s.add(u)
    s.flush()
    return u


_DUMMY_HASH = "scrypt$16384$8$1$" + "A" * 22 + "==$" + "A" * 43 + "="


def authenticate(s: Session, username: str, password: str) -> User | None:
    u = s.scalar(select(User).where(User.username == username.strip()))
    if u is None or not u.active:
        # 不存在的用户也算一次哈希，避免用耗时差异判断用户名是否存在
        verify_password(password, _DUMMY_HASH)
        return None
    return u if verify_password(password, u.password_hash) else None


# ---------- 客户 ----------


def next_client_code(s: Session) -> str:
    codes = s.scalars(select(Client.code)).all()
    n = 0
    for c in codes:
        if c.startswith("C") and c[1:].isdigit():
            n = max(n, int(c[1:]))
    return f"C{n + 1:03d}"


def apply_template(client: Client, template: Template, active_from: str | None = None) -> None:
    content = json.loads(template.content)
    for code in content["docs"]:
        client.items.append(ClientItem(item_type="collect", ref_code=code, period=MONTH,
                                       active_from=active_from))
    for code, period in content["taxes"]:
        client.items.append(ClientItem(item_type="file", ref_code=code, period=period,
                                       active_from=active_from))
    client.template_code = template.code
    client.taxpayer_type = template.taxpayer_type


def create_client(s: Session, *, name: str, template_code: str, user: User | None = None, **fields) -> Client:
    name = name.strip()
    if not name:
        raise ValueError("客户名称不能为空")
    template = s.get(Template, template_code)
    if template is None:
        raise ValueError(f"没有这个模板：{template_code}")
    code = (fields.pop("code", "") or "").strip() or next_client_code(s)
    if s.scalar(select(Client).where(Client.code == code)):
        raise ValueError(f"客户编号已存在：{code}")
    c = Client(code=code, name=name, created_at=clock.now(), **fields)
    apply_template(c, template)
    s.add(c)
    s.flush()
    audit(s, user, "新建客户", c.code, c.name)
    return c


def client_config(s: Session, c: Client) -> generator.ClientConfig:
    taxes = {t.code: t for t in s.scalars(select(TaxKind))}
    docs = {d.code: d for d in s.scalars(select(DocKind))}
    items = []
    for it in c.items:
        if it.item_type == "collect":
            dk = docs.get(it.ref_code)
            name = dk.name if dk else it.ref_code
            items.append(generator.ItemConfig("collect", it.ref_code, name, it.period, it.due_rule,
                                              None, it.active_from, it.active_to))
        else:
            tk = taxes.get(it.ref_code)
            name = tk.name if tk else it.ref_code
            rule = it.due_rule or (tk.due_rule if tk else None)
            items.append(generator.ItemConfig("file", it.ref_code, name, it.period, rule,
                                              tk.annual_month if tk else None,
                                              it.active_from, it.active_to))
    return generator.ClientConfig(
        client_id=c.id, active=c.status == "active", items=tuple(items),
        service_start=c.service_start, service_end=c.service_end,
        bookkeep_rule=c.bookkeep_rule, close_rule=c.close_rule,
    )


def visible_clients_query(user: User):
    q = select(Client)
    if not user.is_admin:
        q = q.where(Client.owner_user_id == user.id)
    return q


def can_see(user: User, c: Client) -> bool:
    return user.is_admin or c.owner_user_id == user.id


# ---------- 清单生成 ----------


@dataclass
class GenResult:
    created: int = 0
    existing: int = 0
    removed: int = 0
    updated: int = 0


def generate_month(s: Session, wm: WorkMonth, client_ids: list[int] | None = None,
                   cal: WorkCalendar | None = None) -> GenResult:
    """生成某申报月的清单。幂等：已有的事项不重复、不改状态。"""
    cal = cal or load_calendar(s)
    rules = default_rules(get_settings(s))
    q = select(Client).options(selectinload(Client.items))
    if client_ids is not None:
        q = q.where(Client.id.in_(client_ids))
    result = GenResult()
    now = clock.now()
    for c in s.scalars(q):
        specs = generator.generate(client_config(s, c), wm, cal, rules)
        if not specs:
            continue
        existing = set(s.scalars(select(Task.item_key).where(
            Task.client_id == c.id, Task.work_month == str(wm))))
        for sp in specs:
            if sp.item_key in existing:
                result.existing += 1
                continue
            s.add(Task(client_id=c.id, work_month=sp.work_month, belong_period=sp.belong_period,
                       category=sp.category, item_key=sp.item_key, title=sp.title, due_date=sp.due_date,
                       status=TODO, sort=sp.sort, assignee_id=c.owner_user_id, updated_at=now))
            result.created += 1
    s.flush()
    return result


def regenerate_client_month(s: Session, c: Client, wm: WorkMonth, user: User | None = None) -> GenResult:
    """按客户当前配置重排某月清单：补上缺的；删掉配置里已没有且没动过的；更新未完成事项的截止日。"""
    cal = load_calendar(s)
    specs = {sp.item_key: sp for sp in generator.generate(client_config(s, c), wm, cal,
                                                          default_rules(get_settings(s)))}
    result = GenResult()
    tasks = s.scalars(select(Task).where(Task.client_id == c.id, Task.work_month == str(wm))).all()
    have = set()
    for t in tasks:
        have.add(t.item_key)
        sp = specs.get(t.item_key)
        if sp is None:
            if t.status == TODO and not t.note:
                s.delete(t)
                result.removed += 1
            continue
        if t.status not in CLOSED and (t.due_date != sp.due_date or t.title != sp.title):
            t.due_date = sp.due_date
            t.title = sp.title
            t.belong_period = sp.belong_period
            t.updated_at = clock.now()
            result.updated += 1
    for key, sp in specs.items():
        if key not in have:
            s.add(Task(client_id=c.id, work_month=sp.work_month, belong_period=sp.belong_period,
                       category=sp.category, item_key=sp.item_key, title=sp.title, due_date=sp.due_date,
                       status=TODO, sort=sp.sort, assignee_id=c.owner_user_id, updated_at=clock.now()))
            result.created += 1
    s.flush()
    audit(s, user, "重排清单", c.code, f"{wm} 新增{result.created} 删除{result.removed} 更新{result.updated}")
    return result


def refresh_open_due_dates(s: Session, wm: WorkMonth) -> int:
    """征期改了以后，更新这个申报月未完成事项的截止日。"""
    n = 0
    for c in s.scalars(select(Client).options(selectinload(Client.items))):
        res = regenerate_client_month(s, c, wm)
        n += res.updated
    return n


def ensure_months(s: Session, today: date | None = None) -> GenResult:
    """确保本月和下月的清单已生成（每天定时调用，也在启动时调用）。"""
    today = today or clock.today()
    wm = WorkMonth(today.year, today.month)
    total = GenResult()
    for m in (wm, wm.add(1)):
        r = generate_month(s, m)
        total.created += r.created
        total.existing += r.existing
    return total


# ---------- 事项状态 ----------


def set_task_status(s: Session, task: Task, status: str, user: User | None, note: str | None = None) -> None:
    if status not in STATUSES:
        raise ValueError(f"未知状态：{status}")
    old = task.status
    task.status = status
    if status in CLOSED and old not in CLOSED:
        task.done_at = clock.now()
        task.done_by = user.id if user else None
    elif status not in CLOSED:
        task.done_at = None
        task.done_by = None
    if note is not None:
        task.note = note.strip()
    task.updated_at = clock.now()
    audit(s, user, "改状态", f"task:{task.id}", f"{old}→{status}")


def bulk_set_status(s: Session, c: Client, wm: WorkMonth, status: str, user: User | None,
                    category: str | None = None) -> int:
    """把一户某月（某一类）的事项一起改状态。标完成时跳过"本月不适用"的。返回改了几条。"""
    if status not in STATUSES:
        raise ValueError(f"未知状态：{status}")
    if category is not None and category not in generator.CATEGORIES:
        raise ValueError(f"未知类别：{category}")
    q = select(Task).where(Task.client_id == c.id, Task.work_month == str(wm))
    if category:
        q = q.where(Task.category == category)
    n = 0
    for t in s.scalars(q):
        if t.status == status or (status == DONE and t.status in CLOSED):
            continue
        old = t.status
        t.status = status
        if status in CLOSED and old not in CLOSED:
            t.done_at = clock.now()
            t.done_by = user.id if user else None
        elif status not in CLOSED:
            t.done_at = None
            t.done_by = None
        t.updated_at = clock.now()
        n += 1
    if n:
        what = generator.CATEGORY_NAMES.get(category, "全部") if category else "全部"
        audit(s, user, "批量改状态", c.code, f"{wm} {what} {n} 项 → {status}")
    return n


@dataclass
class TeamRow:
    name: str
    clients: int = 0
    total: int = 0
    done: int = 0
    overdue: int = 0

    @property
    def rate(self) -> int:
        return round(self.done * 100 / self.total) if self.total else 0


def team_stats(s: Session, wm: WorkMonth, today: date | None = None) -> list[TeamRow]:
    """每位会计本月的完成情况（管理员看）。"""
    today = today or clock.today()
    rows: dict[int | None, TeamRow] = {}
    names = {u.id: u.display_name for u in s.scalars(select(User))}
    q = (select(Client.owner_user_id, Client.id, Task.status, Task.due_date)
         .join(Task, Task.client_id == Client.id)
         .where(Task.work_month == str(wm), Client.status == "active"))
    seen_clients: dict[int | None, set[int]] = defaultdict(set)
    for owner, cid, st, due in s.execute(q):
        r = rows.setdefault(owner, TeamRow(names.get(owner, "未分配")))
        seen_clients[owner].add(cid)
        r.total += 1
        if st in CLOSED:
            r.done += 1
        elif due < today:
            r.overdue += 1
    for owner, r in rows.items():
        r.clients = len(seen_clients[owner])
    return sorted(rows.values(), key=lambda r: (r.name == "未分配", -r.overdue, r.name))


# ---------- 看板 ----------


@dataclass
class TaskView:
    task: Task
    color: str
    days_left: int


@dataclass
class Cell:
    category: str
    color: str = GREEN
    tasks: list[TaskView] = field(default_factory=list)

    @property
    def done(self) -> int:
        return sum(1 for t in self.tasks if t.task.status in CLOSED)

    @property
    def total(self) -> int:
        return len(self.tasks)


@dataclass
class BoardRow:
    client: Client
    cells: dict[str, Cell]
    color: str
    next_due: date | None

    @property
    def all_tasks(self) -> list[TaskView]:
        return [t for cat in generator.CATEGORIES for t in self.cells[cat].tasks]


_COLOR_ORDER = {"red": 0, "yellow": 1, "grey": 2, "green": 3}


def board(s: Session, user: User, wm: WorkMonth, today: date | None = None, *,
          owner_id: int | None = None, taxpayer_type: str | None = None,
          only_alert: bool = False, keyword: str = "") -> list[BoardRow]:
    today = today or clock.today()
    cal = load_calendar(s)
    th = thresholds(get_settings(s))
    q = visible_clients_query(user)
    if owner_id:
        q = q.where(Client.owner_user_id == owner_id)
    if taxpayer_type:
        q = q.where(Client.taxpayer_type == taxpayer_type)
    clients = {c.id: c for c in s.scalars(q)}
    if keyword:
        kw = keyword.strip().lower()
        clients = {k: c for k, c in clients.items()
                   if kw in c.name.lower() or kw in c.short_name.lower() or kw in c.code.lower()}
    if not clients:
        return []
    tasks = s.scalars(select(Task).where(Task.work_month == str(wm), Task.client_id.in_(clients.keys()))
                      .order_by(Task.sort)).all()
    by_client: dict[int, list[Task]] = defaultdict(list)
    for t in tasks:
        by_client[t.client_id].append(t)

    rows = []
    for cid, c in clients.items():
        cells = {cat: Cell(cat) for cat in generator.CATEGORIES}
        next_due = None
        for t in by_client.get(cid, []):
            col = color(t.status, t.due_date, today, cal, th)
            cells[t.category].tasks.append(TaskView(t, col, cal.workdays_until(today, t.due_date)))
            if t.status not in CLOSED and (next_due is None or t.due_date < next_due):
                next_due = t.due_date
        for cell in cells.values():
            cell.color = worst(tv.color for tv in cell.tasks) if cell.tasks else "none"
        overall = worst(cell.color for cell in cells.values() if cell.color != "none")
        if not by_client.get(cid):
            overall = "none"
        if only_alert and overall not in ("red", "yellow"):
            continue
        rows.append(BoardRow(c, cells, overall, next_due))

    rows.sort(key=lambda r: (_COLOR_ORDER.get(r.color, 4), r.next_due or date.max, r.client.code))
    return rows


def task_views(s: Session, tasks, today: date | None = None) -> list[TaskView]:
    today = today or clock.today()
    cal = load_calendar(s)
    th = thresholds(get_settings(s))
    return [TaskView(t, color(t.status, t.due_date, today, cal, th), cal.workdays_until(today, t.due_date))
            for t in tasks]


def open_tasks_for_user(s: Session, user: User, today: date | None = None,
                        until: date | None = None) -> list[TaskView]:
    """当前用户负责的未完成事项（管理员看全部），按截止日排序。"""
    today = today or clock.today()
    cal = load_calendar(s)
    th = thresholds(get_settings(s))
    q = (select(Task).join(Client).where(Task.status.not_in(CLOSED), Client.status == "active")
         .order_by(Task.due_date, Client.code, Task.sort))
    if not user.is_admin:
        q = q.where(Client.owner_user_id == user.id)
    if until is not None:
        q = q.where(Task.due_date <= until)
    out = []
    for t in s.scalars(q):
        out.append(TaskView(t, color(t.status, t.due_date, today, cal, th), cal.workdays_until(today, t.due_date)))
    return out


# ---------- 上传链接与资料 ----------


def create_upload_link(s: Session, c: Client, wm: WorkMonth, user: User | None, days: int,
                       secret: str) -> tuple[UploadLink, str]:
    nonce = uploads.new_nonce()
    token = uploads.derive_token(secret, nonce)
    now = clock.now()
    link = UploadLink(client_id=c.id, work_month=str(wm), token_hash=uploads.hash_token(token), nonce=nonce,
                      created_by=user.id if user else None, created_at=now,
                      expires_at=now + timedelta(days=days))
    s.add(link)
    s.flush()
    audit(s, user, "生成上传链接", c.code, f"{wm}，{days} 天")
    return link, token


def link_token(link: UploadLink, secret: str) -> str | None:
    """重新算出链接令牌；第一版生成的旧链接没有 nonce，返回 None。"""
    if not link.nonce:
        return None
    token = uploads.derive_token(secret, link.nonce)
    # 密钥换过时算出来的对不上，就当没有
    return token if uploads.token_matches(token, link.token_hash) else None


def current_link(s: Session, c: Client, wm: WorkMonth, secret: str, min_days_left: int = 3) -> UploadLink | None:
    """这户这个月还能用、还能重新显示、离过期还有几天的最新链接。"""
    now = clock.now()
    q = (select(UploadLink).where(UploadLink.client_id == c.id, UploadLink.work_month == str(wm),
                                  UploadLink.revoked_at.is_(None), UploadLink.nonce.is_not(None),
                                  UploadLink.expires_at > now + timedelta(days=min_days_left))
         .order_by(UploadLink.created_at.desc()))
    for link in s.scalars(q):
        if link_token(link, secret):
            return link
    return None


def get_or_create_link(s: Session, c: Client, wm: WorkMonth, user: User | None, days: int,
                       secret: str) -> tuple[UploadLink, str, bool]:
    """沿用有效链接，没有就新建。返回 (链接, 令牌, 是否新建)。"""
    link = current_link(s, c, wm, secret)
    if link is not None:
        return link, link_token(link, secret), False
    link, token = create_upload_link(s, c, wm, user, days, secret)
    return link, token, True


def find_link(s: Session, token: str) -> UploadLink | None:
    if not token or len(token) > 200:
        return None
    return s.scalar(select(UploadLink).where(UploadLink.token_hash == uploads.hash_token(token)))


def link_problem(link: UploadLink | None) -> str | None:
    state = None if link is None else uploads.LinkState(link.expires_at, link.revoked_at)
    problem = uploads.link_problem(state, clock.now())
    if problem is None and link is not None and link.client.status != "active":
        return "该客户已暂停服务"
    return problem


def revoke_link(s: Session, link: UploadLink, user: User | None) -> None:
    if link.revoked_at is None:
        link.revoked_at = clock.now()
        audit(s, user, "作废上传链接", link.client.code, f"link:{link.id}")


def collect_belong_period(s: Session, client_id: int, wm: WorkMonth, doc_kind: str) -> str:
    t = s.scalar(select(Task).where(Task.client_id == client_id, Task.work_month == str(wm),
                                    Task.item_key == f"collect:{doc_kind}"))
    return t.belong_period if t else belong_period(MONTH, wm)


def save_document(s: Session, files_root: Path, c: Client, wm: WorkMonth, doc_kind: str,
                  filename: str, data: bytes, *, source: str, max_bytes: int,
                  link: UploadLink | None = None, user: User | None = None, note: str = "") -> Document:
    dk = s.get(DocKind, doc_kind)
    if dk is None:
        raise uploads.UploadError("请选择资料类别")
    clean = uploads.check_file(filename, len(data), max_bytes)
    belong = collect_belong_period(s, c.id, wm, doc_kind)
    folder = uploads.archive_dir(files_root, c.code, c.display_name, belong, dk.name)
    folder.mkdir(parents=True, exist_ok=True)
    now = clock.now()
    target = folder / uploads.stored_name(clean, now)
    with open(target, "xb") as f:  # x：已存在就报错，绝不覆盖
        f.write(data)
    doc = Document(client_id=c.id, work_month=str(wm), belong_period=belong, doc_kind=doc_kind,
                   original_name=clean, stored_path=target.relative_to(files_root).as_posix(),
                   size=len(data), sha256=hashlib.sha256(data).hexdigest(), source=source,
                   upload_link_id=link.id if link else None, uploaded_by=user.id if user else None,
                   note=note.strip()[:300], uploaded_at=now)
    s.add(doc)
    # 对应的"催资料"事项自动标为已收到
    t = s.scalar(select(Task).where(Task.client_id == c.id, Task.work_month == str(wm),
                                    Task.item_key == f"collect:{doc_kind}"))
    if t is not None and t.status in (TODO, DOING):
        t.status = RECEIVED
        t.updated_at = now
    s.flush()
    return doc


def delete_document(s: Session, files_root: Path, doc: Document, user: User | None) -> None:
    """删除误传的资料：文件移到 files/.回收站/，记录标为已删除。
    对应的"已收到待核对"在这户这月这类没有其他文件时退回"未开始"。"""
    if doc.deleted_at is not None:
        return
    src = (files_root / doc.stored_path).resolve()
    root = files_root.resolve()
    if root in src.parents and src.is_file():
        trash = files_root / ".回收站" / Path(doc.stored_path).parent
        trash.mkdir(parents=True, exist_ok=True)
        src.replace(trash / src.name)
    doc.deleted_at = clock.now()
    doc.deleted_by = user.id if user else None
    s.flush()
    others = s.scalar(select(func.count()).select_from(Document).where(
        Document.client_id == doc.client_id, Document.work_month == doc.work_month,
        Document.doc_kind == doc.doc_kind, Document.deleted_at.is_(None)))
    if not others:
        t = s.scalar(select(Task).where(Task.client_id == doc.client_id, Task.work_month == doc.work_month,
                                        Task.item_key == f"collect:{doc.doc_kind}"))
        if t is not None and t.status == RECEIVED:
            t.status = TODO
            t.updated_at = clock.now()
    audit(s, user, "删除资料", doc.client.code, f"{doc.original_name}（{doc.work_month}）")


def missing_docs(s: Session, c: Client, wm: WorkMonth) -> list[Task]:
    return list(s.scalars(select(Task).where(
        Task.client_id == c.id, Task.work_month == str(wm), Task.category == generator.COLLECT,
        Task.status.in_((TODO, DOING))).order_by(Task.sort)))


def received_label(status: str) -> str:
    return {RECEIVED: "已收到", DONE: "已核对"}.get(status, "")


def describe_rule(rule: str | None) -> str:
    if not rule:
        return ""
    try:
        return due_rules.describe(rule)
    except due_rules.RuleError:
        return rule


def now_str(dt: datetime | None) -> str:
    return dt.strftime("%Y-%m-%d %H:%M") if dt else ""
