"""第二版功能：链接重复查看、催资料、群机器人、数据库升级、导入导出、批量改状态、删资料、备份。"""

import base64
import hashlib
import hmac
import json
import re
import sqlite3
import threading
import zipfile
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from daizhang import backup, client_io, clock, config, jobs, remind, services
from daizhang.core.digest import DigestItem, build
from daizhang.core.periods import WorkMonth
from daizhang.core.status import DONE, NA, RECEIVED, TODO
from daizhang.db import make_engine, make_sessionmaker, migrate
from daizhang.models import Client, Document, NotifyLog, Task, UploadLink
from daizhang.notify import FeishuNotifier, NotifyError, Recipient, WeComNotifier, channel_list
from daizhang.notify.feishu import sign
from daizhang.notify.webhook import fit_bytes
from daizhang.web.app import create_app

from .conftest import TODAY

WM = WorkMonth(2026, 12)
SECRET = "test-secret-key"


def _users(s):
    admin = services.create_user(s, "admin", "管理员", "pass1234", "admin", "a@example.com")
    li = services.create_user(s, "li", "李会计", "pass1234", "accountant", "li@example.com")
    return admin, li


def _client(s, owner, name="甲公司（示例）", **kw):
    return services.create_client(s, name=name, template_code="small_q", owner_user_id=owner.id, **kw)


# ---------- 上传链接 ----------


def test_link_token_can_be_recomputed(session):
    _, li = _users(session)
    c = _client(session, li)
    link, token = services.create_upload_link(session, c, WM, li, 30, SECRET)
    assert link.nonce and token not in (link.nonce, link.token_hash)
    assert services.link_token(link, SECRET) == token
    assert services.link_token(link, "another-secret") is None  # 换了密钥就算不出来
    assert services.find_link(session, token).id == link.id


def test_get_or_create_reuses_valid_link(session):
    _, li = _users(session)
    c = _client(session, li)
    l1, t1, new1 = services.get_or_create_link(session, c, WM, li, 30, SECRET)
    l2, t2, new2 = services.get_or_create_link(session, c, WM, li, 30, SECRET)
    assert new1 and not new2 and l1.id == l2.id and t1 == t2
    services.revoke_link(session, l1, li)
    l3, _, new3 = services.get_or_create_link(session, c, WM, li, 30, SECRET)
    assert new3 and l3.id != l1.id
    # 快过期（不到 3 天）也新建
    l4, _ = services.create_upload_link(session, c, WorkMonth(2027, 1), li, 2, SECRET)
    l5, _, new5 = services.get_or_create_link(session, c, WorkMonth(2027, 1), li, 30, SECRET)
    assert new5 and l5.id != l4.id


def test_old_links_without_nonce_still_work(session):
    _, li = _users(session)
    c = _client(session, li)
    from daizhang.core import uploads
    token = uploads.new_token()
    link = UploadLink(client_id=c.id, work_month=str(WM), token_hash=uploads.hash_token(token), nonce=None,
                      created_at=clock.now(), expires_at=datetime(2027, 1, 30))
    session.add(link)
    session.flush()
    assert services.find_link(session, token).id == link.id
    assert services.link_token(link, SECRET) is None
    assert services.current_link(session, c, WM, SECRET) is None


# ---------- 催资料 ----------


def test_render_template():
    text = remind.render(remind.DEFAULT_TEMPLATE, client="甲公司（示例）", belong="2026-11",
                         missing=["银行流水", "工资表"], due=date(2026, 12, 4),
                         link="https://desk.example.com/u/abc", firm="示例事务所", today=date(2026, 12, 1))
    assert "甲公司（示例）您好" in text
    assert "2026年11月的账务资料还缺：银行流水、工资表" in text
    assert "请在12月4日前通过下面的链接上传" in text
    assert "https://desk.example.com/u/abc" in text and text.endswith("示例事务所")
    late = remind.render(remind.DEFAULT_TEMPLATE, client="甲", belong="2026-11", missing=["银行流水"],
                         due=date(2026, 12, 4), link="L", firm="", today=date(2026, 12, 5))
    assert "请尽快通过下面的链接上传" in late
    assert remind.template_problem("没有链接") is not None
    assert remind.template_problem("{链接}") is None


