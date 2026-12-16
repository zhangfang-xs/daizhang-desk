"""客户通过链接上传资料后，马上通知负责这户的会计。

走设置里已开的推送渠道（邮件、企业微信群、飞书群）；群消息会 @ 这位会计。
客户一次提交几个文件只发一条。没配好的渠道直接跳过，不记失败。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, services
from .core.periods import WorkMonth
from .models import Client, DocKind, Document, NotifyLog, User
from .notify import NotifyError, Recipient, channel_list, make_notifier

MAX_FILES_LISTED = 10

# 文件名、留言是客户填的：去掉能在群消息里变成 @所有人、链接或格式的字符
_UNSAFE = re.compile(r"[<>\[\]`\x00-\x1f\x7f]")


def clean(text: str, limit: int = 80) -> str:
    t = re.sub(r"\s+", " ", _UNSAFE.sub(" ", text or "")).strip()
    return t if len(t) <= limit else t[: limit - 1] + "…"


@dataclass
class Notice:
    title: str
    lines: list[str]


@dataclass
class Outcome:
    user: str
    channel: str
    status: str  # sent / failed / skipped
    detail: str


def recipients(s: Session, client: Client) -> list[User]:
    """负责会计；客户没分配会计或会计已停用时，发给管理员。只发给开了上传通知的人。"""
    owner = client.owner
    if owner is not None and owner.active:
        users = [owner]
    else:
        users = list(s.scalars(select(User).where(User.role == "admin", User.active.is_(True)).order_by(User.id)))
    return [u for u in users if u.upload_notify]


def build_notice(s: Session, client: Client, wm: WorkMonth, docs: list[Document], note: str = "",
                 base_url: str = "") -> Notice:
    kinds = {d.code: d.name for d in s.scalars(select(DocKind))}
    lines = [f"{client.display_name}（{wm.label}申报月）刚上传了 {len(docs)} 个文件："]
    for d in docs[:MAX_FILES_LISTED]:
        lines.append(f"· {kinds.get(d.doc_kind, '其他')}：{clean(d.original_name)}")
    if len(docs) > MAX_FILES_LISTED:
        lines.append(f"……另有 {len(docs) - MAX_FILES_LISTED} 个")
    if note.strip():
        lines.append(f"客户留言：{clean(note, 200)}")
    missing = services.missing_docs(s, client, wm)
    names = [t.title.replace("催资料：", "") for t in missing]
    lines.append("还缺：" + "、".join(names) if names else "这个月的资料已收齐")
    if base_url:
        lines.append(f"查看：{base_url.rstrip('/')}/clients/{client.id}?month={wm}")
    return Notice(f"{client.display_name} 上传了资料", lines)


def notify_upload(s: Session, client_id: int, work_month: str, doc_ids: list[int], note: str = "",
                  base_url: str = "") -> list[Outcome]:
    """发上传通知并记推送日志。不抛异常：发不出去只记失败。"""
    st = services.get_settings(s)
    if st.get("upload_notify_enabled", "1") != "1" or not doc_ids:
        return []
    client = s.get(Client, client_id)
    docs = list(s.scalars(select(Document).where(Document.id.in_(doc_ids), Document.deleted_at.is_(None))
                          .order_by(Document.id)))
    if client is None or not docs:
        return []
    users = recipients(s, client)
    if not users:
        return []
    wm = WorkMonth.parse(work_month)
    notice = build_notice(s, client, wm, docs, note, base_url)
    out: list[Outcome] = []
    for ch in channel_list(st):
        try:
            notifier = make_notifier(st, ch)
        except NotifyError:
            continue
        if notifier.config_problem():
            continue  # 这个渠道没配，不算失败
        for u in users:
            r = Recipient(u.display_name, u.email, wecom_id=u.wecom_id or "", feishu_id=u.feishu_id or "")
            problem = notifier.can_send_to(r)
            if problem:
                o = Outcome(u.display_name, ch, "skipped", problem)
            else:
                try:
                    notifier.send_text(r, notice.title, notice.lines)
                    o = Outcome(u.display_name, ch, "sent", notice.title)
                except NotifyError as e:
                    o = Outcome(u.display_name, ch, "failed", str(e))
            out.append(o)
            s.add(NotifyLog(user_id=u.id, client_id=client.id, work_month=str(wm), channel=ch,
                            sent_at=clock.now(), status=o.status, detail=f"上传通知：{o.detail}"))
    s.flush()
    return out
