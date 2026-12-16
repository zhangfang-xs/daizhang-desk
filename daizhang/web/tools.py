"""第二版新增的页面：催资料、批量导入导出、批量改状态、删资料、备份、操作日志、渠道测试。

这个路由要在 pages 之前登记：/clients/import 等路径要先于 /clients/{client_id} 匹配。
"""

from __future__ import annotations

import json
import secrets
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import backup, client_io, clock, jobs, remind, services
from ..core.generator import CATEGORIES
from ..core.periods import WorkMonth
from ..core.status import STATUSES
from ..models import AuditLog, Client, Document, NotifyLog, User
from ..notify import CHANNELS, NotifyError
from .deps import (
    DB,
    admin_user,
    check_csrf,
    current_user,
    flash,
    render,
    safe_next,
)

router = APIRouter()
CSRF = [Depends(check_csrf)]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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


def _client(db: Session, user: User, client_id: int) -> Client:
    c = db.get(Client, client_id)
    if c is None or not services.can_see(user, c):
        raise HTTPException(404, "没有这个客户")
    return c


def _download(data: bytes, name: str, media: str = XLSX) -> Response:
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


# ---------- 催资料 ----------


def _last_sent(db: Session, client_ids: list[int], wm: WorkMonth) -> dict[int, NotifyLog]:
    out: dict[int, NotifyLog] = {}
    if not client_ids:
        return out
    q = (select(NotifyLog).where(NotifyLog.client_id.in_(client_ids), NotifyLog.work_month == str(wm),
                                 NotifyLog.channel == remind.CHANNEL)
         .order_by(NotifyLog.sent_at))
    for log in db.scalars(q):
        out[log.client_id] = log
    return out


@router.get("/remind")
def remind_page(request: Request, month: str = "", user: User = Depends(current_user),
                db: Session = DB):
    wm = _month(month)
    pending = remind.pending_clients(db, user, wm)
    texts = request.session.pop("remind_texts", None) or {}
    st = services.get_settings(db)
    return render(request, "remind.html", {
        "wm": wm, "prev": wm.add(-1), "next": wm.add(1), "pending": pending, "texts": texts,
        "last": _last_sent(db, [p.client.id for p in pending], wm),
        "auto_on": st["client_remind_enabled"] == "1", "remind_days": st["client_remind_days"],
        "local_base": remind.is_local_url(_base(request)), "today": clock.today(),
    }, user=user)


@router.post("/remind/texts", dependencies=CSRF)
def remind_texts(request: Request, month: str = Form(""), client_id: int = Form(0),
                 user: User = Depends(current_user), db: Session = DB):
    """生成催资料文案（会沿用或新建上传链接）。"""
    wm = _month(month)
    cfg = request.app.state.cfg
    texts = {}
    for p in remind.pending_clients(db, user, wm):
        if client_id and p.client.id != client_id:
            continue
        text, _ = remind.message_for(db, p, wm, user=user, secret=cfg.secret_key, base_url=_base(request),
                                     link_days=cfg.link_days)
        texts[str(p.client.id)] = text
    if client_id:
        request.session["remind_text"] = texts.get(str(client_id), "")
        if not texts:
            flash(request, "这户本月资料已经齐了", "ok")
        return _redirect(f"/clients/{client_id}?month={wm}#remind")
    request.session["remind_texts"] = texts
    flash(request, f"已生成 {len(texts)} 户的催资料文案")
    return _redirect(f"/remind?month={wm}")


@router.post("/remind/email", dependencies=CSRF)
def remind_email(request: Request, month: str = Form(""), client_id: int = Form(0), next: str = Form(""),
                 user: User = Depends(current_user), db: Session = DB):
    wm = _month(month)
    cfg = request.app.state.cfg
    sent, failed = 0, []
    for p in remind.pending_clients(db, user, wm):
        if client_id and p.client.id != client_id:
            continue
        if not client_id and not p.client.contact_email:
            continue
        try:
            remind.send_email(db, p, wm, user=user, secret=cfg.secret_key, base_url=_base(request),
                              link_days=cfg.link_days)
            sent += 1
        except NotifyError as e:
            failed.append(f"{p.client.display_name}：{e}")
    if sent:
        flash(request, f"已给 {sent} 户发催资料邮件")
    for f in failed[:10]:
        flash(request, f, "error")
    if not sent and not failed:
        flash(request, "没有可发的客户（资料已齐或没填邮箱）", "error")
    return _redirect(safe_next(next, f"/remind?month={wm}"))


# ---------- 批量改状态、删资料 ----------


@router.post("/clients/{client_id}/bulk", dependencies=CSRF)
def bulk_status(request: Request, client_id: int, month: str = Form(""), category: str = Form(""),
                status: str = Form("done"), next: str = Form(""), user: User = Depends(current_user),
                db: Session = DB):
    c = _client(db, user, client_id)
    wm = _month(month)
    if status not in STATUSES or (category and category not in CATEGORIES):
        raise HTTPException(400, "参数不对")
    n = services.bulk_set_status(db, c, wm, status, user, category or None)
    flash(request, f"{c.display_name}：已改 {n} 项")
    return _redirect(safe_next(next, f"/board?month={wm}") + f"#c{c.id}")


