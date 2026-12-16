"""客户 Excel 批量导入、导出。导出的格式可以直接改完再导入。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import services
from .core.periods import WorkMonth
from .models import Client, Template, User

COLUMNS = ["客户名称*", "简称", "编号", "统一社会信用代码", "税种模板*", "负责会计", "联系人", "联系电话",
           "联系邮箱", "开始服务申报月", "自动催资料", "备注"]
KEYS = ["name", "short_name", "code", "credit_code", "template", "owner", "contact_name", "contact_phone",
        "contact_email", "service_start", "remind_enabled", "notes"]
MAX_ROWS = 2000
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_YES = {"是", "y", "yes", "true", "1", "开", "√"}
_NO = {"否", "n", "no", "false", "0", "关", ""}


@dataclass
class Row:
    line: int
    values: dict[str, str]
    errors: list[str] = field(default_factory=list)
    # 校验后得到的值
    template_code: str = ""
    owner_id: int | None = None
    owner_name: str = ""

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_json(self) -> dict:
        return {"line": self.line, "values": self.values, "template_code": self.template_code,
                "owner_id": self.owner_id}


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return f"{v.year:04d}-{v.month:02d}"
    if isinstance(v, date):
        return f"{v.year:04d}-{v.month:02d}"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def normalize_month(s: str) -> str | None:
    s = s.strip()
    if not s:
        return ""
    m = re.fullmatch(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*月?", s)
    if not m:
        return None
    try:
        return str(WorkMonth(int(m.group(1)), int(m.group(2)))) if 1 <= int(m.group(2)) <= 12 else None
    except ValueError:
        return None


def template_bytes(s: Session) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "客户"
    _header(ws)
    ws.append(["青禾商贸有限公司（示例，导入前删掉这一行）", "青禾商贸", "", "", "小规模纳税人（按季）", "",
               "王先生", "", "", "2027-01", "否", ""])
    help_ws = wb.create_sheet("填写说明")
    lines = [
        ["列", "说明"],
        ["客户名称*", "必填，不能与已有客户重名"],
        ["编号", "留空自动编号（C001、C002……）"],
        ["税种模板*", "必填，写下面任意一个模板名称"],
        ["负责会计", "写账号的用户名或显示名；留空表示暂不分配。会计本人导入时一律归自己"],
        ["开始服务申报月", "例如 2027-01；留空从本月起"],
        ["自动催资料", "是 / 否；开了才会在催资料日自动给联系邮箱发邮件"],
        [],
        ["可用模板"],
    ]
    lines += [[t.name] for t in s.scalars(select(Template).order_by(Template.sort))]
    lines += [[], ["可用账号（用户名 / 显示名）"]]
    lines += [[u.username, u.display_name] for u in s.scalars(select(User).where(User.active.is_(True)))]
    for line in lines:
        help_ws.append(line)
    help_ws.column_dimensions["A"].width = 28
    help_ws.column_dimensions["B"].width = 60
    return _save(wb)


def _header(ws) -> None:
    ws.append(COLUMNS)
    for i, _ in enumerate(COLUMNS, 1):
        c = ws.cell(row=1, column=i)
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="EEF0F3")
        ws.column_dimensions[get_column_letter(i)].width = 30 if i == 1 else 16
    ws.freeze_panes = "A2"


def _save(wb) -> bytes:
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_bytes(s: Session, user: User) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "客户"
    _header(ws)
    templates = {t.code: t.name for t in s.scalars(select(Template))}
    for c in s.scalars(services.visible_clients_query(user).order_by(Client.code)):
        ws.append([c.name, c.short_name, c.code, c.credit_code, templates.get(c.template_code, ""),
                   c.owner.username if c.owner else "", c.contact_name, c.contact_phone, c.contact_email,
                   c.service_start or "", "是" if c.remind_enabled else "否", c.notes])
    return _save(wb)


def parse(s: Session, data: bytes, user: User) -> list[Row]:
    try:
        wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # openpyxl 对坏文件会抛各种异常
        raise ValueError("读不了这个文件，请用下载的模板（.xlsx）填写") from e
    ws = wb["客户"] if "客户" in wb.sheetnames else wb.worksheets[0]
    rows_iter = ws.iter_rows(values_only=True)
    header = [_cell(v).rstrip("*") for v in next(rows_iter, ())]
    wanted = [c.rstrip("*") for c in COLUMNS]
    if header[: len(wanted)] != wanted:
        raise ValueError("表头和模板不一致，请用下载的模板填写，不要改动第一行")

    templates = list(s.scalars(select(Template)))
    by_tpl = {t.name: t.code for t in templates} | {t.code: t.code for t in templates}
    users = list(s.scalars(select(User).where(User.active.is_(True))))
    by_user = {u.username: u for u in users} | {u.display_name: u for u in users}
    existing_names = set(s.scalars(select(Client.name)))
    existing_codes = set(s.scalars(select(Client.code)))
    seen_names: set[str] = set()
    seen_codes: set[str] = set()

    out: list[Row] = []
    for i, raw in enumerate(rows_iter, start=2):
        vals = {k: _cell(raw[j]) if j < len(raw) else "" for j, k in enumerate(KEYS)}
        if not any(vals.values()):
            continue
        if len(out) >= MAX_ROWS:
            raise ValueError(f"一次最多导入 {MAX_ROWS} 户")
        r = Row(i, vals)
        name = vals["name"]
        if not name:
            r.errors.append("客户名称没填")
        elif "导入前删掉这一行" in name:
            r.errors.append("这是模板里的示例行，请删掉")
        elif name in existing_names:
            r.errors.append("已有同名客户")
        elif name in seen_names:
            r.errors.append("表里重复")
        seen_names.add(name)
        code = vals["code"]
        if code:
            if code in existing_codes:
                r.errors.append(f"编号 {code} 已被占用")
            elif code in seen_codes:
                r.errors.append(f"编号 {code} 在表里重复")
            seen_codes.add(code)
        tpl = by_tpl.get(vals["template"])
        if not tpl:
            r.errors.append("税种模板没填或写错" if vals["template"] else "税种模板没填")
        else:
            r.template_code = tpl
        if not user.is_admin:
            r.owner_id, r.owner_name = user.id, user.display_name
        elif vals["owner"]:
            u = by_user.get(vals["owner"])
            if u is None:
                r.errors.append(f"找不到账号：{vals['owner']}")
            else:
                r.owner_id, r.owner_name = u.id, u.display_name
        if vals["contact_email"] and not _EMAIL.match(vals["contact_email"]):
            r.errors.append("邮箱格式不对")
        month = normalize_month(vals["service_start"])
        if month is None:
            r.errors.append("开始服务申报月写成 2027-01 这样")
        else:
            vals["service_start"] = month
        flag = vals["remind_enabled"].lower()
        if flag in _YES:
            vals["remind_enabled"] = "是"
        elif flag in _NO:
            vals["remind_enabled"] = "否"
        else:
            r.errors.append("自动催资料填 是 或 否")
        out.append(r)
    return out


def import_rows(s: Session, rows: list[dict], user: User) -> list[Client]:
    """导入已检查过的行（Row.to_json() 的结果）。"""
    created = []
    for r in rows:
        v = r["values"]
        c = services.create_client(
            s, name=v["name"], template_code=r["template_code"], code=v["code"], user=user,
            short_name=v["short_name"], credit_code=v["credit_code"], contact_name=v["contact_name"],
            contact_phone=v["contact_phone"], contact_email=v["contact_email"],
            owner_user_id=r["owner_id"] if user.is_admin else user.id,
            service_start=v["service_start"] or None, remind_enabled=v["remind_enabled"] == "是",
            notes=v["notes"],
        )
        created.append(c)
    services.audit(s, user, "批量导入客户", "", f"{len(created)} 户")
    return created
