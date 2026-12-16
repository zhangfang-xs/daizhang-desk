"""推送渠道。"""

from __future__ import annotations

from .base import Notifier, NotifyError, Recipient
from .email import EmailNotifier, SmtpConfig
from .feishu import FeishuNotifier
from .wecom import WeComNotifier

CHANNELS = {
    "email": "邮件",
    "wecom": "企业微信群机器人",
    "feishu": "飞书群机器人",
}


def channel_list(settings: dict[str, str]) -> list[str]:
    raw = settings.get("notify_channels") or settings.get("notify_channel") or "email"
    out = []
    for c in raw.split(","):
        c = c.strip()
        if c and c not in out:
            out.append(c)
    return out


def make_notifier(settings: dict[str, str], channel: str | None = None) -> Notifier:
    channel = channel or channel_list(settings)[0]
    if channel == "email":
        return EmailNotifier(SmtpConfig.from_settings(settings))
    if channel == "wecom":
        return WeComNotifier(settings.get("wecom_webhook", ""))
    if channel == "feishu":
        return FeishuNotifier(settings.get("feishu_webhook", ""), settings.get("feishu_secret", ""))
    raise NotifyError(f"未知推送渠道：{channel}")


def make_notifiers(settings: dict[str, str]) -> list[Notifier]:
    return [make_notifier(settings, c) for c in channel_list(settings)]


__all__ = [
    "CHANNELS", "EmailNotifier", "FeishuNotifier", "Notifier", "NotifyError", "Recipient", "SmtpConfig",
    "WeComNotifier", "channel_list", "make_notifier", "make_notifiers",
]
