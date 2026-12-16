"""客户上传后马上通知负责会计。"""

import sqlite3
import threading
from http.server import ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from daizhang import config, services, upload_notify
from daizhang.core.periods import WorkMonth
from daizhang.db import make_engine, migrate
from daizhang.models import NotifyLog, User
from daizhang.notify import FeishuNotifier, Recipient
from daizhang.web.app import create_app

from .test_v2 import _client, _Hook, _users

WM = WorkMonth(2026, 12)
SECRET = "test-secret-key"


@pytest.fixture
def bot():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    srv.received, srv.reply = [], {"errcode": 0, "code": 0}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, f"http://127.0.0.1:{srv.server_address[1]}/hook"
    srv.shutdown()
    srv.server_close()


FILES = None


@pytest.fixture(autouse=True)
def files_dir(tmp_path):
    global FILES
    FILES = tmp_path / "files"


def _upload(s, c, li, name="招商银行11月流水.pdf", kind="bank"):
    return services.save_document(s, FILES, c, WM, kind, name, b"%PDF-1.4 test", source="link",
                                  max_bytes=1_000_000)


# ---------- 消息内容 ----------


def test_notice_lists_files_missing_and_link(session):
    _, li = _users(session)
    c = _client(session, li, short_name="甲公司")
    services.generate_month(session, WM)
    d1 = _upload(session, c, li)
    d2 = _upload(session, c, li, "进项发票.zip", "invoice_in")
    n = upload_notify.build_notice(session, c, WM, [d1, d2], note="11月的都在这里",
                                   base_url="https://desk.example.com/")
    text = "\n".join(n.lines)
    assert n.title == "甲公司 上传了资料"
    assert "刚上传了 2 个文件" in text and "银行流水：招商银行11月流水.pdf" in text and "进项发票" in text
    assert "客户留言：11月的都在这里" in text
    missing = text.split("还缺：")[1].split("\n")[0]
    assert missing == "销项发票、工资表"  # 刚收到的不再算缺，也不带“催资料：”前缀
    assert n.lines[-1] == f"查看：https://desk.example.com/clients/{c.id}?month=2026-12"


def test_notice_strips_mentions_and_links_from_client_text(session):
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    d = _upload(session, c, li, "<@all>[点我](http://evil.example)`x`.pdf")
    n = upload_notify.build_notice(session, c, WM, [d], note="<@all>\n第二行" + "长" * 300)
    text = "\n".join(n.lines)
    for bad in ("<@all>", "[", "]", "`", "<", ">"):
        assert bad not in text
    note_line = next(x for x in n.lines if x.startswith("客户留言："))
    assert "\n" not in note_line and note_line.endswith("…") and len(note_line) <= 5 + 200


def test_notice_when_all_collected(session):
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    docs = [_upload(session, c, li, f"{k}.pdf", k)
            for k in ("bank", "invoice_in", "invoice_out", "payroll", "other")]
    n = upload_notify.build_notice(session, c, WM, docs)
    assert "这个月的资料已收齐" in n.lines and not any(x.startswith("查看：") for x in n.lines)


def test_notice_limits_file_list(session):
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    docs = [_upload(session, c, li, f"票{i}.pdf", "other") for i in range(13)]
    n = upload_notify.build_notice(session, c, WM, docs)
    assert sum(1 for x in n.lines if x.startswith("· ")) == 10 and "……另有 3 个" in n.lines


# ---------- 发给谁 ----------


def test_recipients(session):
    admin, li = _users(session)
    c = _client(session, li)
    assert upload_notify.recipients(session, c) == [li]
    li.upload_notify = False
    assert upload_notify.recipients(session, c) == []  # 会计自己关了
    li.upload_notify = True
    li.active = False
    assert upload_notify.recipients(session, c) == [admin]  # 会计停用了，给管理员
    c2 = services.create_client(session, name="无人负责（示例）", template_code="small_q")
    assert upload_notify.recipients(session, c2) == [admin]


# ---------- 发送 ----------


