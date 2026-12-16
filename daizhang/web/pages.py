"""会计使用的页面。"""

from __future__ import annotations

import json
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from .. import backup, clock, jobs, remind, services
from ..core import due_rules
from ..core.generator import CATEGORIES
from ..core.periods import PERIOD_NAMES, WorkMonth
from ..core.status import CLOSED, STATUSES
from ..core.uploads import UploadError
from ..models import (
    Client,
    ClientItem,
    DocKind,
    Document,
    HolidayRow,
    NotifyLog,
    Task,
    TaxDeadline,
    TaxKind,
    Template,
    UploadLink,
    User,
)
from ..notify import CHANNELS, NotifyError, channel_list
from ..security import hash_password, password_problem, random_password, verify_password
from .deps import (
    DB,
    admin_user,
    check_csrf,
    current_user,
    flash,
    optional_user,
    render,
    safe_next,
)

router = APIRouter()
CSRF = [Depends(check_csrf)]
TAXPAYER_TYPES = {"small": "小规模纳税人", "general": "一般纳税人", "individual": "个体工商户"}


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _month(value: str | None) -> WorkMonth:
    if value:
        try:
            return WorkMonth.parse(value)
        except ValueError:
            pass
    t = clock.today()
    return WorkMonth(t.year, t.month)


def _base(request: Request) -> str:
    return request.app.state.cfg.base_url or str(request.base_url).rstrip("/")


def _client_or_404(db: Session, user: User, client_id: int) -> Client:
    c = db.get(Client, client_id)
    if c is None or not services.can_see(user, c):
        raise HTTPException(404, "没有这个客户")
    return c


# ---------- 登录 ----------


@router.get("/login")
def login_page(request: Request, next: str = "", user: User | None = Depends(optional_user),
               db: Session = DB):
    if user is not None:
        return _redirect(safe_next(next))
    first_run = (request.app.state.cfg.data_dir / "初始管理员密码.txt").is_file()
    return render(request, "login.html", {"next": next, "first_run": first_run,
                                          "data_dir": request.app.state.cfg.data_dir})


@router.post("/login", dependencies=CSRF)
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form(""),
          db: Session = DB):
    limiter = request.app.state.login_limiter
    ip = request.client.host if request.client else "-"
    if not limiter.allow(ip):
        flash(request, "尝试次数太多，请几分钟后再试", "error")
        return _redirect("/login")
    u = services.authenticate(db, username, password)
    if u is None:
        flash(request, "用户名或密码不对", "error")
        return _redirect(f"/login?next={quote(next)}" if next else "/login")
    csrf = request.session.get("csrf")
    request.session.clear()
    request.session["uid"] = u.id
    if csrf:
        request.session["csrf"] = csrf
    services.audit(db, u, "登录", ip)
    return _redirect(safe_next(next))


@router.post("/logout", dependencies=CSRF)
def logout(request: Request):
    request.session.clear()
    return _redirect("/login")


@router.get("/account/password")
def password_page(request: Request, user: User = Depends(current_user)):
    return render(request, "password.html", {"forced": user.must_change_password}, user=user)


@router.post("/account/password", dependencies=CSRF)
def change_password(request: Request, old: str = Form(""), new: str = Form(""), new2: str = Form(""),
                    user: User = Depends(current_user), db: Session = DB):
    if not verify_password(old, user.password_hash):
        flash(request, "原密码不对", "error")
        return _redirect("/account/password")
    if new != new2:
        flash(request, "两次输入的新密码不一样", "error")
        return _redirect("/account/password")
    problem = password_problem(new)
    if problem:
        flash(request, problem, "error")
        return _redirect("/account/password")
    u = db.get(User, user.id)
    u.password_hash = hash_password(new)
    first = u.must_change_password
    u.must_change_password = False
    services.audit(db, u, "改密码")
    if first and u.is_admin:
        f = request.app.state.cfg.data_dir / "初始管理员密码.txt"
        f.unlink(missing_ok=True)
    flash(request, "密码已修改")
    return _redirect("/board")


@router.get("/account")
def account_page(request: Request, user: User = Depends(current_user)):
    return render(request, "account.html", {}, user=user)


