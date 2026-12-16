import re
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from daizhang import clock, config, services
from daizhang.core.periods import WorkMonth
from daizhang.models import Client, Document, Task, User
from daizhang.web.app import create_app
from daizhang.web.deps import safe_next

WM = WorkMonth(2026, 12)


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k in ("DAIZHANG_CONFIG", "DAIZHANG_BASE_URL", "DAIZHANG_SECRET_KEY", "DAIZHANG_SCHEDULER"):
        monkeypatch.delenv(k, raising=False)
    cfg = config.load(tmp_path / "data")
    cfg.scheduler = False
    cfg.max_upload_mb = 1
    app = create_app(cfg)
    with app.state.Session() as s:
        admin = services.create_user(s, "admin", "管理员", "admin123", "admin", "a@example.com")
        li = services.create_user(s, "li", "李会计", "li123456", "accountant", "li@example.com")
        zhou = services.create_user(s, "zhou", "周会计", "zhou1234", "accountant")
        services.create_client(s, name="甲公司（示例）", template_code="small_q", owner_user_id=li.id,
                               short_name="甲公司")
        services.create_client(s, name="乙公司（示例）", template_code="general", owner_user_id=zhou.id)
        services.generate_month(s, WM)
        s.commit()
        app.state.ids = {"admin": admin.id, "li": li.id, "zhou": zhou.id}
    return app


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m, "页面里没有 csrf"
    return m.group(1)


def login(client: TestClient, username: str, password: str):
    r = client.get("/login")
    tok = _csrf(r.text)
    return client.post("/login", data={"csrf": tok, "username": username, "password": password, "next": ""},
                       follow_redirects=False), tok


def _client_id(app, name):
    with app.state.Session() as s:
        return s.scalar(select(Client.id).where(Client.name == name))