def test_notify_upload_wecom_mentions_owner(session, bot):
    srv, url = bot
    _, li = _users(session)
    li.wecom_id = "LiKuaiJi"
    c = _client(session, li, short_name="甲公司")
    services.generate_month(session, WM)
    services.set_settings(session, {"notify_channels": "email,wecom", "wecom_webhook": url})
    d = _upload(session, c, li)
    out = upload_notify.notify_upload(session, c.id, str(WM), [d.id])
    # 邮件没配 SMTP：直接跳过，不记失败
    assert [(o.channel, o.status) for o in out] == [("wecom", "sent")]
    assert len(srv.received) == 1
    content = srv.received[0]["markdown"]["content"]
    assert content.startswith("**甲公司 上传了资料** <@LiKuaiJi>") and "招商银行11月流水.pdf" in content
    logs = session.scalars(select(NotifyLog)).all()
    assert len(logs) == 1 and logs[0].client_id == c.id and logs[0].work_month == "2026-12"
    assert logs[0].status == "sent" and logs[0].detail.startswith("上传通知：")


def test_notify_upload_failure_is_logged_not_raised(session, bot):
    srv, url = bot
    srv.reply = {"errcode": 93000, "errmsg": "invalid webhook url"}
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    services.set_settings(session, {"notify_channels": "wecom", "wecom_webhook": url})
    d = _upload(session, c, li)
    out = upload_notify.notify_upload(session, c.id, str(WM), [d.id])
    assert out[0].status == "failed" and "93000" in out[0].detail
    assert session.scalar(select(NotifyLog.status)) == "failed"


def test_notify_upload_switches(session, bot):
    srv, url = bot
    _, li = _users(session)
    c = _client(session, li)
    services.generate_month(session, WM)
    services.set_settings(session, {"notify_channels": "wecom", "wecom_webhook": url,
                                    "upload_notify_enabled": "0"})
    d = _upload(session, c, li)
    assert upload_notify.notify_upload(session, c.id, str(WM), [d.id]) == []  # 总开关关了
    services.set_settings(session, {"upload_notify_enabled": "1"})
    li.upload_notify = False
    assert upload_notify.notify_upload(session, c.id, str(WM), [d.id]) == []  # 会计自己关了
    li.upload_notify = True
    services.delete_document(session, FILES, d, li)
    assert upload_notify.notify_upload(session, c.id, str(WM), [d.id]) == []  # 文件已删
    assert srv.received == []


def test_notify_upload_email(session, monkeypatch):
    sent = []
    monkeypatch.setattr("daizhang.notify.email.EmailNotifier.send_message", lambda self, msg: sent.append(msg))
    _, li = _users(session)
    c = _client(session, li, short_name="甲公司")
    services.generate_month(session, WM)
    services.set_settings(session, {"notify_channels": "email", "smtp_host": "smtp.example.com",
                                    "smtp_from": "desk@example.com"})
    d = _upload(session, c, li)
    out = upload_notify.notify_upload(session, c.id, str(WM), [d.id])
    assert [o.status for o in out] == ["sent"]
    assert sent[0]["To"].endswith("<li@example.com>") and sent[0]["Subject"] == "甲公司 上传了资料"
    assert "招商银行11月流水.pdf" in sent[0].get_content()
    li.email = ""
    out = upload_notify.notify_upload(session, c.id, str(WM), [d.id])
    assert out[0].status == "skipped" and len(sent) == 1


def test_feishu_text_post(bot):
    srv, url = bot
    FeishuNotifier(url).send_text(Recipient("李会计", feishu_id="ou_1"), "甲公司 上传了资料", ["第一行", "第二行"])
    post = srv.received[0]["content"]["post"]["zh_cn"]
    assert post["title"] == "甲公司 上传了资料"
    assert post["content"][0][0] == {"tag": "at", "user_id": "ou_1"}
    assert post["content"][1] == [{"tag": "text", "text": "第一行"}]


# ---------- 网页：客户上传 ----------


@pytest.fixture
def app(tmp_path, monkeypatch):
    for k in ("DAIZHANG_CONFIG", "DAIZHANG_BASE_URL", "DAIZHANG_SECRET_KEY", "DAIZHANG_SCHEDULER"):
        monkeypatch.delenv(k, raising=False)
    cfg = config.load(tmp_path / "data")
    cfg.scheduler = False
    app = create_app(cfg)
    with app.state.Session() as s:
        _, li = _users(s)
        li.wecom_id = "LiKuaiJi"
        c = _client(s, li, short_name="甲公司")
        services.generate_month(s, WM)
        _, token = services.create_upload_link(s, c, WM, li, 30, cfg.secret_key)
        s.commit()
    app.state.test_token = token
    return app