@router.post("/account", dependencies=CSRF)
def account_save(request: Request, display_name: str = Form(""), email: str = Form(""),
                 notify_enabled: str = Form(""), upload_notify: str = Form(""), wecom_id: str = Form(""),
                 feishu_id: str = Form(""), user: User = Depends(current_user), db: Session = DB):
    u = db.get(User, user.id)
    u.display_name = display_name.strip() or u.username
    u.email = email.strip()
    u.notify_enabled = bool(notify_enabled)
    u.upload_notify = bool(upload_notify)
    u.wecom_id = wecom_id.strip()[:64]
    u.feishu_id = feishu_id.strip()[:64]
    flash(request, "已保存")
    return _redirect("/account")


# ---------- 看板 ----------


@router.get("/")
def home():
    return _redirect("/board")


@router.get("/board")
def board_page(request: Request, month: str = "", owner: int = 0, type: str = "", alert: int = 0,
               q: str = "", user: User = Depends(current_user), db: Session = DB):
    wm = _month(month)
    today = clock.today()
    rows = services.board(db, user, wm, today, owner_id=owner or None, taxpayer_type=type or None,
                          only_alert=bool(alert), keyword=q)
    cal = services.load_calendar(db)
    deadline = cal.filing_deadline(wm.year, wm.month)
    counts = {"red": 0, "yellow": 0, "grey": 0, "green": 0}
    for r in rows:
        if r.color in counts:
            counts[r.color] += 1
    owners = db.scalars(select(User).where(User.active.is_(True)).order_by(User.id)).all() if user.is_admin else []
    has_tasks = db.scalar(select(func.count()).select_from(Task).where(Task.work_month == str(wm))) > 0
    return render(request, "board.html", {
        "wm": wm, "prev": wm.add(-1), "next": wm.add(1), "rows": rows, "deadline": deadline,
        "counts": counts, "owners": owners, "owner": owner, "type": type, "alert": alert, "q": q,
        "categories": CATEGORIES, "statuses": STATUSES, "today": today, "has_tasks": has_tasks,
        "team": services.team_stats(db, wm, today) if user.is_admin else [],
        "taxpayer_types": TAXPAYER_TYPES, "back": str(request.url.path) + ("?" + request.url.query
                                                                            if request.url.query else ""),
    }, user=user)


@router.post("/board/generate", dependencies=CSRF)
def board_generate(request: Request, month: str = Form(""), user: User = Depends(current_user),
                   db: Session = DB):
    wm = _month(month)
    ids = None if user.is_admin else [c.id for c in db.scalars(services.visible_clients_query(user))]
    r = services.generate_month(db, wm, ids)
    flash(request, f"{wm.label}清单：新增 {r.created} 项，已有 {r.existing} 项")
    return _redirect(f"/board?month={wm}")


@router.post("/tasks/{task_id}/status", dependencies=CSRF)
def task_status(request: Request, task_id: int, status: str = Form(...), note: str = Form(None),
                next: str = Form(""), user: User = Depends(current_user), db: Session = DB):
    t = db.get(Task, task_id)
    if t is None or not services.can_see(user, t.client):
        raise HTTPException(404, "没有这个事项")
    try:
        services.set_task_status(db, t, status, user, note)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if request.headers.get("x-requested-with") == "fetch":
        return Response(status_code=204)
    return _redirect(safe_next(next) + f"#c{t.client_id}")


@router.get("/todos")
def todos_page(request: Request, user: User = Depends(current_user), db: Session = DB):
    today = clock.today()
    items = services.open_tasks_for_user(db, user, today)
    cal = services.load_calendar(db)
    week_end = cal.next_workday(today, 5)
    groups = [("已过期", []), ("今天到期", []), ("5 个工作日内", []), ("以后", [])]
    for tv in items:
        d = tv.task.due_date
        if d < today:
            groups[0][1].append(tv)
        elif d == today:
            groups[1][1].append(tv)
        elif d <= week_end:
            groups[2][1].append(tv)
        else:
            groups[3][1].append(tv)
    return render(request, "todos.html", {"groups": groups, "today": today, "total": len(items)}, user=user)


@router.get("/export")
def export(month: str = "", user: User = Depends(current_user), db: Session = DB):
    wm = _month(month)
    name, data = jobs.export_month(db, user, wm)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


