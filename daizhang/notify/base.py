"""推送接口。新增渠道时实现 Notifier，并在 registry 里登记。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..core.digest import Digest


@dataclass(frozen=True)
class Recipient:
    name: str
    email: str = ""
    # 企业微信 userid、飞书 open_id：群消息里 @ 这个人
    wecom_id: str = ""
    feishu_id: str = ""


class NotifyError(RuntimeError):
    pass


class Notifier(ABC):
    channel: str = ""

    @abstractmethod
    def send(self, recipient: Recipient, digest: Digest) -> None:
        """发送一份摘要。失败时抛 NotifyError。"""

    def can_send_to(self, recipient: Recipient) -> str | None:
        """不能发给这个人时返回原因。"""
        return None

    def config_problem(self) -> str | None:
        """渠道本身没配好（没填服务器或 Webhook）时返回原因。"""
        return None

    def send_text(self, recipient: Recipient, title: str, lines: list[str]) -> None:
        """发一条短消息（例如客户上传通知）。失败时抛 NotifyError。"""
        raise NotifyError(f"{self.channel} 不支持短消息")
