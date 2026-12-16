"""数据表。时间一律存北京时间（不带时区的本地时间）。"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(64))
    email: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(16), default="accountant")  # admin / accountant
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    notify_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    upload_notify: Mapped[bool] = mapped_column(Boolean, default=True)  # 客户上传后马上通知
    wecom_id: Mapped[str] = mapped_column(String(64), default="")  # 企业微信 userid，群消息里 @ 用
    feishu_id: Mapped[str] = mapped_column(String(64), default="")  # 飞书 open_id，群消息里 @ 用
    created_at: Mapped[datetime] = mapped_column(DateTime)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


class Client(Base):
    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    short_name: Mapped[str] = mapped_column(String(64), default="")
    credit_code: Mapped[str] = mapped_column(String(32), default="")
    taxpayer_type: Mapped[str] = mapped_column(String(16), default="small")  # small/general/individual
    template_code: Mapped[str] = mapped_column(String(32), default="")
    contact_name: Mapped[str] = mapped_column(String(64), default="")
    contact_phone: Mapped[str] = mapped_column(String(32), default="")
    contact_email: Mapped[str] = mapped_column(String(200), default="")
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active / paused
    service_start: Mapped[str | None] = mapped_column(String(7), nullable=True)  # 申报月
    service_end: Mapped[str | None] = mapped_column(String(7), nullable=True)
    bookkeep_rule: Mapped[str | None] = mapped_column(String(32), nullable=True)
    close_rule: Mapped[str | None] = mapped_column(String(32), nullable=True)
    remind_enabled: Mapped[bool] = mapped_column(Boolean, default=False)  # 自动发催资料邮件
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime)

    owner: Mapped[User | None] = relationship()
    items: Mapped[list[ClientItem]] = relationship(
        back_populates="client", cascade="all, delete-orphan", order_by="ClientItem.id"
    )

    @property
    def display_name(self) -> str:
        return self.short_name or self.name


class TaxKind(Base):
    __tablename__ = "tax_kinds"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    periods: Mapped[str] = mapped_column(String(64))  # 逗号分隔：month,quarter,year
    due_rule: Mapped[str] = mapped_column(String(32), default="deadline")
    annual_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    sort: Mapped[int] = mapped_column(Integer, default=0)


class DocKind(Base):
    __tablename__ = "doc_kinds"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    sort: Mapped[int] = mapped_column(Integer, default=0)


class Template(Base):
    __tablename__ = "templates"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    taxpayer_type: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text)  # JSON：{"taxes": [[code, period]], "docs": [code]}
    sort: Mapped[int] = mapped_column(Integer, default=0)


class ClientItem(Base):
    """每户的税种和资料配置（从模板复制后可逐户修改）。"""

    __tablename__ = "client_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    item_type: Mapped[str] = mapped_column(String(16))  # collect / file
    ref_code: Mapped[str] = mapped_column(String(32))
    period: Mapped[str] = mapped_column(String(16), default="month")
    due_rule: Mapped[str | None] = mapped_column(String(32), nullable=True)
    active_from: Mapped[str | None] = mapped_column(String(7), nullable=True)
    active_to: Mapped[str | None] = mapped_column(String(7), nullable=True)

    client: Mapped[Client] = relationship(back_populates="items")


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (UniqueConstraint("client_id", "work_month", "item_key", name="uq_task"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    work_month: Mapped[str] = mapped_column(String(7), index=True)
    belong_period: Mapped[str] = mapped_column(String(8))
    category: Mapped[str] = mapped_column(String(16))
    item_key: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(200))
    due_date: Mapped[date] = mapped_column(Date, index=True)
    status: Mapped[str] = mapped_column(String(16), default="todo")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    client: Mapped[Client] = relationship()
    assignee: Mapped[User | None] = relationship(foreign_keys=[assignee_id])
    finisher: Mapped[User | None] = relationship(foreign_keys=[done_by])


class HolidayRow(Base):
    __tablename__ = "holidays"

    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # holiday（放假区间）/ workday（调休上班）
    name: Mapped[str] = mapped_column(String(32), default="")
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(200), default="")


class TaxDeadline(Base):
    __tablename__ = "tax_deadlines"
    __table_args__ = (UniqueConstraint("year", "month", name="uq_deadline"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    deadline: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(200), default="")


class UploadLink(Base):
    __tablename__ = "upload_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    work_month: Mapped[str] = mapped_column(String(7))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    nonce: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 用来重新算出链接；旧链接为空
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    client: Mapped[Client] = relationship()


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), index=True)
    work_month: Mapped[str] = mapped_column(String(7))
    belong_period: Mapped[str] = mapped_column(String(8))
    doc_kind: Mapped[str] = mapped_column(String(32))
    original_name: Mapped[str] = mapped_column(String(300))
    stored_path: Mapped[str] = mapped_column(String(600))  # 相对文件根目录
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16))  # link / staff
    upload_link_id: Mapped[int | None] = mapped_column(ForeignKey("upload_links.id"), nullable=True)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)

    client: Mapped[Client] = relationship()


class NotifyLog(Base):
    __tablename__ = "notify_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id", ondelete="SET NULL"), nullable=True)
    work_month: Mapped[str] = mapped_column(String(7), default="")
    channel: Mapped[str] = mapped_column(String(16))
    sent_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16))  # sent / failed / skipped
    detail: Mapped[str] = mapped_column(Text, default="")

    user: Mapped[User | None] = relationship()


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(200), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime)


class SchemaVersion(Base):
    __tablename__ = "schema_version"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime)
