"""配置：配置文件 + 环境变量（环境变量优先）。

查找顺序：环境变量 DAIZHANG_CONFIG 指定的文件 → <数据目录>/config.toml → ./config.toml。
"""

from __future__ import annotations

import os
import secrets
import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Config:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8790
    base_url: str = ""  # 生成上传链接用，例如 https://desk.example.com；留空按访问地址
    max_upload_mb: int = 30
    link_days: int = 30
    scheduler: bool = True
    secret_key: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "daizhang.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


def _read_toml(path: Path) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def _bool(v: str) -> bool:
    return v.strip().lower() in {"1", "true", "yes", "on"}


def load(data_dir: str | Path | None = None) -> Config:
    env = os.environ
    raw: dict = {}
    candidates = []
    if env.get("DAIZHANG_CONFIG"):
        candidates.append(Path(env["DAIZHANG_CONFIG"]))
    dd = Path(data_dir or env.get("DAIZHANG_DATA_DIR") or "data")
    candidates += [dd / "config.toml", Path("config.toml")]
    for c in candidates:
        if c.is_file():
            raw = _read_toml(c)
            break

    server = raw.get("server", {})
    uploads = raw.get("uploads", {})
    if "data_dir" in raw and not data_dir and not env.get("DAIZHANG_DATA_DIR"):
        dd = Path(raw["data_dir"])

    cfg = Config(
        data_dir=dd,
        host=env.get("DAIZHANG_HOST", server.get("host", "127.0.0.1")),
        port=int(env.get("DAIZHANG_PORT", server.get("port", 8790))),
        base_url=env.get("DAIZHANG_BASE_URL", server.get("base_url", "")).rstrip("/"),
        max_upload_mb=int(env.get("DAIZHANG_MAX_UPLOAD_MB", uploads.get("max_mb", 30))),
        link_days=int(env.get("DAIZHANG_LINK_DAYS", uploads.get("link_days", 30))),
        scheduler=_bool(env["DAIZHANG_SCHEDULER"]) if "DAIZHANG_SCHEDULER" in env
        else bool(server.get("scheduler", True)),
    )
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.files_dir.mkdir(parents=True, exist_ok=True)
    cfg.secret_key = env.get("DAIZHANG_SECRET_KEY") or _secret(cfg.data_dir)
    return cfg


def _secret(data_dir: Path) -> str:
    """会话签名密钥：第一次运行时生成，存在数据目录里。"""
    p = data_dir / "secret.key"
    if p.is_file():
        s = p.read_text(encoding="utf-8").strip()
        if s:
            return s
    s = secrets.token_urlsafe(48)
    p.write_text(s, encoding="utf-8")
    return s