def test_pending_clients_and_message(session):
    admin, li = _users(session)
    c1 = _client(session, li, short_name="甲公司")
    c2 = _client(session, admin, name="乙公司（示例）")
    services.generate_month(session, WM)
    for t in session.scalars(select(Task).where(Task.client_id == c2.id, Task.category == "collect")):
        services.set_task_status(session, t, DONE, admin)
    pend = remind.pending_clients(session, admin, WM)
    assert [p.client.id for p in pend] == [c1.id]
    assert remind.pending_clients(session, li, WM)[0].names == ["银行流水", "进项发票", "销项发票", "工资表"]
    text, url = remind.message_for(session, pend[0], WM, user=li, secret=SECRET, base_url="https://d.example.com",
                                   link_days=30)
    assert url.startswith("https://d.example.com/u/") and url in text
    # 再生成一次沿用同一条链接
    _, url2 = remind.message_for(session, pend[0], WM, user=li, secret=SECRET, base_url="https://d.example.com",
                                 link_days=30)
    assert url2 == url


def test_send_email_rules(session, monkeypatch):
    admin, li = _users(session)
    c = _client(session, li, contact_email="client1@example.com")
    services.generate_month(session, WM)
    p = remind.pending_clients(session, admin, WM)[0]
    with pytest.raises(NotifyError, match="本机地址"):
        remind.send_email(session, p, WM, user=li, secret=SECRET, base_url="http://127.0.0.1:8790", link_days=30)
    sent = []
    monkeypatch.setattr("daizhang.notify.email.EmailNotifier.send_message", lambda self, msg: sent.append(msg))
    services.set_settings(session, {"smtp_host": "smtp.example.com", "smtp_from": "bot@example.com",
                                    "firm_name": "示例事务所"})
    to = remind.send_email(session, p, WM, user=li, secret=SECRET, base_url="https://d.example.com", link_days=30)
    assert to == "client1@example.com" and len(sent) == 1
    msg = sent[0]
    assert "示例事务所" in msg["From"] and "client1@example.com" in msg["To"]
    assert "https://d.example.com/u/" in msg.get_content()
    log = session.scalar(select(NotifyLog).where(NotifyLog.client_id == c.id))
    assert log.status == "sent" and log.channel == remind.CHANNEL
    c.contact_email = ""
    with pytest.raises(NotifyError, match="邮箱"):
        remind.send_email(session, p, WM, user=li, secret=SECRET, base_url="https://d.example.com", link_days=30)


def test_remind_days_and_auto(session, monkeypatch):
    admin, li = _users(session)
    c1 = _client(session, li, contact_email="c1@example.com", remind_enabled=True)
    _client(session, li, name="乙公司（示例）", contact_email="c2@example.com", remind_enabled=False)
    _client(session, li, name="丙公司（示例）", contact_email="", remind_enabled=True)
    services.generate_month(session, WM)
    sent = []
    monkeypatch.setattr("daizhang.notify.email.EmailNotifier.send_message", lambda self, msg: sent.append(msg))
    services.set_settings(session, {"smtp_host": "smtp.example.com", "smtp_from": "bot@example.com"})
    kw = {"secret": SECRET, "base_url": "https://d.example.com", "link_days": 30}

    assert remind.auto_remind(session, today=date(2026, 12, 1), **kw) == []  # 总开关没开
    services.set_settings(session, {"client_remind_enabled": "1", "client_remind_days": "1,5,10"})
    assert remind.remind_days(services.get_settings(session)) == [1, 5, 10]
    # 12/5 是周六，顺延到 12/7
    assert not remind.is_remind_day(session, date(2026, 12, 5))
    assert remind.is_remind_day(session, date(2026, 12, 7))
    assert remind.auto_remind(session, today=date(2026, 12, 2), **kw) == []

    clock.freeze(datetime(2026, 12, 1, 8, 30))
    res = {r.client: r.status for r in remind.auto_remind(session, today=date(2026, 12, 1), **kw)}
    assert res == {c1.display_name: "sent", "丙公司（示例）": "skipped"}
    assert len(sent) == 1
    res2 = remind.auto_remind(session, today=date(2026, 12, 1), **kw)  # 同一天不重复
    assert {r.status for r in res2} == {"skipped"} and len(sent) == 1