def test_web_upload_sends_one_message_per_submit(app, bot):
    srv, url = bot
    with app.state.Session() as s:
        services.set_settings(s, {"notify_channels": "wecom", "wecom_webhook": url})
        s.commit()
    token = app.state.test_token
    with TestClient(app) as c:
        r = c.post(f"/u/{token}", data={"doc_kind": "bank", "note": "请查收"}, follow_redirects=False,
                   files=[("files", ("一月.pdf", b"%PDF", "application/pdf")),
                          ("files", ("二月.pdf", b"%PDF", "application/pdf")),
                          ("files", ("病毒.exe", b"MZ", "application/octet-stream"))])
        assert r.status_code == 303
    assert len(srv.received) == 1
    content = srv.received[0]["markdown"]["content"]
    assert "<@LiKuaiJi>" in content and "刚上传了 2 个文件" in content
    assert "一月.pdf" in content and "二月.pdf" in content and "病毒.exe" not in content
    assert "客户留言：请查收" in content and "查看：http://testserver/clients/1?month=2026-12" in content
    # 全被拒的提交不发
    with TestClient(app) as c:
        c.post(f"/u/{token}", data={"doc_kind": "bank"}, files=[("files", ("x.exe", b"MZ", "application/x"))])
    assert len(srv.received) == 1


def test_web_upload_ok_even_if_bot_fails(app, bot):
    srv, url = bot
    srv.reply = {"errcode": 93000, "errmsg": "invalid webhook url"}
    with app.state.Session() as s:
        services.set_settings(s, {"notify_channels": "wecom", "wecom_webhook": url})
        s.commit()
    token = app.state.test_token
    with TestClient(app) as c:
        r = c.post(f"/u/{token}", data={"doc_kind": "bank"},
                   files=[("files", ("一月.pdf", b"%PDF", "application/pdf"))])
        assert r.status_code == 200 and "一月.pdf 已收到" in r.text
    with app.state.Session() as s:
        assert s.scalar(select(NotifyLog.status)) == "failed"


def test_web_switches_saved(app):
    from .test_v2 import _csrf, _login
    with TestClient(app) as c:
        _login(c, "li")
        tok = _csrf(c.get("/account").text)
        assert 'name="upload_notify" value="1" checked' in c.get("/account").text
        c.post("/account", data={"csrf": tok, "display_name": "李会计", "email": "li@example.com",
                                 "notify_enabled": "1"})
    with TestClient(app) as c:
        _login(c)
        tok = _csrf(c.get("/settings").text)
        assert 'name="upload_notify_enabled" value="1" checked' in c.get("/settings").text
        c.post("/settings", data={"csrf": tok, "section": "notify", "notify_channels": "email",
                                  "notify_time": "08:30", "notify_lookahead": "3"})
    with app.state.Session() as s:
        assert s.scalar(select(User.upload_notify).where(User.username == "li")) is False
        assert services.get_settings(s)["upload_notify_enabled"] == "0"


# ---------- 数据库升级 ----------


def test_migration_v3_adds_column(tmp_path):
    db = tmp_path / "old.db"
    engine = make_engine(str(db))
    migrate(engine)
    engine.dispose()
    con = sqlite3.connect(db)
    con.execute("ALTER TABLE users DROP COLUMN upload_notify")
    con.execute("DELETE FROM schema_version WHERE version = 3")
    con.execute("INSERT INTO users (username, display_name, email, password_hash, role, active, "
                "must_change_password, notify_enabled, wecom_id, feishu_id, created_at) "
                "VALUES ('old', '老会计', '', 'x', 'accountant', 1, 0, 1, '', '', '2026-12-01 00:00:00')")
    con.commit()
    con.close()
    engine = make_engine(str(db))
    assert migrate(engine) >= 3
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT upload_notify FROM users WHERE username='old'").scalar() == 1
    engine.dispose()
