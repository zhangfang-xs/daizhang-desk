"""数据库连接与结构迁移。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from . import clock
from .models import Base, SchemaVersion


def make_engine(db_path: Path | str) -> Engine:
    url = "sqlite://" if str(db_path) == ":memory:" else f"sqlite:///{Path(db_path).as_posix()}"
    kwargs = {"connect_args": {"check_same_thread": False}}
    if str(db_path) == ":memory:":
        from sqlalchemy.pool import StaticPool

        kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        if str(db_path) != ":memory:":
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    return engine


def make_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


# 结构迁移：按版本号顺序执行。以后改表时在这里追加函数，不改已有的。
def _v1(engine: Engine) -> None:
    Base.metadata.create_all(engine)


def _add_columns(engine: Engine, table: str, columns: list[tuple[str, str]]) -> None:
    """给已有表加列；已经有的跳过（新库在 _v1 里已按最新模型建好）。"""
    with engine.begin() as conn:
        have = {row[1] for row in conn.exec_driver_sql(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in have:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _v2(engine: Engine) -> None:
    """0.2.0：链接可重复查看、自动催资料、群机器人 @、资料删除、客户推送记录。"""
    _add_columns(engine, "users", [("wecom_id", "VARCHAR(64) NOT NULL DEFAULT ''"),
                                   ("feishu_id", "VARCHAR(64) NOT NULL DEFAULT ''")])
    _add_columns(engine, "clients", [("remind_enabled", "BOOLEAN NOT NULL DEFAULT 0")])
    _add_columns(engine, "upload_links", [("nonce", "VARCHAR(64)")])
    _add_columns(engine, "documents", [("deleted_at", "DATETIME"),
                                       ("deleted_by", "INTEGER REFERENCES users(id)")])
    _add_columns(engine, "notify_log", [("client_id", "INTEGER REFERENCES clients(id) ON DELETE SET NULL"),
                                        ("work_month", "VARCHAR(7) NOT NULL DEFAULT ''")])
    with engine.begin() as conn:
        # 旧的单选推送渠道并入多选
        row = conn.exec_driver_sql("SELECT value FROM settings WHERE key='notify_channel'").first()
        if row is not None:
            exists = conn.exec_driver_sql("SELECT 1 FROM settings WHERE key='notify_channels'").first()
            if exists is None:
                conn.exec_driver_sql("INSERT INTO settings(key, value) VALUES ('notify_channels', ?)", (row[0],))
            conn.exec_driver_sql("DELETE FROM settings WHERE key='notify_channel'")


def _v3(engine: Engine) -> None:
    """0.3.0：客户上传后马上通知负责会计。"""
    _add_columns(engine, "users", [("upload_notify", "BOOLEAN NOT NULL DEFAULT 1")])


MIGRATIONS: list[tuple[int, Callable[[Engine], None]]] = [
    (1, _v1),
    (2, _v2),
    (3, _v3),
]


def migrate(engine: Engine) -> int:
    SchemaVersion.__table__.create(engine, checkfirst=True)
    with Session(engine) as s:
        done = {v for (v,) in s.execute(select(SchemaVersion.version))}
    current = max(done, default=0)
    for version, fn in MIGRATIONS:
        if version in done:
            continue
        fn(engine)
        with Session(engine) as s:
            s.add(SchemaVersion(version=version, applied_at=clock.now()))
            s.commit()
        current = version
    return current
