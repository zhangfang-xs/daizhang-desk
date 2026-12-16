"""客户免登录上传页。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from .. import services, upload_notify
from ..core.periods import WorkMonth, belong_label
from ..core.uploads import ALLOWED_EXTENSIONS, UploadError
from ..models import DocKind, Document
from .deps import (
    DB,
    render,
)

router = APIRouter()
log = logging.getLogger("daizhang.upload")


def _ip(request: Request) -> str:
    return request.client.host if request.client else "-"


def _notify_after_upload(app: FastAPI, client_id: int, work_month: str, doc_ids: list[int], note: str,
                         base_url: str) -> None:
    """响应发出后再通知会计，客户不用等推送。"""
    s = app.state.Session()
    try:
        upload_notify.notify_upload(s, client_id, work_month, doc_ids, note, base_url)
        s.commit()
    except Exception:
        s.rollback()
        log.exception("上传通知发送出错")
    finally:
        s.close()


def _page(request: Request, db: Session, token: str, link, problem: str | None, status_code: int = 200,
          results: list | None = None):
    ctx = {"token": token, "problem": problem, "results": results or [],
           "accept": ",".join(sorted(ALLOWED_EXTENSIONS)),
           "max_mb": request.app.state.cfg.max_upload_mb}
    if link is not None and problem is None:
        c = link.client
        wm = WorkMonth.parse(link.work_month)
        ctx.update({
            "client_name": c.name,
            "wm": wm,
            "belong": belong_label(services.collect_belong_period(db, c.id, wm, "bank")),
            "missing": services.missing_docs(db, c, wm),
            "doc_kinds": db.scalars(select(DocKind).order_by(DocKind.sort)).all(),
            "uploaded": db.scalars(select(Document).where(Document.upload_link_id == link.id,
                                                          Document.deleted_at.is_(None))
                                   .order_by(Document.uploaded_at)).all(),
            "expires": link.expires_at,
        })
    resp = render(request, "upload.html", ctx, status_code=status_code)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/u/{token}")
def upload_page(request: Request, token: str, db: Session = DB):
    if not request.app.state.page_limiter.allow(_ip(request)):
        return _page(request, db, "", None, "访问太频繁，请稍后再试", 429)
    link = services.find_link(db, token)
    problem = services.link_problem(link)
    return _page(request, db, token, link, problem, 404 if problem else 200,
                 request.session.pop("upload_results", None))


@router.post("/u/{token}")
async def upload_submit(request: Request, token: str, db: Session = DB):
    link = services.find_link(db, token)
    problem = services.link_problem(link)
    if problem:
        return _page(request, db, token, None, problem, 404)
    form = await request.form()
    cfg = request.app.state.cfg
    limiter = request.app.state.upload_limiter
    wm = WorkMonth.parse(link.work_month)
    doc_kind = str(form.get("doc_kind") or "")
    note = str(form.get("note") or "")
    results = []
    saved_ids: list[int] = []
    files = [f for f in form.getlist("files") if hasattr(f, "filename") and f.filename]
    if not files:
        results.append(["error", "没有选择文件"])
    for f in files:
        if not limiter.allow(_ip(request)):
            results.append(["error", "上传太频繁，请稍后再试"])
            break
        data = await f.read(cfg.max_upload_bytes + 1)
        try:
            doc = services.save_document(db, cfg.files_dir, link.client, wm, doc_kind, f.filename, data,
                                         source="link", max_bytes=cfg.max_upload_bytes, link=link, note=note)
            saved_ids.append(doc.id)
            results.append(["ok", f"{doc.original_name} 已收到"])
        except UploadError as e:
            results.append(["error", f"{f.filename}：{e}"])
    request.session["upload_results"] = results
    task = None
    if saved_ids:
        base_url = request.app.state.cfg.base_url or str(request.base_url).rstrip("/")
        task = BackgroundTask(_notify_after_upload, request.app, link.client_id, link.work_month, saved_ids,
                              note, base_url)
    return RedirectResponse(f"/u/{token}", status_code=303, background=task)