# ---------- 群机器人 ----------


class _Hook(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append(json.loads(body))
        resp = self.server.reply
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(resp).encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def hook():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    srv.received, srv.reply = [], {"errcode": 0, "code": 0}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, f"http://127.0.0.1:{srv.server_address[1]}/hook"
    srv.shutdown()
    srv.server_close()


def _digest(n=3):
    items = [DigestItem(f"公司{i}（示例）", "增值税（月报）", "2026年11月", date(2026, 12, 15), "未开始", 3)
             for i in range(n)]
    items.append(DigestItem("过期公司（示例）", "记账", "2026年11月", date(2026, 12, 4), "未开始", -4))
    return build("李会计", date(2026, 12, 10), items, 3, "示例事务所")


def test_wecom_markdown_and_mention(hook):
    srv, url = hook
    WeComNotifier(url).send(Recipient("李会计", wecom_id="LiKuaiJi"), _digest())
    msg = srv.received[0]
    assert msg["msgtype"] == "markdown"
    content = msg["markdown"]["content"]
    assert "<@LiKuaiJi>" in content and "已过期 1 项" in content and "公司0（示例）" in content


def test_wecom_error_and_truncation(hook):
    srv, url = hook
    srv.reply = {"errcode": 93000, "errmsg": "invalid webhook url"}
    with pytest.raises(NotifyError, match="93000"):
        WeComNotifier(url).send(Recipient("李会计"), _digest())
    srv.reply = {"errcode": 0}
    WeComNotifier(url).send(Recipient("李会计"), _digest(300))
    content = srv.received[-1]["markdown"]["content"]
    assert len(content.encode("utf-8")) <= 4096 and "请到系统查看" in content


def test_feishu_post_and_sign(hook):
    srv, url = hook
    FeishuNotifier(url, secret="abc", clock=lambda: 1765000000).send(Recipient("李会计", feishu_id="ou_1"), _digest())
    msg = srv.received[0]
    assert msg["msg_type"] == "post" and msg["timestamp"] == "1765000000"
    expected = base64.b64encode(hmac.new(b"1765000000\nabc", b"", hashlib.sha256).digest()).decode()
    assert msg["sign"] == expected == sign("1765000000", "abc")
    post = msg["content"]["post"]["zh_cn"]
    assert post["content"][0][0] == {"tag": "at", "user_id": "ou_1"}
    srv.reply = {"code": 19021, "msg": "sign match fail"}
    with pytest.raises(NotifyError, match="19021"):
        FeishuNotifier(url).send(Recipient("李会计"), _digest())


def test_fit_bytes():
    lines = ["一" * 10] * 10
    assert fit_bytes(lines, 10_000) == lines
    out = fit_bytes(lines, 100)
    assert sum(len(x.encode()) + 1 for x in out) <= 100 and out[-1].startswith("……其余")


def test_multi_channel_digests(session, hook):
    srv, url = hook
    _, li = _users(session)
    li.wecom_id = "LiKuaiJi"
    _client(session, li)
    services.generate_month(session, WM)
    services.set_settings(session, {"notify_channels": "email,wecom", "wecom_webhook": url})
    assert channel_list(services.get_settings(session)) == ["email", "wecom"]
    out = jobs.send_daily_digests(session, TODAY, only_user_id=li.id)
    by = {o.channel: o.status for o in out}
    assert by == {"email": "failed", "wecom": "sent"}  # 邮件没配 SMTP
    assert "<@LiKuaiJi>" in srv.received[0]["markdown"]["content"]
    assert session.scalar(select(func.count()).select_from(NotifyLog)) == 2


# ---------- 数据库升级 ----------


def test_migrate_v1_database(tmp_path):
    """模拟第一版的库：先按最新结构建好，再删掉第二、三版加的列、退回版本 1。升级后不丢数据。"""
    db = tmp_path / "old.db"
    engine = make_engine(db)
    migrate(engine)
    with make_sessionmaker(engine)() as s:
        services.seed(s)
        u = services.create_user(s, "li", "李会计", "pass1234")
        services.create_client(s, name="老客户（示例）", template_code="small_q", owner_user_id=u.id)
        s.commit()
    engine.dispose()
    con = sqlite3.connect(db)
    for table, col in [("users", "wecom_id"), ("users", "feishu_id"), ("users", "upload_notify"),
                       ("clients", "remind_enabled"), ("upload_links", "nonce")]:
        con.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    # 带外键的列 SQLite 删不掉：这两张表按第一版的结构重建（测试库里它们是空的）
    con.executescript("""
        DROP TABLE documents;
        CREATE TABLE documents (id INTEGER PRIMARY KEY, client_id INTEGER NOT NULL REFERENCES clients(id),
            work_month VARCHAR(7) NOT NULL, belong_period VARCHAR(8) NOT NULL, doc_kind VARCHAR(32) NOT NULL,
            original_name VARCHAR(300) NOT NULL, stored_path VARCHAR(600) NOT NULL, size INTEGER NOT NULL,
            sha256 VARCHAR(64) NOT NULL, source VARCHAR(16) NOT NULL, upload_link_id INTEGER,
            uploaded_by INTEGER, note VARCHAR(300) NOT NULL, uploaded_at DATETIME NOT NULL);
        DROP TABLE notify_log;
        CREATE TABLE notify_log (id INTEGER PRIMARY KEY, user_id INTEGER, channel VARCHAR(16) NOT NULL,
            sent_at DATETIME NOT NULL, status VARCHAR(16) NOT NULL, detail TEXT NOT NULL);
    """)
    con.execute("DELETE FROM schema_version WHERE version IN (2, 3)")
    con.execute("DELETE FROM settings WHERE key = 'notify_channels'")
    con.execute("INSERT INTO settings(key, value) VALUES ('notify_channel', 'email')")
    con.commit()
    cols = {r[1] for r in con.execute("PRAGMA table_info(clients)")}
    assert "remind_enabled" not in cols
    con.close()

    engine = make_engine(db)
    assert migrate(engine) == 3
    with make_sessionmaker(engine)() as s:
        c = s.scalar(select(Client).where(Client.name == "老客户（示例）"))
        assert c is not None and c.remind_enabled is False and c.owner.wecom_id == ""
        assert c.owner.upload_notify is True  # 老账号默认开上传通知
        st = services.get_settings(s)
        assert st["notify_channels"] == "email"
        from daizhang.models import Setting
        assert s.get(Setting, "notify_channel") is None
        s.add(NotifyLog(client_id=c.id, work_month="2026-12", channel="client_email", sent_at=clock.now(),
                        status="sent", detail=""))
        s.flush()
        assert s.scalar(select(func.count()).select_from(Document)) == 0
    assert migrate(engine) == 3  # 再跑一次不出错
    engine.dispose()


# ---------- 批量改状态、团队统计、删资料 ----------


def test_bulk_status(session):
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    na = session.scalar(select(Task).where(Task.client_id == c.id, Task.item_key == "collect:payroll"))
    services.set_task_status(session, na, NA, li)
    n = services.bulk_set_status(session, c, WM, DONE, li, "collect")
    assert n == 3 and na.status == NA
    total = session.scalar(select(func.count()).select_from(Task).where(Task.client_id == c.id))
    n2 = services.bulk_set_status(session, c, WM, DONE, li)
    assert n2 == total - 4
    assert all(t.status in (DONE, NA) for t in session.scalars(select(Task).where(Task.client_id == c.id)))
    with pytest.raises(ValueError):
        services.bulk_set_status(session, c, WM, DONE, li, "nope")


def test_team_stats(session):
    admin, li = _users(session)
    c1 = _client(session, li)
    _client(session, li, name="乙公司（示例）")
    services.create_client(session, name="无主（示例）", template_code="general")
    services.generate_month(session, WM)
    services.bulk_set_status(session, c1, WM, DONE, li)
    rows = {r.name: r for r in services.team_stats(session, WM, TODAY)}
    assert rows["李会计"].clients == 2 and rows["李会计"].done > 0
    assert 0 < rows["李会计"].rate < 100
    assert rows["李会计"].overdue > 0  # 乙公司 12/4 的催资料已过期
    assert "未分配" in rows


def test_delete_document_reverts_received(session, tmp_path):
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    d1 = services.save_document(session, tmp_path, c, WM, "bank", "a.pdf", b"1", source="staff", max_bytes=10)
    d2 = services.save_document(session, tmp_path, c, WM, "bank", "b.pdf", b"2", source="staff", max_bytes=10)
    t = session.scalar(select(Task).where(Task.item_key == "collect:bank"))
    assert t.status == RECEIVED
    services.delete_document(session, tmp_path, d1, li)
    assert t.status == RECEIVED  # 还有 b.pdf
    assert not (tmp_path / d1.stored_path).exists()
    assert list((tmp_path / ".回收站").rglob("*a.pdf"))
    services.delete_document(session, tmp_path, d2, li)
    assert t.status == TODO
    assert session.get(Document, d1.id).deleted_at is not None


# ---------- 导入导出 ----------


def _xlsx(rows, header=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "客户"
    ws.append(header or client_io.COLUMNS)
    for r in rows:
        ws.append(r)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _row(name, tpl="一般纳税人", owner="", code="", email="", start="2027-01", remind_flag="否"):
    return [name, "", code, "", tpl, owner, "", "", email, start, remind_flag, ""]


def test_import_parse_and_create(session):
    admin, li = _users(session)
    _client(session, li, name="已有公司（示例）")
    data = _xlsx([
        _row("新甲（示例）", owner="li", email="x@example.com", remind_flag="是"),
        _row("新乙（示例）", tpl="small_q", start="2027年2月"),
        _row("已有公司（示例）"),
        _row("新丙（示例）", tpl="不存在的模板"),
        _row("新丁（示例）", owner="nobody", email="bad-email"),
        _row("新甲（示例）"),
        _row("新戊（示例）", start="明年", remind_flag="也许"),
        [None] * 12,
    ])
    rows = client_io.parse(session, data, admin)
    errs = {r.values["name"] + str(r.line): r.errors for r in rows}
    assert len(rows) == 7
    assert errs["新甲（示例）2"] == []
    assert errs["新乙（示例）3"] == []
    assert rows[1].values["service_start"] == "2027-02"
    assert "已有同名客户" in errs["已有公司（示例）4"]
    assert any("模板" in e for e in errs["新丙（示例）5"])
    assert len(errs["新丁（示例）6"]) == 2
    assert "表里重复" in errs["新甲（示例）7"]
    assert len(errs["新戊（示例）8"]) == 2
    good = [r.to_json() for r in rows[:2]]
    created = client_io.import_rows(session, good, admin)
    assert created[0].owner_user_id == li.id and created[0].remind_enabled
    assert created[1].template_code == "small_q" and created[1].service_start == "2027-02"


def test_import_by_accountant_forces_owner(session):
    admin, li = _users(session)
    rows = client_io.parse(session, _xlsx([_row("会计导入（示例）", owner="admin")]), li)
    assert rows[0].ok and rows[0].owner_id == li.id


def test_import_bad_files(session):
    admin, _ = _users(session)
    with pytest.raises(ValueError, match="读不了"):
        client_io.parse(session, b"not excel", admin)
    with pytest.raises(ValueError, match="表头"):
        client_io.parse(session, _xlsx([], header=["名字"]), admin)


def test_export_roundtrip(session):
    admin, li = _users(session)
    _client(session, li, contact_email="c@example.com", remind_enabled=True)
    data = client_io.export_bytes(session, admin)
    ws = load_workbook(BytesIO(data))["客户"]
    row = [c.value for c in ws[2]]
    assert row[0] == "甲公司（示例）" and row[4] == "小规模纳税人（按季）" and row[5] == "li" and row[10] == "是"
    tpl = load_workbook(BytesIO(client_io.template_bytes(session)))
    assert tpl.sheetnames == ["客户", "填写说明"]


# ---------- 备份 ----------


def test_backup_and_prune(tmp_path):
    cfg = config.load(tmp_path / "data")
    engine = make_engine(cfg.db_path)
    migrate(engine)
    with make_sessionmaker(engine)() as s:
        services.seed(s)
        s.commit()
    (cfg.files_dir / "C001_甲" / "2026-11").mkdir(parents=True)
    (cfg.files_dir / "C001_甲" / "2026-11" / "流水.pdf").write_bytes(b"%PDF")
    b = backup.make_backup(cfg, keep=2)
    with zipfile.ZipFile(b.path) as z:
        names = set(z.namelist())
        assert {"daizhang.db", "secret.key", "说明.txt", "files/C001_甲/2026-11/流水.pdf"} <= names
        dbcopy = tmp_path / "copy.db"
        dbcopy.write_bytes(z.read("daizhang.db"))
    con = sqlite3.connect(dbcopy)
    assert con.execute("select count(*) from tax_deadlines").fetchone()[0] == 12
    con.close()
    clock.freeze(datetime(2026, 12, 10, 9, 0, 1))
    backup.make_backup(cfg, keep=2)
    clock.freeze(datetime(2026, 12, 10, 9, 0, 2))
    backup.make_backup(cfg, keep=2)
    assert len(backup.list_backups(cfg)) == 2
    assert backup.find_backup(cfg, "../secret.key") is None
    assert backup.find_backup(cfg, backup.list_backups(cfg)[0].name) is not None
    engine.dispose()


# ---------- 网页 ----------


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k in ("DAIZHANG_CONFIG", "DAIZHANG_BASE_URL", "DAIZHANG_SECRET_KEY", "DAIZHANG_SCHEDULER"):
        monkeypatch.delenv(k, raising=False)
    cfg = config.load(tmp_path / "data")
    cfg.scheduler = False
    app = create_app(cfg)
    with app.state.Session() as s:
        admin, li = _users(s)
        _client(s, li, short_name="甲公司", contact_email="c@example.com")
        services.generate_month(s, WM)
        s.commit()
    return app


def _login(c, u="admin", p="pass1234"):
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
    c.post("/login", data={"csrf": tok, "username": u, "password": p, "next": ""})
    return tok


def _csrf(html):
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def test_web_new_pages(app):
    with TestClient(app) as c:
        _login(c)
        for p in ["/remind", "/remind?month=2027-01", "/clients/import", "/settings/audit", "/settings",
                  "/clients/export.xlsx", "/clients/import/template.xlsx", "/board", "/clients/1"]:
            r = c.get(p)
            assert r.status_code == 200, p
        assert "李会计" in c.get("/board").text  # 团队统计


def test_web_remind_text_flow(app):
    with TestClient(app) as c:
        _login(c, "li")
        tok = _csrf(c.get("/remind").text)
        r = c.post("/remind/texts", data={"csrf": tok, "month": "2026-12"})
        assert "甲公司（示例）您好" in r.text and "/u/" in r.text
        r = c.post("/remind/texts", data={"csrf": tok, "month": "2026-12", "client_id": 1})
        assert 'id="remindtext"' in r.text and "还缺" in r.text
        # 没配 SMTP：报错、记日志
        r = c.post("/remind/email", data={"csrf": tok, "month": "2026-12", "client_id": 1})
        assert "SMTP" in r.text
    with app.state.Session() as s:
        assert s.scalar(select(func.count()).select_from(UploadLink)) == 1  # 文案几次都沿用同一条链接


def test_web_bulk_and_delete(app):
    with TestClient(app) as c:
        tok = _login(c, "li")
        tok = _csrf(c.get("/board").text)
        r = c.post("/clients/1/bulk", data={"csrf": tok, "month": "2026-12", "category": "file", "status": "done",
                                            "next": "/board"}, follow_redirects=False)
        assert r.headers["location"] == "/board#c1"
        r = c.post("/clients/1/upload", data={"csrf": tok, "month": "2026-12", "doc_kind": "bank"},
                   files=[("files", ("a.pdf", b"%PDF", "application/pdf"))])
        with app.state.Session() as s:
            doc_id = s.scalar(select(Document.id))
            assert s.scalar(select(func.count()).select_from(Task).where(
                Task.category == "file", Task.status != "done")) == 0
        r = c.post(f"/documents/{doc_id}/delete", data={"csrf": tok})
        assert "已删除" in r.text
        assert c.get(f"/documents/{doc_id}").status_code == 404
        r = c.post(f"/documents/{doc_id}/delete", data={"csrf": tok})
        assert r.status_code == 404


def test_web_import_flow(app):
    with TestClient(app) as c:
        tok = _login(c)
        tok = _csrf(c.get("/clients/import").text)
        bad = _xlsx([_row("甲公司（示例）")])
        r = c.post("/clients/import", data={"csrf": tok}, files={"file": ("a.xlsx", bad, client_io_mime())})
        assert "已有同名客户" in r.text and "确认导入" not in r.text
        good = _xlsx([_row("导入一（示例）", owner="li"), _row("导入二（示例）", tpl="个体工商户")])
        r = c.post("/clients/import", data={"csrf": tok}, files={"file": ("a.xlsx", good, client_io_mime())})
        token = re.search(r'name="token" value="([0-9a-f]{32})"', r.text).group(1)
        r = c.post("/clients/import/confirm", data={"csrf": tok, "token": token})
        assert "已导入 2 户" in r.text
        r = c.post("/clients/import/confirm", data={"csrf": tok, "token": token})
        assert "已过期或已完成" in r.text
    with app.state.Session() as s:
        cid = s.scalar(select(Client.id).where(Client.name == "导入一（示例）"))
        assert s.scalar(select(func.count()).select_from(Task).where(Task.client_id == cid)) > 0


def client_io_mime():
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_web_settings_v2(app):
    with TestClient(app) as c:
        tok = _login(c)
        tok = _csrf(c.get("/settings").text)
        r = c.post("/settings", data={"csrf": tok, "section": "notify", "notify_channels": ["email", "feishu"],
                                      "notify_time": "09:00"})
        assert "设置已保存" in r.text
        r = c.post("/settings", data={"csrf": tok, "section": "remind", "client_remind_enabled": "1",
                                      "client_remind_days": "2，6", "remind_template": "没有占位"})
        assert "要有 {链接}" in r.text
        r = c.post("/settings", data={"csrf": tok, "section": "remind", "client_remind_enabled": "1",
                                      "client_remind_days": "2，6", "remind_template": "{客户} {链接}"})
        assert "设置已保存" in r.text
        r = c.post("/settings/test", data={"csrf": tok, "channel": "feishu"})
        assert "飞书" in r.text and "Webhook" in r.text
        r = c.post("/settings/backup", data={"csrf": tok})
        assert "已备份" in r.text
        name = re.search(r'/settings/backups/([^"]+)"', r.text).group(1)
        assert c.get(f"/settings/backups/{name}").content[:2] == b"PK"
        assert c.get("/settings/backups/..%2Fsecret.key").status_code == 404
        assert "手动备份" in c.get("/settings/audit").text
    with app.state.Session() as s:
        st = services.get_settings(s)
        assert st["notify_channels"] == "email,feishu" and st["client_remind_days"] == "2,6"
        assert st["client_remind_enabled"] == "1"


def test_web_accountant_cannot_touch_others(app):
    with app.state.Session() as s:
        admin = s.scalar(select(services.User).where(services.User.username == "admin"))
        _client(s, admin, name="管理员的（示例）")
        s.commit()
        other = s.scalar(select(Client.id).where(Client.name == "管理员的（示例）"))
    with TestClient(app) as c:
        tok = _login(c, "li")
        tok = _csrf(c.get("/board").text)
        assert c.post(f"/clients/{other}/bulk", data={"csrf": tok, "status": "done"}).status_code == 404
        assert "管理员的" not in c.get("/remind").text
        assert c.get("/settings/audit").status_code == 403
        assert c.post("/settings/backup", data={"csrf": tok}).status_code == 403