# ---------- 客户 ----------


@router.get("/clients")
def clients_page(request: Request, q: str = "", status: str = "", user: User = Depends(current_user),
                 db: Session = DB):
    query = services.visible_clients_query(user).order_by(Client.code)
    if status:
        query = query.where(Client.status == status)
    clients = db.scalars(query).all()
    if q:
        kw = q.strip().lower()
        clients = [c for c in clients if kw in c.name.lower() or kw in c.short_name.lower()
                   or kw in c.code.lower() or kw in c.contact_name.lower()]
    templates_ = {t.code: t.name for t in db.scalars(select(Template))}
    return render(request, "clients.html", {"clients": clients, "q": q, "status": status,
                                            "taxpayer_types": TAXPAYER_TYPES, "templates": templates_},
                  user=user)


def _form_ctx(db: Session, user: User) -> dict:
    return {
        "templates": db.scalars(select(Template).order_by(Template.sort)).all(),
        "owners": db.scalars(select(User).where(User.active.is_(True)).order_by(User.id)).all(),
        "taxpayer_types": TAXPAYER_TYPES,
        "this_month": str(_month(None)),
    }


@router.get("/clients/new")
def client_new_page(request: Request, user: User = Depends(current_user), db: Session = DB):
    return render(request, "client_form.html", {"client": None, **_form_ctx(db, user)}, user=user)


def _client_fields(form: dict, user: User) -> dict:
    fields = {k: (form.get(k) or "").strip() for k in (
        "short_name", "credit_code", "contact_name", "contact_phone", "contact_email", "notes")}
    for k in ("service_start", "service_end"):
        v = (form.get(k) or "").strip()
        if v:
            WorkMonth.parse(v)
        fields[k] = v or None
    for k in ("bookkeep_rule", "close_rule"):
        v = (form.get(k) or "").strip()
        fields[k] = due_rules.validate(v) if v else None
    if user.is_admin:
        owner = form.get("owner_user_id") or ""
        fields["owner_user_id"] = int(owner) if owner.isdigit() else None
    fields["remind_enabled"] = bool(form.get("remind_enabled"))
    return fields


@router.post("/clients/new", dependencies=CSRF)
async def client_create(request: Request, user: User = Depends(current_user), db: Session = DB):
    form = dict(await request.form())
    try:
        fields = _client_fields(form, user)
        if not user.is_admin:
            fields["owner_user_id"] = user.id
        c = services.create_client(db, name=form.get("name", ""), template_code=form.get("template", ""),
                                   code=form.get("code", ""), user=user, **fields)
    except ValueError as e:
        flash(request, str(e), "error")
        return render(request, "client_form.html", {"client": None, "form": form, **_form_ctx(db, user)},
                      user=user, status_code=400)
    services.generate_month(db, _month(None), [c.id])
    services.generate_month(db, _month(None).add(1), [c.id])
    flash(request, f"已建客户 {c.code} {c.name}，本月和下月清单已生成")
    return _redirect(f"/clients/{c.id}")


@router.get("/clients/{client_id}")
def client_detail(request: Request, client_id: int, month: str = "", user: User = Depends(current_user),
                  db: Session = DB):
    c = _client_or_404(db, user, client_id)
    wm = _month(month)
    taxes = {t.code: t for t in db.scalars(select(TaxKind).order_by(TaxKind.sort))}
    docs = {d.code: d for d in db.scalars(select(DocKind).order_by(DocKind.sort))}
    tasks = services.task_views(db, db.scalars(select(Task).where(
        Task.client_id == c.id, Task.work_month == str(wm)).order_by(Task.sort)).all())
    history = []
    for i in range(5, -1, -1):
        m = wm.add(-i)
        rows = db.execute(select(Task.status, func.count()).where(
            Task.client_id == c.id, Task.work_month == str(m)).group_by(Task.status)).all()
        total = sum(n for _, n in rows)
        done = sum(n for st, n in rows if st in CLOSED)
        history.append((m, done, total))
    documents = db.scalars(select(Document).where(Document.client_id == c.id, Document.deleted_at.is_(None))
                           .order_by(Document.uploaded_at.desc()).limit(200)).all()
    links = db.scalars(select(UploadLink).where(UploadLink.client_id == c.id)
                       .order_by(UploadLink.created_at.desc()).limit(20)).all()
    cfg = request.app.state.cfg
    base = _base(request)
    link_urls = {}
    for link in links:
        tok = services.link_token(link, cfg.secret_key)
        link_urls[link.id] = f"{base}/u/{tok}" if tok else None
    remind_text = request.session.pop("remind_text", None)
    return render(request, "client_detail.html", {
        "c": c, "wm": wm, "tasks": tasks, "history": history, "documents": documents, "links": links,
        "link_urls": link_urls, "remind_text": remind_text, "missing": services.missing_docs(db, c, wm),
        "local_base": remind.is_local_url(base),
        "taxes": taxes, "docs": docs, "period_names": PERIOD_NAMES, "taxpayer_types": TAXPAYER_TYPES,
        "now": clock.now(), "statuses": STATUSES, "categories": CATEGORIES,
        "back": f"/clients/{c.id}?month={wm}", **_form_ctx(db, user),
    }, user=user)