def test_requires_login(app):
    with TestClient(app) as c:
        r = c.get("/board", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/login")
        assert c.get("/healthz").json()["ok"]


def test_login_and_csrf(app):
    with TestClient(app) as c:
        r, tok = login(c, "li", "wrong")
        assert r.headers["location"] == "/login"
        r = c.post("/login", data={"username": "li", "password": "li123456"})
        assert r.status_code == 400  # 没带 csrf
        r, tok = login(c, "li", "li123456")
        assert r.status_code == 303 and r.headers["location"] == "/board"
        assert "甲公司" in c.get("/board").text
        r = c.post("/logout", data={"csrf": "bad"})
        assert r.status_code == 400


def test_login_rate_limit(app):
    with TestClient(app) as c:
        for _ in range(10):
            login(c, "li", "wrong")
        r, _ = login(c, "li", "li123456")
        assert r.headers["location"] == "/login"  # 被限流，没登进去


def test_forced_password_change(app):
    with app.state.Session() as s:
        u = s.get(User, app.state.ids["li"])
        u.must_change_password = True
        s.commit()
    with TestClient(app) as c:
        login(c, "li", "li123456")
        r = c.get("/board", follow_redirects=False)
        assert r.headers["location"] == "/account/password"
        tok = _csrf(c.get("/account/password").text)
        r = c.post("/account/password", data={"csrf": tok, "old": "li123456", "new": "short", "new2": "short"},
                   follow_redirects=False)
        assert r.headers["location"] == "/account/password"
        r = c.post("/account/password", data={"csrf": tok, "old": "li123456", "new": "newpass99",
                                              "new2": "newpass99"}, follow_redirects=False)
        assert r.headers["location"] == "/board"
        assert c.get("/board", follow_redirects=False).status_code == 200


def test_accountant_sees_only_own(app):
    yi = _client_id(app, "乙公司（示例）")
    jia = _client_id(app, "甲公司（示例）")
    with TestClient(app) as c:
        login(c, "li", "li123456")
        board = c.get("/board").text
        assert "甲公司" in board and "乙公司" not in board
        assert c.get(f"/clients/{yi}").status_code == 404
        assert c.get(f"/clients/{jia}").status_code == 200
        assert c.get("/settings").status_code == 403
        with app.state.Session() as s:
            other_task = s.scalar(select(Task.id).where(Task.client_id == yi))
        tok = _csrf(c.get("/board").text)
        r = c.post(f"/tasks/{other_task}/status", data={"csrf": tok, "status": "done"})
        assert r.status_code == 404


def test_task_status_change(app):
    jia = _client_id(app, "甲公司（示例）")
    with TestClient(app) as c:
        login(c, "li", "li123456")
        tok = _csrf(c.get("/board").text)
        with app.state.Session() as s:
            tid = s.scalar(select(Task.id).where(Task.client_id == jia, Task.item_key == "bookkeep"))
        r = c.post(f"/tasks/{tid}/status", data={"csrf": tok, "status": "done", "note": "已核",
                                                 "next": "/board?month=2026-12"}, follow_redirects=False)
        assert r.headers["location"] == f"/board?month=2026-12#c{jia}"
        # next 指向外站时不跳出去
        r = c.post(f"/tasks/{tid}/status", data={"csrf": tok, "status": "done", "next": "https://evil.example"},
                   follow_redirects=False)
        assert r.headers["location"].startswith("/board")
    with app.state.Session() as s:
        t = s.get(Task, tid)
        assert t.status == "done" and t.note == "已核" and t.done_by == app.state.ids["li"]


def test_safe_next():
    assert safe_next("/board?month=2026-12") == "/board?month=2026-12"
    for bad in ["https://x.com", "//x.com", "javascript:alert(1)", "board", None, ""]:
        assert safe_next(bad) == "/board"


def test_create_client_and_items(app):
    with TestClient(app) as c:
        login(c, "li", "li123456")
        tok = _csrf(c.get("/clients/new").text)
        r = c.post("/clients/new", data={"csrf": tok, "name": "丙公司（示例）", "template": "general",
                                         "service_start": "2026-12"}, follow_redirects=False)
        assert r.status_code == 303
        cid = int(r.headers["location"].rsplit("/", 1)[1])
        with app.state.Session() as s:
            cl = s.get(Client, cid)
            assert cl.owner_user_id == app.state.ids["li"]  # 会计建的客户归自己
            assert s.scalar(select(Task).where(Task.client_id == cid)) is not None
        r = c.post(f"/clients/{cid}/items/add", data={"csrf": tok, "item_type": "file", "ref_code": "iit_y",
                                                      "period": "month"}, follow_redirects=True)
        assert "不能按月报" in r.text
        r = c.post("/clients/new", data={"csrf": tok, "name": "", "template": "general"})
        assert r.status_code == 400


def test_upload_flow(app):
    jia = _client_id(app, "甲公司（示例）")
    with TestClient(app) as staff:
        login(staff, "li", "li123456")
        tok = _csrf(staff.get(f"/clients/{jia}").text)
        page = staff.post(f"/clients/{jia}/links", data={"csrf": tok, "month": "2026-12"}).text
        url = re.search(r'id="lk\d+" type="text" value="([^"]+)"', page).group(1)
        path = url.split("testserver", 1)[1]
        # 第二版：链接可以重复查看；再点一次沿用同一条
        assert url in staff.get(f"/clients/{jia}?month=2026-12").text
        page2 = staff.post(f"/clients/{jia}/links", data={"csrf": tok, "month": "2026-12"}).text
        assert "沿用" in page2 and len(re.findall(r'id="lk\d+"', page2)) == 1

    with TestClient(app) as customer:  # 客户：没有登录
        r = customer.get(path)
        assert r.status_code == 200 and "甲公司（示例）" in r.text and "银行流水" in r.text
        assert r.headers["cache-control"] == "no-store"
        r = customer.post(path, data={"doc_kind": "bank"},
                          files=[("files", ("../../流水 11月.pdf", b"%PDF-1.4 demo", "application/pdf")),
                                 ("files", ("evil.exe", b"MZ", "application/octet-stream")),
                                 ("files", ("big.pdf", b"0" * (1024 * 1024 + 1), "application/pdf"))])
        assert r.status_code == 200
        assert "流水 11月.pdf 已收到" in r.text
        assert "不支持的文件类型" in r.text and "太大" in r.text
        assert customer.get(path[:-2] + "xx").status_code == 404
        assert customer.get("/board", follow_redirects=False).status_code == 303

    cfg = app.state.cfg
    with app.state.Session() as s:
        docs = s.scalars(select(Document)).all()
        assert len(docs) == 1
        d = docs[0]
        assert d.original_name == "流水 11月.pdf" and d.source == "link"
        f = cfg.files_dir / d.stored_path
        assert f.is_file() and f.read_bytes() == b"%PDF-1.4 demo"
        assert cfg.files_dir.resolve() in f.resolve().parents
        assert d.stored_path.startswith("C001_甲公司/2026-11/银行流水/")
        t = s.scalar(select(Task).where(Task.client_id == jia, Task.item_key == "collect:bank"))
        assert t.status == "received"
        doc_id = d.id

    with TestClient(app) as other:
        login(other, "zhou", "zhou1234")
        assert other.get(f"/documents/{doc_id}").status_code == 404
    with TestClient(app) as owner:
        login(owner, "li", "li123456")
        r = owner.get(f"/documents/{doc_id}")
        assert r.status_code == 200 and r.content == b"%PDF-1.4 demo"


def test_expired_and_revoked_link(app):
    jia = _client_id(app, "甲公司（示例）")
    with app.state.Session() as s:
        cl = s.get(Client, jia)
        link, token = services.create_upload_link(s, cl, WM, None, 1, app.state.cfg.secret_key)
        s.commit()
        link_id = link.id
    with TestClient(app) as c:
        assert c.get(f"/u/{token}").status_code == 200
        clock.freeze(datetime(2027, 1, 1, 0, 0, 0))
        r = c.get(f"/u/{token}")
        assert r.status_code == 404 and "链接已过期" in r.text
        r = c.post(f"/u/{token}", files=[("files", ("a.pdf", b"1", "application/pdf"))], data={"doc_kind": "bank"})
        assert r.status_code == 404
        clock.freeze(datetime(2026, 12, 10, 9, 0, 0))
        login(c, "li", "li123456")
        tok = _csrf(c.get(f"/clients/{jia}").text)
        c.post(f"/links/{link_id}/revoke", data={"csrf": tok})
        assert "链接已作废" in c.get(f"/u/{token}").text


def test_export_download(app):
    with TestClient(app) as c:
        login(c, "admin", "admin123")
        r = c.get("/export?month=2026-12")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
        assert "2026-12.xlsx" in r.headers["content-disposition"]
        assert r.content[:2] == b"PK"


def test_calendar_official_deadline_updates_tasks(app):
    with TestClient(app) as c:
        login(c, "admin", "admin123")
        page = c.get("/calendar?year=2026").text
        assert "税总办征科函〔2025〕64号" in page
        tok = _csrf(page)
        r = c.post("/calendar/deadline", data={"csrf": tok, "year": 2026, "month": 12, "deadline": "2026-12-18",
                                               "source": "测试"}, follow_redirects=True)
        assert "12月18日" in r.text
        with app.state.Session() as s:
            vat = s.scalar(select(Task).where(Task.item_key == "file:vat", Task.work_month == "2026-12"))
            assert vat.due_date.isoformat() == "2026-12-18"
        r = c.post("/calendar/deadline", data={"csrf": tok, "year": 2026, "month": 12, "deadline": "2027-01-01"},
                   follow_redirects=True)
        assert "当月之内" in r.text
        files = {"file": ("2028.json", '{"year": 2028, "holidays": [{"name": "元旦", "start": "2028-01-01", '
                                       '"end": "2028-01-03"}], "workdays": [], "deadlines": {}}'.encode(),
                          "application/json")}
        r = c.post("/calendar/import", data={"csrf": tok}, files=files, follow_redirects=True)
        assert "导入完成" in r.text
        r = c.post("/calendar/import", data={"csrf": tok},
                   files={"file": ("x.json", b"not json", "application/json")}, follow_redirects=True)
        assert "格式不对" in r.text


def test_settings_and_users(app):
    with TestClient(app) as c:
        login(c, "admin", "admin123")
        tok = _csrf(c.get("/settings").text)
        r = c.post("/settings", data={"csrf": tok, "th_red": "9", "th_yellow": "3"}, follow_redirects=True)
        assert "没有保存" in r.text
        r = c.post("/settings", data={"csrf": tok, "firm_name": "测试事务所", "smtp_password": ""},
                   follow_redirects=True)
        assert "测试事务所" in r.text
        r = c.post("/settings/users", data={"csrf": tok, "username": "wang", "display_name": "王会计"},
                   follow_redirects=True)
        pw = re.search(r'id="newpw" type="text" value="([^"]+)"', r.text).group(1)
        with app.state.Session() as s:
            assert s.scalar(select(User).where(User.username == "wang")).must_change_password
    with TestClient(app) as c2:
        r, _ = login(c2, "wang", pw)
        assert r.headers["location"] == "/board"
        assert c2.get("/board", follow_redirects=False).headers["location"] == "/account/password"


def test_all_pages_render(app):
    jia = _client_id(app, "甲公司（示例）")
    with TestClient(app) as c:
        login(c, "admin", "admin123")
        for p in ["/board", "/board?month=2027-01&alert=1&q=甲", "/todos", "/clients", "/clients/new",
                  f"/clients/{jia}", "/calendar", "/calendar?year=2030", "/settings", "/account",
                  "/calendar/2027.json"]:
            r = c.get(p)
            assert r.status_code == 200, p
        assert c.get("/clients/99999").status_code == 404
        assert c.get("/nope").status_code == 404
