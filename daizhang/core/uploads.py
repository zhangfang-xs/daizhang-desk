"""客户免登录上传：令牌、文件校验、归档路径。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePath

ALLOWED_EXTENSIONS = frozenset({
    ".pdf", ".ofd", ".xml", ".jpg", ".jpeg", ".png", ".heic", ".webp",
    ".xls", ".xlsx", ".csv", ".doc", ".docx", ".zip", ".txt",
})
DEFAULT_MAX_BYTES = 30 * 1024 * 1024

_UNSAFE = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class UploadError(ValueError):
    pass


# ---------- 令牌 ----------


def new_token() -> str:
    """32 字节随机令牌，URL 安全。"""
    return secrets.token_urlsafe(32)


def new_nonce() -> str:
    return secrets.token_urlsafe(24)


def derive_token(secret: str, nonce: str) -> str:
    """由服务端密钥和链接的随机数算出令牌。只有库、没有密钥的人算不出来。"""
    digest = hmac.new(secret.encode("utf-8"), b"upload-link:" + nonce.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token: str, token_hash: str) -> bool:
    return hmac.compare_digest(hash_token(token), token_hash)


@dataclass(frozen=True)
class LinkState:
    expires_at: datetime
    revoked_at: datetime | None


def link_problem(link: LinkState | None, now: datetime) -> str | None:
    """链接不能用时返回原因，能用返回 None。"""
    if link is None:
        return "链接无效"
    if link.revoked_at is not None:
        return "链接已作废"
    if now >= link.expires_at:
        return "链接已过期"
    return None


# ---------- 文件名与路径 ----------


def safe_component(name: str, fallback: str = "未命名") -> str:
    """把任意字符串变成可以做文件名或目录名的一段。"""
    name = unicodedata.normalize("NFC", name or "")
    name = PurePath(name.replace("\\", "/")).name  # 去掉路径部分
    name = _UNSAFE.sub("_", name).strip(" .")
    if not name or name in {".", ".."}:
        name = fallback
    stem = name.split(".")[0].upper()
    if stem in _WINDOWS_RESERVED:
        name = "_" + name
    if len(name) > 120:
        p = PurePath(name)
        suffix = p.suffix[:16]
        name = p.stem[: 120 - len(suffix)] + suffix
    return name


def check_file(filename: str, size: int, max_bytes: int = DEFAULT_MAX_BYTES) -> str:
    """校验文件名和大小，返回清洗后的文件名。"""
    clean = safe_component(filename)
    ext = PurePath(clean).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise UploadError(f"不支持的文件类型：{ext or '无扩展名'}")
    if size <= 0:
        raise UploadError("文件是空的")
    if size > max_bytes:
        raise UploadError(f"文件太大，单个不能超过 {max_bytes // (1024 * 1024)} MB")
    return clean


def archive_dir(root: Path, client_code: str, client_name: str, belong_period: str, doc_kind_name: str) -> Path:
    """归档目录：<root>/<客户编号_简称>/<所属期>/<资料类别>/"""
    client_dir = safe_component(f"{client_code}_{client_name}")
    d = root / client_dir / safe_component(belong_period) / safe_component(doc_kind_name)
    resolved_root = root.resolve()
    if resolved_root not in d.resolve().parents:
        raise UploadError("归档路径不对")
    return d


def stored_name(clean_name: str, now: datetime) -> str:
    """存储文件名加时间和随机前缀，同名文件不会互相覆盖。"""
    return f"{now:%Y%m%d-%H%M%S}_{secrets.token_hex(3)}_{clean_name}"


# ---------- 频率限制 ----------


class RateLimiter:
    """按键（例如 IP）限制一段时间内的次数。进程内存，单机够用。"""

    def __init__(self, limit: int, window_seconds: float, clock=time.monotonic):
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = self.clock()
        q = self._hits.setdefault(key, deque())
        while q and now - q[0] >= self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True
