"""回归测试：改完数据后，响应发出时数据库里必须已经是新值。

以前数据库会话在响应发出后才提交，浏览器跟着跳转去读，偶尔会读到旧数据
（例如刚改完密码，又被要求改密码）。
"""

import re

from fastapi.testclient import TestClient
from sqlalchemy import select

from daizhang import config, services
from daizhang.core.periods import WorkMonth
from daizhang.models import Task, User
from daizhang.web.app import create_app


class _Probe:
    """纯 ASGI 中间件：在响应开始发出的那一刻，查一次数据库。"""

    def __init__(self, app, check):
        self.app = app
        self.check = check
        self.seen = []

    async def __call__(self, scope, receive, send):
        async def _send(message):
            if message["type"] == "http.response.start" and scope.get("method") == "POST":
                self.seen.append((scope["path"], self.check()))
            await send(message)

        await self.app(scope, receive, _send)


def test_data_is_committed_before_response(tmp_path, monkeypatch):
    for k in ("DAIZHANG_CONFIG", "DAIZHANG_BASE_URL", "DAIZHANG_SECRET_KEY", "DAIZHANG_SCHEDULER"):
        monkeypatch.delenv(k, raising=False)
    cfg = config.load(tmp_path / "data")
    cfg.scheduler = False
    app = create_app(cfg)
    with app.state.Session() as s:
        u = services.create_user(s, "li", "李会计", "old12345", "accountant", must_change=True)
        services.create_client(s, name="甲公司（示例）", template_code="small_q", owner_user_id=u.id)
        services.generate_month(s, WorkMonth(2026, 12))
        tid = s.scalar(select(Task.id).where(Task.item_key == "bookkeep"))
        s.commit()

    def check():
        with app.state.Session() as s:
            return (s.scalar(select(User.must_change_password).where(User.username == "li")),
                    s.get(Task, tid).status)

    probe = _Probe(app, check)
    with TestClient(probe) as c:
        tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
        c.post("/login", data={"csrf": tok, "username": "li", "password": "old12345", "next": ""},
               follow_redirects=False)
        c.post("/account/password", data={"csrf": tok, "old": "old12345", "new": "new12345", "new2": "new12345"},
               follow_redirects=False)
        c.post(f"/tasks/{tid}/status", data={"csrf": tok, "status": "done"}, follow_redirects=False)
    seen = dict(probe.seen)
    assert seen["/account/password"][0] is False  # 响应发出时已不再要求改密码
    assert seen[f"/tasks/{tid}/status"][1] == "done"
