"""群机器人 Webhook 公用：发 JSON、检查返回、截断长消息。"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from urllib.parse import urlparse

from ..core.digest import Digest
from .base import NotifyError


def check_url(url: str) -> str | None:
    if not url:
        return "没有填写 Webhook 地址"
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not p.hostname:
        return "Webhook 地址应以 https:// 开头"
    return None


def post_json(url: str, payload: dict, timeout: float = 15) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise NotifyError(f"群机器人返回 HTTP {e.code}") from e
    except (urllib.error.URLError, OSError) as e:
        raise NotifyError(f"连不上群机器人：{e}") from e
    try:
        return json.loads(body) if body.strip() else {}
    except ValueError as e:
        raise NotifyError(f"群机器人返回的不是 JSON：{body[:100]}") from e


def digest_lines(d: Digest) -> list[tuple[str, list[str]]]:
    """[(小标题, [每行])]"""
    out = []
    for name, items in d.sections():
        if items:
            out.append((f"{name} {len(items)} 项",
                        [f"{it.due_date:%m-%d} {it.client} {it.title}（{it.belong_period}）{it.status_name}"
                         for it in items]))
    return out


def fit_bytes(lines: list[str], limit: int, more: str = "……其余 {n} 项请到系统查看") -> list[str]:
    """按 UTF-8 字节数截断（每行算上换行符），超出部分换成一句提示。"""
    if sum(len(line.encode("utf-8")) + 1 for line in lines) <= limit:
        return list(lines)
    out: list[str] = []
    used = 0
    for i, line in enumerate(lines):
        size = len(line.encode("utf-8")) + 1
        tail = more.format(n=len(lines) - i)
        if used + size + len(tail.encode("utf-8")) + 1 > limit:
            out.append(tail)
            return out
        out.append(line)
        used += size
    return out