@router.post("/clients/{client_id}/edit", dependencies=CSRF)
async def client_edit(request: Request, client_id: int, user: User = Depends(current_user),
                      db: Session = DB):
    c = _client_or_404(db, user, client_id)
    form = dict(await request.form())
    try:
        fields = _client_fields(form, user)
        name = (form.get("name") or "").strip()
        if not name:
            raise ValueError("客户名称不能为空")
    except ValueError as e:
        flash(request, str(e), "error")
        return _redirect(f"/clients/{c.id}")
    c.name = name
    for k, v in fields.items():
        setattr(c, k, v)
    tp = form.get("taxpayer_type")
    if tp in TAXPAYER_TYPES:
        c.taxpayer_type = tp
    st = form.get("status")
    if st in ("active", "paused"):
        c.status = st
    services.audit(db, user, "改客户档案", c.code)
    flash(request, "客户档案已保存。如果改了税种或周期，可以在下面重排本月清单")
    return _redirect(f"/clients/{c.id}")


@router.post("/clients/{client_id}/items/add", dependencies=CSRF)
def client_item_add(request: Request, client_id: int, item_type: str = Form(...), ref_code: str = Form(...),
                    period: str = Form("month"), due_rule: str = Form(""), active_from: str = Form(""),
                    user: User = Depends(current_user), db: Session = DB):
    c = _client_or_404(db, user, client_id)
    try:
        if item_type == "file":
            tk = db.get(TaxKind, ref_code)
            if tk is None:
                raise ValueError("没有这个税种")
            if period not in tk.periods.split(","):
                raise ValueError(f"{tk.name}不能按{PERIOD_NAMES.get(period, period)}报")
        elif item_type == "collect":
            if db.get(DocKind, ref_code) is None:
                raise ValueError("没有这个资料类别")
            period = period if period in ("month", "quarter") else "month"
        else:
            raise ValueError("类型不对")
        rule = due_rules.validate(due_rule) if due_rule.strip() else None
        af = active_from.strip() or None
        if af:
            WorkMonth.parse(af)
    except ValueError as e:
        flash(request, str(e), "error")
        return _redirect(f"/clients/{c.id}")
    for it in c.items:
        if it.item_type == item_type and it.ref_code == ref_code and it.active_to is None:
            flash(request, "这一项已经有了", "error")
            return _redirect(f"/clients/{c.id}")
    c.items.append(ClientItem(item_type=item_type, ref_code=ref_code, period=period, due_rule=rule,
                              active_from=af))
    services.audit(db, user, "加事项", c.code, f"{item_type}:{ref_code}:{period}")
    flash(request, "已添加。新生成的月份会带上这一项；本月要带上请点“重排本月清单”")
    return _redirect(f"/clients/{c.id}")


@router.post("/clients/{client_id}/items/{item_id}/delete", dependencies=CSRF)
def client_item_delete(request: Request, client_id: int, item_id: int, user: User = Depends(current_user),
                       db: Session = DB):
    c = _client_or_404(db, user, client_id)
    it = db.get(ClientItem, item_id)
    if it is None or it.client_id != c.id:
        raise HTTPException(404, "没有这一项")
    services.audit(db, user, "删事项", c.code, f"{it.item_type}:{it.ref_code}")
    db.delete(it)
    flash(request, "已删除。已生成的月份不受影响；要同步本月请点“重排本月清单”")
    return _redirect(f"/clients/{c.id}")


