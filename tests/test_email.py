"""邮件推送：用本机假 SMTP 服务器测，不真发。"""

import email
import socketserver
import threading
from datetime import date
from email import policy

import pytest

from daizhang.core.digest import DigestItem, build
from daizhang.notify import EmailNotifier, NotifyError, Recipient, SmtpConfig, make_notifier


class _Handler(socketserver.StreamRequestHandler):
    def _send(self, line: str):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        self._send("220 fake ESMTP")
        data_mode, buf = False, []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if data_mode:
                if text == ".":
                    self.server.messages.append("\r\n".join(buf))
                    data_mode, buf = False, []
                    self._send("250 OK")
                else:
                    buf.append(text[1:] if text.startswith("..") else text)
                continue
            cmd = text.split(" ", 1)[0].upper()
            if cmd in ("EHLO", "HELO"):
                self._send("250-fake")
                self._send("250 AUTH PLAIN LOGIN")
            elif cmd == "AUTH":
                self.server.auth.append(text)
                self._send("235 OK")
            elif cmd in ("MAIL", "RCPT", "RSET", "NOOP"):
                self._send("250 OK")
            elif cmd == "DATA":
                data_mode = True
                self._send("354 go")
            elif cmd == "QUIT":
                self._send("221 bye")
                return
            else:
                self._send("502 no")


@pytest.fixture
def smtp_server():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
    server.messages, server.auth = [], []
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield server
    server.shutdown()
    server.server_close()


def _digest():
    items = [
        DigestItem("甲公司（示例）", "增值税（月报）", "2026年11月", date(2026, 12, 15), "未开始", 3),
        DigestItem("乙公司（示例）", "催资料：银行流水", "2026年11月", date(2026, 12, 4), "未开始", -4),
        DigestItem("丙公司（示例）", "记账", "2026年11月", date(2026, 12, 10), "进行中", 0),
        DigestItem("丁公司（示例）", "结账归档", "2026年11月", date(2026, 12, 31), "未开始", 15),
    ]
    return build("李会计", date(2026, 12, 10), items, 3, "示例代账事务所")


def test_digest_grouping():
    d = _digest()
    assert [i.client for i in d.overdue] == ["乙公司（示例）"]
    assert [i.client for i in d.due_today] == ["丙公司（示例）"]
    assert [i.client for i in d.upcoming] == ["甲公司（示例）"]  # 丁超出 3 个工作日，不放
    assert d.subject == "12月10日待办：过期 1，今天到期 1，近期 1"
    html = d.to_html()
    assert "<script" not in html and "乙公司（示例）" in html


def test_digest_html_escapes():
    d = build("<b>x</b>", date(2026, 12, 10),
              [DigestItem("<script>alert(1)</script>", "t", "p", date(2026, 12, 10), "s", 0)], 3)
    assert "<script>" not in d.to_html()


def test_send_email_via_fake_smtp(smtp_server):
    host, port = smtp_server.server_address
    n = EmailNotifier(SmtpConfig(host=host, port=port, security="none", user="bot@example.com", password="pw",
                                 sender="bot@example.com"))
    n.send(Recipient("李会计", "li@example.com"), _digest())
    assert len(smtp_server.messages) == 1
    msg = email.message_from_string(smtp_server.messages[0], policy=policy.default)
    assert msg["Subject"] == "12月10日待办：过期 1，今天到期 1，近期 1"
    assert "li@example.com" in msg["To"]
    body = msg.get_body(("plain",)).get_content()
    assert "乙公司（示例）" in body and "示例代账事务所" in body
    assert msg.get_body(("html",)) is not None
    assert smtp_server.auth  # 登录过


def test_email_config_problems():
    with pytest.raises(NotifyError, match="SMTP"):
        EmailNotifier(SmtpConfig(host="")).send(Recipient("x", "x@example.com"), _digest())
    n = EmailNotifier(SmtpConfig(host="127.0.0.1", port=1, security="none", sender="a@example.com"))
    with pytest.raises(NotifyError, match="邮箱"):
        n.send(Recipient("x", ""), _digest())
    with pytest.raises(NotifyError, match="发送失败"):
        n.send(Recipient("x", "x@example.com"), _digest())


def test_webhook_channels_need_url():
    for ch, word in (("wecom", "企业微信"), ("feishu", "飞书")):
        n = make_notifier({"notify_channels": ch}, ch)
        with pytest.raises(NotifyError, match=word):
            n.send(Recipient("x", "x@example.com"), _digest())
    with pytest.raises(NotifyError):
        make_notifier({}, "pigeon")
