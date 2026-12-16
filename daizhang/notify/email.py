"""邮件推送（SMTP）。"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from ..core.digest import Digest
from .base import Notifier, NotifyError, Recipient


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int = 465
    security: str = "ssl"  # ssl / starttls / none
    user: str = ""
    password: str = ""
    sender: str = ""
    timeout: float = 20

    @classmethod
    def from_settings(cls, st: dict[str, str]) -> SmtpConfig:
        return cls(host=st.get("smtp_host", "").strip(), port=int(st.get("smtp_port") or 465),
                   security=st.get("smtp_security", "ssl"), user=st.get("smtp_user", "").strip(),
                   password=st.get("smtp_password", ""), sender=st.get("smtp_from", "").strip())

    def problem(self) -> str | None:
        if not self.host:
            return "没有填写 SMTP 服务器"
        if not (self.sender or self.user):
            return "没有填写发件人"
        if self.security not in ("ssl", "starttls", "none"):
            return "加密方式只能是 ssl、starttls 或 none"
        return None


class EmailNotifier(Notifier):
    channel = "email"

    def __init__(self, cfg: SmtpConfig):
        self.cfg = cfg

    def can_send_to(self, recipient: Recipient) -> str | None:
        return None if recipient.email else "没有填写邮箱"

    def compose(self, to_name: str, to_addr: str, subject: str, text: str, html: str | None = None,
                from_name: str = "代账月结工作台") -> EmailMessage:
        msg = EmailMessage()
        sender = self.cfg.sender or self.cfg.user
        msg["From"] = formataddr((from_name, sender))
        msg["To"] = formataddr((to_name, to_addr))
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1] if "@" in sender else None)
        msg.set_content(text)
        if html:
            msg.add_alternative(html, subtype="html")
        return msg

    def config_problem(self) -> str | None:
        return self.cfg.problem()

    def send_text(self, recipient: Recipient, title: str, lines: list[str]) -> None:
        self.send_mail(recipient.name, recipient.email, title, "\n".join(lines))

    def build_message(self, recipient: Recipient, digest: Digest) -> EmailMessage:
        return self.compose(recipient.name, recipient.email, digest.subject, digest.to_text(), digest.to_html())

    def send(self, recipient: Recipient, digest: Digest) -> None:
        problem = self.cfg.problem() or self.can_send_to(recipient)
        if problem:
            raise NotifyError(problem)
        self.send_message(self.build_message(recipient, digest))

    def send_mail(self, to_name: str, to_addr: str, subject: str, text: str, from_name: str = "代账月结工作台") -> None:
        """发一封普通邮件（例如给客户的催资料邮件）。"""
        problem = self.cfg.problem() or (None if to_addr else "没有填写邮箱")
        if problem:
            raise NotifyError(problem)
        self.send_message(self.compose(to_name, to_addr, subject, text, from_name=from_name))

    def send_message(self, msg: EmailMessage) -> None:
        c = self.cfg
        try:
            if c.security == "ssl":
                server = smtplib.SMTP_SSL(c.host, c.port, timeout=c.timeout,
                                          context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(c.host, c.port, timeout=c.timeout)
            with server:
                if c.security == "starttls":
                    server.starttls(context=ssl.create_default_context())
                if c.user:
                    server.login(c.user, c.password)
                server.send_message(msg)
        except (smtplib.SMTPException, OSError) as e:
            raise NotifyError(f"邮件发送失败：{e}") from e