@router.post("/clients/{client_id}/regenerate", dependencies=CSRF)
def client_regenerate(request: Request, client_id: int, month: str = Form(""),
                      user: User = Depends(current_user), db: Session = DB):
    c = db.scalar(select(Client).options(selectinload(Client.items)).where(Client.id == client_id))
    if c is None or not services.can_see(user, c):
        raise HTTPException(404, "没有这个客户")
    wm = _month(month)
    r = services.regenerate_client_month(db, c, wm, user)
    flash(request, f"{wm.label}：新增 {r.created} 项，删除 {r.removed} 项，更新截止日 {r.updated} 项")
    return _redirect(f"/clients/{c.id}?month={wm}")


@router.post("/clients/{client_id}/links", dependencies=CSRF)
def link_create(request: Request, client_id: int, month: str = Form(""), user: User = Depends(current_user),
                db: Session = DB):
    c = _client_or_404(db, user, client_id)
    if c.status != "active":
        flash(request, "客户已暂停服务，不能生成上传链接", "error")
        return _redirect(f"/clients/{c.id}")
    cfg = request.app.state.cfg
    wm = _month(month)
    if form_new := (request.query_params.get("new") == "1"):
        link, _ = services.create_upload_link(db, c, wm, user, cfg.link_days, cfg.secret_key)
    else:
        link, _, form_new = services.get_or_create_link(db, c, wm, user, cfg.link_days, cfg.secret_key)
    flash(request, f"{wm.label}上传链接{'已生成' if form_new else '仍有效，沿用'}，"
                   f"{link.expires_at:%Y-%m-%d} 前可用，可在下面复制")
    return _redirect(f"/clients/{c.id}?month={wm}#links")


@router.post("/links/{link_id}/revoke", dependencies=CSRF)
def link_revoke(request: Request, link_id: int, user: User = Depends(current_user),
                db: Session = DB):
    link = db.get(UploadLink, link_id)
    if link is None or not services.can_see(user, link.client):
        raise HTTPException(404, "没有这个链接")
    services.revoke_link(db, link, user)
    flash(request, "链接已作废")
    return _redirect(f"/clients/{link.client_id}#links")


@router.post("/clients/{client_id}/upload", dependencies=CSRF)
async def staff_upload(request: Request, client_id: int, user: User = Depends(current_user),
                       db: Session = DB):
    c = _client_or_404(db, user, client_id)
    form = await request.form()
    wm = _month(str(form.get("month") or ""))
    files = [f for f in form.getlist("files") if isinstance(f, UploadFile) or hasattr(f, "filename")]
    cfg = request.app.state.cfg
    ok, errors = 0, []
    for f in files:
        if not f.filename:
            continue
        data = await f.read(cfg.max_upload_bytes + 1)
        try:
            services.save_document(db, cfg.files_dir, c, wm, str(form.get("doc_kind") or ""), f.filename, data,
                                   source="staff", max_bytes=cfg.max_upload_bytes, user=user,
                                   note=str(form.get("note") or ""))
            ok += 1
        except UploadError as e:
            errors.append(f"{f.filename}：{e}")
    if ok:
        flash(request, f"已归档 {ok} 个文件")
    for e in errors:
        flash(request, e, "error")
    if not ok and not errors:
        flash(request, "没有选择文件", "error")
    return _redirect(f"/clients/{c.id}?month={wm}#docs")


@router.get("/documents/{doc_id}")
def document_download(request: Request, doc_id: int, user: User = Depends(current_user),
                      db: Session = DB):
    d = db.get(Document, doc_id)
    if d is None or d.deleted_at is not None or not services.can_see(user, d.client):
        raise HTTPException(404, "没有这个文件")
    root = request.app.state.cfg.files_dir.resolve()
    path = (root / d.stored_path).resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(404, "文件不在了")
    return FileResponse(path, filename=d.original_name)


# ---------- 征期日历 ----------


