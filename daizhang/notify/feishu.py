"""飞书群自定义机器人推送。

在飞书群设置里添加"自定义机器人"，复制 Webhook 地址填到设置里；
如果开了"签名校验"，把密钥也填上。会计在"我的账号"里填飞书 open_id，消息里会 @ 他。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from ..core.digest import Digest
from .base import Notifier, NotifyError, Recipient
from .webhook import check_url, digest_lines, fit_bytes, post_json

MAX_BYTES = 18000  # 飞书单条消息约 20KB，留余量


def sign(timestamp: str, secret: str) -> str:
    """飞书签名：以 "timestamp\\nsecret" 为密钥，对空消息做 HMAC-SHA256，再 Base64。"""
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode("ascii")


def build_post(recipient: Recipient, d: Digest) -> dict:
    content: list[list[dict]] = []
    head: list[dict] = []
    if recipient.feishu_id:
        head.append({"tag": "at", "user_id": recipient.feishu_id})
    head.append({"tag": "text", "text": f" {recipient.name}，今天的待办如下"})
    content.append(head)
    lines: list[str] = []
    for title, rows in digest_lines(d):
        lines.append(f"【{title}】")
        lines.extend(rows)
    for line in fit_bytes(lines, MAX_BYTES):
        content.append([{"tag": "text", "text": line}])
    if d.firm_name:
        content.append([{"tag": "text", "text": d.firm_name}])
    return {"zh_cn": {"title": d.subject, "content": content}}


def build_text_post(recipient: Recipient, title: str, lines: list[str]) -> dict:
    content: list[list[dict]] = []
    if recipient.feishu_id:
        content.append([{"tag": "at", "user_id": recipient.feishu_id}, {"tag": "text", "text": f" {recipient.name}"}])
    for line in fit_bytes(lines, MAX_BYTES):
        content.append([{"tag": "text", "text": line}])
    return {"zh_cn": {"title": title, "content": content}}


class FeishuNotifier(Notifier):
    channel = "feishu"

    def __init__(self, webhook: str = "", secret: str = "", clock=time.time):
        self.webhook = webhook.strip()
        self.secret = secret.strip()
        self.clock = clock

    def config_problem(self) -> str | None:
        return check_url(self.webhook)

    def send(self, recipient: Recipient, digest: Digest) -> None:
        self._post(build_post(recipient, digest))

    def send_text(self, recipient: Recipient, title: str, lines: list[str]) -> None:
        self._post(build_text_post(recipient, title, lines))

    def _post(self, post: dict) -> None:
        problem = check_url(self.webhook)
        if problem:
            raise NotifyError(f"飞书：{problem}")
        payload: dict = {"msg_type": "post", "content": {"post": post}}
        if self.secret:
            ts = str(int(self.clock()))
            payload["timestamp"] = ts
            payload["sign"] = sign(ts, self.secret)
        resp = post_json(self.webhook, payload)
        code = resp.get("code", resp.get("StatusCode", 0))
        if code != 0:
            raise NotifyError(f"飞书返回错误 {code}：{resp.get('msg') or resp.get('StatusMessage', '')}")
