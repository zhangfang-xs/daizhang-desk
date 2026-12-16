"""FastAPI 应用组装。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from importlib import resources

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .. import __version__, services
from ..config import Config
from ..core.uploads import RateLimiter
from ..db import make_engine, make_sessionmaker, migrate
from . import pages, public, tools
from .deps import LoginRequired, PasswordChangeRequired, render


def create_app(cfg: Config, *, start_scheduler: bool | None = None) -> FastAPI:
    engine = make_engine(cfg.db_path)
    migrate(engine)
    Session = make_sessionmaker(engine)
    with Session() as s:
        services.seed(s)
        services.ensure_months(s)
        firm = services.get_settings(s)["firm_name"]
        s.commit()

    run_scheduler = cfg.scheduler if start_scheduler is None else start_scheduler

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sched = None
        if run_scheduler:
            from ..scheduler import start

            sched = start(app)
        app.state.scheduler = sched
        yield
        if sched is not None:
            sched.shutdown(wait=False)
        engine.dispose()

    app = FastAPI(title="代账月结工作台", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.engine = engine
    app.state.Session = Session
    app.state.firm_name_cache = firm
    app.state.scheduler = None
    app.state.login_limiter = RateLimiter(10, 300)  # 每个 IP 5 分钟 10 次
    app.state.upload_limiter = RateLimiter(60, 600)  # 每个 IP 10 分钟 60 个文件
    app.state.page_limiter = RateLimiter(120, 600)  # 上传页每个 IP 10 分钟 120 次

    app.add_middleware(SessionMiddleware, secret_key=cfg.secret_key, session_cookie="dz_session",
                       max_age=7 * 24 * 3600, same_site="lax",
                       https_only=cfg.base_url.startswith("https://"))

    static_dir = resources.files("daizhang").joinpath("static")
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    app.include_router(public.router)
    app.include_router(tools.router)  # 要在 pages 之前
    app.include_router(pages.router)

    @app.exception_handler(LoginRequired)
    async def _login(request: Request, _exc):
        nxt = request.url.path
        if request.url.query:
            nxt += "?" + request.url.query
        return RedirectResponse(f"/login?next={nxt}" if request.method == "GET" else "/login", 303)

    @app.exception_handler(PasswordChangeRequired)
    async def _pwd(request: Request, _exc):
        return RedirectResponse("/account/password", 303)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/static"):
            return PlainTextResponse(str(exc.detail), status_code=exc.status_code)
        msg = exc.detail if isinstance(exc.detail, str) else "出错了"
        if exc.status_code == 404 and msg == "Not Found":
            msg = "页面不存在"
        return render(request, "error.html", {"code": exc.status_code, "message": msg},
                      status_code=exc.status_code)

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        if resp.headers.get("content-type", "").startswith("text/html"):
            # 页面里有客户资料，不让浏览器缓存
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    return app