@router.get("/calendar")
def calendar_page(request: Request, year: int = 0, user: User = Depends(current_user),
                  db: Session = DB):
    year = year or clock.today().year
    cal = services.load_calendar(db)
    months = []
    for m in range(1, 13):
        dl = cal.filing_deadline(year, m)
        row = db.scalar(select(TaxDeadline).where(TaxDeadline.year == year, TaxDeadline.month == m))
        months.append({"month": m, "deadline": dl, "computed": cal.compute_deadline(year, m),
                       "source": row.source if row else ""})
    holidays = db.scalars(select(HolidayRow).where(HolidayRow.year == year)
                          .order_by(HolidayRow.start)).all()
    return render(request, "calendar.html", {"year": year, "months": months, "holidays": holidays,
                                             "known": year in cal.known_years}, user=user)


def _refresh_after_calendar_change(db: Session, year: int) -> int:
    today = clock.today()
    current = WorkMonth(today.year, today.month)
    n = 0
    for m in (current, current.add(1)):
        if m.year == year or year == 0:
            n += services.refresh_open_due_dates(db, m)
    return n


@router.post("/calendar/deadline", dependencies=CSRF)
def calendar_set_deadline(request: Request, year: int = Form(...), month: int = Form(...),
                          deadline: str = Form(""), source: str = Form(""), user: User = Depends(admin_user),
                          db: Session = DB):
    row = db.scalar(select(TaxDeadline).where(TaxDeadline.year == year, TaxDeadline.month == month))
    if not deadline.strip():
        if row is not None:
            db.delete(row)
            services.audit(db, user, "删除官方征期", f"{year}-{month:02d}")
            flash(request, f"{year} 年 {month} 月改回推算值")
    else:
        try:
            d = date.fromisoformat(deadline.strip())
        except ValueError:
            flash(request, "日期格式应为 2027-01-20", "error")
            return _redirect(f"/calendar?year={year}")
        if not (d.year == year and d.month == month):
            flash(request, "截止日应在当月之内", "error")
            return _redirect(f"/calendar?year={year}")
        if row is None:
            db.add(TaxDeadline(year=year, month=month, deadline=d, source=source.strip()))
        else:
            row.deadline = d
            row.source = source.strip() or row.source
        services.audit(db, user, "设官方征期", f"{year}-{month:02d}", d.isoformat())
        flash(request, f"{year} 年 {month} 月征期设为 {d:%m}月{d:%d}日")
    db.flush()
    n = _refresh_after_calendar_change(db, year)
    if n:
        flash(request, f"已同步 {n} 个未完成事项的截止日")
    return _redirect(f"/calendar?year={year}")


@router.post("/calendar/import", dependencies=CSRF)
async def calendar_import(request: Request, user: User = Depends(admin_user), db: Session = DB):
    form = await request.form()
    f = form.get("file")
    overwrite = bool(form.get("overwrite"))
    try:
        raw = await f.read(1024 * 1024) if f is not None and getattr(f, "filename", "") else b""
        data = json.loads(raw.decode("utf-8-sig"))
        years = data if isinstance(data, list) else [data]
        msgs = []
        for y in years:
            int(y["year"])
            for h in y.get("holidays", []):
                date.fromisoformat(h["start"])
                date.fromisoformat(h["end"])
            msgs.append(services.import_year(db, y, overwrite))
    except (ValueError, KeyError, TypeError, UnicodeDecodeError) as e:
        flash(request, f"文件格式不对：{e}", "error")
        return _redirect("/calendar")
    db.flush()
    _refresh_after_calendar_change(db, 0)
    services.audit(db, user, "导入日历", "", "；".join(msgs))
    flash(request, "导入完成：" + "；".join(msgs))
    return _redirect("/calendar")


@router.get("/calendar/{year}.json")
def calendar_export(year: int, user: User = Depends(current_user), db: Session = DB):
    hs = db.scalars(select(HolidayRow).where(HolidayRow.year == year).order_by(HolidayRow.start)).all()
    ds = db.scalars(select(TaxDeadline).where(TaxDeadline.year == year).order_by(TaxDeadline.month)).all()
    data = {
        "year": year,
        "holidays_source": next((h.source for h in hs if h.source), ""),
        "holidays": [{"name": h.name, "start": h.start.isoformat(), "end": h.end.isoformat()}
                     for h in hs if h.kind == "holiday"],
        "workdays": [h.start.isoformat() for h in hs if h.kind == "workday"],
        "deadlines_source": next((d.source for d in ds if d.source), None),
        "deadlines": {str(d.month): d.deadline.isoformat() for d in ds},
    }
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename={year}.json"})