@router.post("/documents/{doc_id}/delete", dependencies=CSRF)
def document_delete(request: Request, doc_id: int, user: User = Depends(current_user),
                    db: Session = DB):
    d = db.get(Document, doc_id)
    if d is None or d.deleted_at is not None or not services.can_see(user, d.client):
        raise HTTPException(404, "没有这个文件")
    services.delete_document(db, request.app.state.cfg.files_dir, d, user)
    flash(request, f"已删除 {d.original_name}（文件移到了数据目录的 files/.回收站）")
    return _redirect(f"/clients/{d.client_id}?month={d.work_month}#docs")


# ---------- 客户导入导出 ----------


def _import_dir(request: Request):
    d = request.app.state.cfg.data_dir / "tmp"
    d.mkdir(exist_ok=True)
    return d


@router.get("/clients/import")
def import_page(request: Request, user: User = Depends(current_user)):
    return render(request, "client_import.html", {"rows": None}, user=user)


@router.get("/clients/import/template.xlsx")
def import_template(user: User = Depends(current_user), db: Session = DB):
    return _download(client_io.template_bytes(db), "客户导入模板.xlsx")


@router.get("/clients/export.xlsx")
def clients_export(user: User = Depends(current_user), db: Session = DB):
    return _download(client_io.export_bytes(db, user), f"客户清单_{clock.today():%Y%m%d}.xlsx")


@router.post("/clients/import", dependencies=CSRF)
async def import_check(request: Request, user: User = Depends(current_user), db: Session = DB):
    form = await request.form()
    f = form.get("file")
    data = await f.read(10 * 1024 * 1024 + 1) if f is not None and getattr(f, "filename", "") else b""
    if not data:
        flash(request, "请选择要导入的文件", "error")
        return _redirect("/clients/import")
    if len(data) > 10 * 1024 * 1024:
        flash(request, "文件太大（超过 10 MB）", "error")
        return _redirect("/clients/import")
    try:
        rows = client_io.parse(db, data, user)
    except ValueError as e:
        flash(request, str(e), "error")
        return _redirect("/clients/import")
    token = ""
    bad = sum(1 for r in rows if not r.ok)
    if rows and not bad:
        token = secrets.token_hex(16)
        payload = {"user": user.id, "rows": [r.to_json() for r in rows]}
        (_import_dir(request) / f"import-{token}.json").write_text(json.dumps(payload, ensure_ascii=False),
                                                                    encoding="utf-8")
    return render(request, "client_import.html", {"rows": rows, "bad": bad, "token": token}, user=user)


@router.post("/clients/import/confirm", dependencies=CSRF)
def import_confirm(request: Request, token: str = Form(""), user: User = Depends(current_user),
                   db: Session = DB):
    if not token.isalnum() or len(token) != 32:
        raise HTTPException(400, "参数不对")
    path = _import_dir(request) / f"import-{token}.json"
    if not path.is_file():
        flash(request, "导入已过期或已完成，请重新上传", "error")
        return _redirect("/clients/import")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("user") != user.id:
        raise HTTPException(403, "不是你上传的文件")
    names = {r["values"]["name"] for r in payload["rows"]}
    if db.scalar(select(Client.id).where(Client.name.in_(names))):
        path.unlink(missing_ok=True)
        flash(request, "检查之后又有了同名客户，请重新上传检查", "error")
        return _redirect("/clients/import")
    try:
        created = client_io.import_rows(db, payload["rows"], user)
    except ValueError as e:
        flash(request, f"导入失败：{e}", "error")
        return _redirect("/clients/import")
    path.unlink(missing_ok=True)
    db.flush()
    ids = [c.id for c in created]
    wm = _month(None)
    services.generate_month(db, wm, ids)
    services.generate_month(db, wm.add(1), ids)
    flash(request, f"已导入 {len(created)} 户客户，本月和下月清单已生成")
    return _redirect("/clients")


# ---------- 设置：渠道测试、备份、操作日志 ----------


@router.post("/settings/test", dependencies=CSRF)
def settings_test(request: Request, channel: str = Form("email"), user: User = Depends(admin_user),
                  db: Session = DB):
    if channel not in CHANNELS:
        raise HTTPException(400, "参数不对")
    if channel == "email" and not user.email:
        flash(request, "先在“我的账号”里填上你的邮箱", "error")
        return _redirect("/settings#notify")
    try:
        flash(request, jobs.send_test(db, user, channel))
    except NotifyError as e:
        flash(request, str(e), "error")
    return _redirect("/settings#notify")


@router.post("/settings/backup", dependencies=CSRF)
def backup_now(request: Request, user: User = Depends(admin_user), db: Session = DB):
    keep = int(services.get_settings(db).get("backup_keep") or 14)
    b = backup.make_backup(request.app.state.cfg, keep)
    services.audit(db, user, "手动备份", b.name)
    flash(request, f"已备份：{b.name}（{b.size / 1024 / 1024:.1f} MB）")
    return _redirect("/settings#backup")


@router.get("/settings/backups/{name}")
def backup_download(name: str, request: Request, user: User = Depends(admin_user)):
    p = backup.find_backup(request.app.state.cfg, name)
    if p is None:
        raise HTTPException(404, "没有这个备份")
    return FileResponse(p, filename=p.name, media_type="application/zip")


@router.get("/settings/audit")
def audit_page(request: Request, q: str = "", user: User = Depends(admin_user), db: Session = DB):
    query = select(AuditLog).order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(500)
    logs = db.scalars(query).all()
    if q:
        kw = q.strip()
        logs = [x for x in logs if kw in x.action or kw in x.target or kw in x.detail]
    names = {u.id: u.display_name for u in db.scalars(select(User))}
    return render(request, "audit.html", {"logs": logs[:300], "names": names, "q": q}, user=user)
