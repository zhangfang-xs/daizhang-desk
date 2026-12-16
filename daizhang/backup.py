"""备份：把数据库、客户资料、配置打成一个 zip，放在 <数据目录>/backups/。

恢复（手动）：停掉服务 → 把 zip 解压到一个空的数据目录 → 用这个目录启动。
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import clock
from .config import Config

PREFIX = "代账备份_"


@dataclass(frozen=True)
class BackupFile:
    path: Path
    size: int
    created: datetime

    @property
    def name(self) -> str:
        return self.path.name


def backups_dir(cfg: Config) -> Path:
    d = cfg.data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_backup(cfg: Config, keep: int = 14) -> BackupFile:
    target_dir = backups_dir(cfg)
    stamp = clock.now().strftime("%Y%m%d-%H%M%S")
    target = target_dir / f"{PREFIX}{stamp}.zip"
    n = 1
    while target.exists():
        n += 1
        target = target_dir / f"{PREFIX}{stamp}-{n}.zip"
    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".db", dir=target_dir)
    os.close(tmp_fd)
    tmp_db = Path(tmp_name)
    partial = target.with_suffix(".zip.part")
    try:
        # 用 SQLite 自带的在线备份，服务开着也能得到一致的快照
        if cfg.db_path.exists():
            src = sqlite3.connect(cfg.db_path)
            dst = sqlite3.connect(tmp_db)
            with dst:
                src.backup(dst)
            src.close()
            dst.close()
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as z:
            if cfg.db_path.exists():
                z.write(tmp_db, "daizhang.db")
            for name in ("config.toml", "secret.key"):
                p = cfg.data_dir / name
                if p.is_file():
                    z.write(p, name)
            files = cfg.files_dir
            if files.is_dir():
                for p in sorted(files.rglob("*")):
                    if p.is_file():
                        z.write(p, "files/" + p.relative_to(files).as_posix())
            z.writestr("说明.txt", "代账月结工作台备份\n"
                                   f"时间：{clock.now():%Y-%m-%d %H:%M:%S}（北京时间）\n\n"
                                   "恢复：停掉服务，把本压缩包解压到一个空的数据目录，用这个目录启动。\n"
                                   "压缩包里有登录密钥（secret.key）和全部客户资料，请妥善保管。\n")
        partial.replace(target)
    finally:
        tmp_db.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
    prune(cfg, keep)
    return _info(target)


def _info(p: Path) -> BackupFile:
    st = p.stat()
    return BackupFile(p, st.st_size, datetime.fromtimestamp(st.st_mtime, clock.TZ).replace(tzinfo=None))


def list_backups(cfg: Config) -> list[BackupFile]:
    d = backups_dir(cfg)
    return sorted((_info(p) for p in d.glob(f"{PREFIX}*.zip")), key=lambda b: b.name, reverse=True)


def prune(cfg: Config, keep: int) -> int:
    keep = max(1, keep)
    removed = 0
    for b in list_backups(cfg)[keep:]:
        b.path.unlink(missing_ok=True)
        removed += 1
    return removed


def find_backup(cfg: Config, name: str) -> Path | None:
    """按文件名找备份；只认备份目录里、名字合规的文件。"""
    if "/" in name or "\\" in name or not name.startswith(PREFIX) or not name.endswith(".zip"):
        return None
    p = backups_dir(cfg) / name
    return p if p.is_file() else None
