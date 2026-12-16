"""月末汇总 Excel。输入是已经整理好的表格数据，这里只管排版。"""

from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

FILLS = {
    "green": PatternFill("solid", fgColor="E3F4E8"),
    "yellow": PatternFill("solid", fgColor="FDF1D6"),
    "red": PatternFill("solid", fgColor="FBE3E1"),
    "grey": PatternFill("solid", fgColor="F2F3F5"),
}
_HEAD_FILL = PatternFill("solid", fgColor="EEF0F3")
_THIN = Side(style="thin", color="D9DCE1")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)


@dataclass
class Sheet:
    title: str
    headers: list[str]
    rows: list[list] = field(default_factory=list)
    # 与 rows 等长；每行一个 {列序号: 颜色键}，给状态格上色
    colors: list[dict[int, str]] = field(default_factory=list)


def _width(value) -> int:
    s = "" if value is None else str(value)
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def build_workbook(sheets: list[Sheet], title_line: str = "") -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    for sh in sheets:
        ws = wb.create_sheet(sh.title)
        start = 1
        if title_line:
            ws.cell(row=1, column=1, value=title_line).font = Font(bold=True, size=12)
            start = 3
        for j, h in enumerate(sh.headers, 1):
            c = ws.cell(row=start, column=j, value=h)
            c.font = Font(bold=True)
            c.fill = _HEAD_FILL
            c.border = _BORDER
            c.alignment = Alignment(vertical="center")
        for i, row in enumerate(sh.rows):
            colors = sh.colors[i] if i < len(sh.colors) else {}
            for j, v in enumerate(row, 1):
                c = ws.cell(row=start + 1 + i, column=j, value=v)
                c.border = _BORDER
                if (j - 1) in colors and colors[j - 1] in FILLS:
                    c.fill = FILLS[colors[j - 1]]
                if hasattr(v, "year") and hasattr(v, "month"):
                    c.number_format = "yyyy-mm-dd"
        ws.freeze_panes = ws.cell(row=start + 1, column=2)
        for j, h in enumerate(sh.headers, 1):
            longest = max([_width(h)] + [_width(r[j - 1]) for r in sh.rows if j - 1 < len(r)])
            ws.column_dimensions[get_column_letter(j)].width = min(max(longest + 2, 8), 60)
        if sh.rows:
            ws.auto_filter.ref = f"A{start}:{get_column_letter(len(sh.headers))}{start + len(sh.rows)}"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
