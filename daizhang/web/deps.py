"""网页公用：数据库会话、当前用户、CSRF、提示消息、模板。"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from importlib import resources
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from .. import __version__, services
from ..core.generator import CATEGORY_NAMES
from ..core.periods import belong_label
from ..core.status import COLOR_NAMES, STATUS_NAMES
from ..models import User

templates = Jinja2Templates(directory=str(resources.files("daizhang").joinpath("templates")))
templates.env.globals.update(
    STATUS_NAMES=STATUS_NAMES,
    CATEGORY_NAMES=CATEGORY_NAMES,
    COLOR_NAMES=COLOR_NAMES,
    belong_label=belong_label,
    version=__version__,
    describe_rule=services.describe_rule,
)
templates.env.filters["dt"] = services.now_str
templates.env.filters["md"] = lambda d: f"{d.month}月{d.day}日" if d else ""
templates.env.filters["ymd"] = lambda d: d.strftime("%Y-%m-%d") if d else ""


class LoginRequired(Exception):
    pass


class PasswordChangeRequired(Exception):
    pass


def get_db(request: Request) -> Iterator[Session]:
    """每个请求一个数据库会话。

    页面里一律用下面的 DB（即 Depends(get_db, scope="function")）：这样在页面函数返回后、响应发出前就提交，
    浏览器跟着跳转去读时一定能读到刚改的数据（默认要等响应发出后才提交，会读到旧数据）。
    """
    s = request.app.state.Session()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


# 页面里取数据库会话一律用它
DB = Depends(get_db, scope="function")


def optional_user(request: Request, db: Session = DB) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    u = db.get(User, uid)
    if u is None or not u.active:
        request.session.clear()
        return None
    return u


def current_user(request: Request, user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise LoginRequired()
    if user.must_change_password and request.url.path not in ("/account/password", "/logout"):
        raise PasswordChangeRequired()
    return user


def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "只有管理员可以操作")
    return user


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


async def check_csrf(request: Request) -> None:
    form = await request.form()
    sent = form.get("csrf") or request.headers.get("x-csrf-token", "")
    expected = request.session.get("csrf", "")
    if not expected or not secrets.compare_digest(str(sent), expected):
        raise HTTPException(400, "页面已过期，请刷新后重试")


def flash(request: Request, message: str, kind: str = "ok") -> None:
    # 要重新赋值：只改列表内容，会话可能不会保存
    request.session["flash"] = [*request.session.get("flash", []), [kind, message]]


def safe_next(target: str | None, default: str = "/board") -> str:
    """只允许跳回本站的相对路径。"""
    if not target:
        return default
    p = urlparse(target)
    if p.scheme or p.netloc or not target.startswith("/") or target.startswith("//"):
        return default
    return target


def render(request: Request, name: str, ctx: dict | None = None, status_code: int = 200,
           user: User | None = None):
    ctx = dict(ctx or {})
    ctx.setdefault("user", user)
    ctx["csrf"] = csrf_token(request)
    ctx["flashes"] = request.session.pop("flash", [])
    ctx["firm_name"] = request.app.state.firm_name_cache
    ctx["path"] = request.url.path
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