# ---------- 设置（管理员） ----------


@router.get("/settings")
def settings_page(request: Request, user: User = Depends(admin_user), db: Session = DB):
    st = services.get_settings(db)
    users = db.scalars(select(User).order_by(User.id)).all()
    logs = db.scalars(select(NotifyLog).order_by(NotifyLog.sent_at.desc()).limit(30)).all()
    taxes = db.scalars(select(TaxKind).order_by(TaxKind.sort, TaxKind.code)).all()
    new_pw = request.session.pop("new_password", None)
    cfg = request.app.state.cfg
    return render(request, "settings.html", {
        "st": st, "users": users, "logs": logs, "taxes": taxes, "channels": CHANNELS,
        "on_channels": channel_list(st), "new_pw": new_pw, "period_names": PERIOD_NAMES,
        "backups": backup.list_backups(cfg)[:20], "base_url": cfg.base_url,
        "placeholders": remind.PLACEHOLDERS,
    }, user=user)


@router.post("/settings", dependencies=CSRF)
async def settings_save(request: Request, user: User = Depends(admin_user), db: Session = DB):
    form = await request.form()
    values = {}
    for k in services.DEFAULT_SETTINGS:
        if k in form:
            values[k] = str(form.get(k) or "").strip()
    for k in ("smtp_password", "feishu_secret"):
        if k in values and not values[k]:
            values.pop(k)  # 留空表示不改
    section = str(form.get("section") or "")
    if section == "notify":
        chosen = [c for c in form.getlist("notify_channels") if c in CHANNELS]
        values["notify_channels"] = ",".join(chosen)
        values["upload_notify_enabled"] = "1" if form.get("upload_notify_enabled") else "0"
    if section == "remind":
        values["client_remind_enabled"] = "1" if form.get("client_remind_enabled") else "0"
        values["remind_template"] = str(form.get("remind_template") or "").replace("\r\n", "\n").strip()
    if section == "backup":
        values["backup_enabled"] = "1" if form.get("backup_enabled") else "0"
    try:
        if "remind_template" in values:
            problem = remind.template_problem(values["remind_template"])
            if problem:
                raise ValueError(problem)
        if "client_remind_days" in values:
            days = remind.remind_days({"client_remind_days": values["client_remind_days"]})
            if not days:
                raise ValueError("催资料日写成 1,3,5 这样（1～28 日）")
            values["client_remind_days"] = ",".join(str(d) for d in days)
        if "backup_keep" in values and not 1 <= int(values["backup_keep"]) <= 365:
            raise ValueError("备份保留份数应在 1～365 之间")
        services.thresholds({**services.get_settings(db), **values})
        for k in ("rule_collect", "rule_bookkeep", "rule_close"):
            if k in values:
                due_rules.validate(values[k])
        if "notify_time" in values:
            hh, mm = values["notify_time"].split(":")
            if not (0 <= int(hh) < 24 and 0 <= int(mm) < 60):
                raise ValueError("推送时间应为 08:30 这样的格式")
        if "smtp_port" in values:
            int(values["smtp_port"])
        if "notify_lookahead" in values and not 0 <= int(values["notify_lookahead"]) <= 20:
            raise ValueError("提前天数应在 0～20 之间")
    except ValueError as e:
        flash(request, f"没有保存：{e}", "error")
        return _redirect("/settings")
    services.set_settings(db, values)
    services.audit(db, user, "改设置", "", ",".join(sorted(values)))
    request.app.state.firm_name_cache = services.get_settings(db)["firm_name"]
    if "notify_time" in values:
        from ..scheduler import reschedule_notify

        reschedule_notify(request.app, values["notify_time"])
    flash(request, "设置已保存。阈值和默认截止规则对之后生成的清单生效")
    return _redirect("/settings" + (f"#{section}" if section else ""))


