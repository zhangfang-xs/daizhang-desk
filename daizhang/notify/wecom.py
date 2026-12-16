"""企业微信群机器人推送。

在企业微信群里添加"群机器人"，复制 Webhook 地址填到设置里即可。
会计在"我的账号"里填企业微信 userid，消息里会 @ 他。
"""

from __future__ import annotations

from ..core.digest import Digest
from .base import Notifier, NotifyError, Recipient
from .webhook import check_url, digest_lines, fit_bytes, post_json

MAX_BYTES = 4096  # 企业微信 markdown 内容上限


def build_markdown(recipient: Recipient, d: Digest) -> str:
    lines = [f"**{d.today:%m}月{d.today:%d}日待办 · {recipient.name}**"]
    if recipient.wecom_id:
        lines[0] += f" <@{recipient.wecom_id}>"
    colors = {"已过期": "warning", "今天到期": "warning", "近期到期": "comment"}
    for title, rows in digest_lines(d):
        key = title.split(" ")[0]
        lines.append(f'> <font color="{colors.get(key, "comment")}">{title}</font>')
        lines.extend(rows)
    if d.firm_name:
        lines.append(f'<font color="comment">{d.firm_name}</font>')
    return "\n".join(fit_bytes(lines, MAX_BYTES))


def build_text_markdown(recipient: Recipient, title: str, lines: list[str]) -> str:
    head = f"**{title}**"
    if recipient.wecom_id:
        head += f" <@{recipient.wecom_id}>"
    return "\n".join(fit_bytes([head, *lines], MAX_BYTES))


class WeComNotifier(Notifier):
    channel = "wecom"

    def __init__(self, webhook: str = ""):
        self.webhook = webhook.strip()

    def config_problem(self) -> str | None:
        return check_url(self.webhook)

    def _post(self, content: str) -> None:
        problem = check_url(self.webhook)
        if problem:
            raise NotifyError(f"企业微信：{problem}")
        resp = post_json(self.webhook, {"msgtype": "markdown", "markdown": {"content": content}})
        if resp.get("errcode", 0) != 0:
            raise NotifyError(f"企业微信返回错误 {resp.get('errcode')}：{resp.get('errmsg', '')}")

    def send(self, recipient: Recipient, digest: Digest) -> None:
        self._post(build_markdown(recipient, digest))

    def send_text(self, recipient: Recipient, title: str, lines: list[str]) -> None:
        self._post(build_text_markdown(recipient, title, lines))