@router.post("/settings/test-email", dependencies=CSRF)
def settings_test_email(request: Request, user: User = Depends(admin_user), db: Session = DB):
    if not user.email:
        flash(request, "先在“我的账号”里填上你的邮箱", "error")
        return _redirect("/settings")
    try:
        flash(request, jobs.send_test_email(db, user))
    except NotifyError as e:
        flash(request, str(e), "error")
    return _redirect("/settings#notify")


@router.post("/settings/send-now", dependencies=CSRF)
def settings_send_now(request: Request, user: User = Depends(admin_user), db: Session = DB):
    outcomes = jobs.send_daily_digests(db)
    names = {"sent": "已发", "failed": "失败", "skipped": "跳过", "dry-run": "试运行"}
    for o in outcomes:
        flash(request, f"{CHANNELS.get(o.channel, o.channel)} {o.user}：{names.get(o.status, o.status)}，{o.detail}",
              "error" if o.status == "failed" else "ok")
    return _redirect("/settings#notify")


@router.post("/settings/users", dependencies=CSRF)
def user_create(request: Request, username: str = Form(""), display_name: str = Form(""),
                email: str = Form(""), role: str = Form("accountant"), user: User = Depends(admin_user),
                db: Session = DB):
    pw = random_password()
    try:
        u = services.create_user(db, username, display_name, pw, role, email, must_change=True)
    except ValueError as e:
        flash(request, str(e), "error")
        return _redirect("/settings#users")
    services.audit(db, user, "新建账号", u.username)
    request.session["new_password"] = {"username": u.username, "password": pw}
    return _redirect("/settings#users")


@router.post("/settings/users/{user_id}", dependencies=CSRF)
def user_update(request: Request, user_id: int, action: str = Form(...), role: str = Form(""),
                user: User = Depends(admin_user), db: Session = DB):
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "没有这个账号")
    if action == "reset":
        pw = random_password()
        u.password_hash = hash_password(pw)
        u.must_change_password = True
        request.session["new_password"] = {"username": u.username, "password": pw}
        services.audit(db, user, "重置密码", u.username)
    elif action in ("disable", "enable"):
        if u.id == user.id:
            flash(request, "不能停用自己", "error")
            return _redirect("/settings#users")
        u.active = action == "enable"
        services.audit(db, user, "停用账号" if action == "disable" else "启用账号", u.username)
        flash(request, f"{u.display_name} 已{'启用' if u.active else '停用'}")
    elif action == "role" and role in ("admin", "accountant"):
        if u.id == user.id and role != "admin":
            flash(request, "不能取消自己的管理员身份", "error")
            return _redirect("/settings#users")
        u.role = role
        services.audit(db, user, "改角色", u.username, role)
        flash(request, "角色已修改")
    return _redirect("/settings#users")


@router.post("/settings/tax-kinds", dependencies=CSRF)
def tax_kind_create(request: Request, code: str = Form(""), name: str = Form(""), periods: list[str] = Form([]),
                    due_rule: str = Form("deadline"), annual_month: str = Form(""),
                    user: User = Depends(admin_user), db: Session = DB):
    code = code.strip().lower()
    try:
        if not code or not code.replace("_", "").isalnum() or not code.isascii():
            raise ValueError("代码只能用英文字母、数字和下划线")
        if db.get(TaxKind, code) is not None:
            raise ValueError("代码已存在")
        if not name.strip():
            raise ValueError("名称不能为空")
        periods = [p for p in periods if p in PERIOD_NAMES]
        if not periods:
            raise ValueError("至少选一个周期")
        due_rules.validate(due_rule)
        am = int(annual_month) if annual_month.strip() else None
        if "year" in periods and not (am and 1 <= am <= 12):
            raise ValueError("按年申报的要填申报月份（1～12）")
    except ValueError as e:
        flash(request, str(e), "error")
        return _redirect("/settings#taxes")
    db.add(TaxKind(code=code, name=name.strip(), periods=",".join(periods), due_rule=due_rule.strip(),
                   annual_month=am, builtin=False, sort=100))
    services.audit(db, user, "加税种", code, name)
    flash(request, f"已添加税种：{name}")
    return _redirect("/settings#taxes")


@router.get("/healthz")
def healthz():
    return {"ok": True, "time": clock.now().isoformat()}
