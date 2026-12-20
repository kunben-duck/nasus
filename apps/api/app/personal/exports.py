"""Export only stored records; no provider access, formulas or active content."""
from __future__ import annotations

import csv
import io

from .storage import Conflict
from .tables import HEADERS

MIME = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "csv": "text/csv", "md": "text/markdown"}


def case_rows(design, *, drafts=False):
    yield [aliases[0] for aliases in HEADERS.values()] + ["修订", "确认状态"]
    for point in design["points"]:
        for case in point["cases"]:
            versions = case["versions"]
            latest = versions[-1]
            if drafts and latest["confirmed"]:
                continue
            version = latest if drafts else next((v for v in reversed(versions) if v["confirmed"]), latest)
            for n, step in enumerate(version["steps"], 1):
                yield [case["number"], case["requirement_ref"] or design["id"], point["title"],
                       version["title"], version["precondition"], str(n), step["action"],
                       step["expected"], f"v{version['revision']}",
                       "个人确认" if version["confirmed"] else "草稿（待复核）"]


def point_rows(design):
    yield ["序号", "测试点", "关联条件", "范围"]
    for i, point in enumerate(design["scope"] or design["points"], 1):
        criteria = "\n".join(f"{n}. {design['criteria'][n-1]}" for n in point["criteria"])
        state = "已选择" if point.get("included", True) else "已排除"
        if design["status"] == "scope":
            state += "（草稿）"
        yield [str(i), point["title"], criteria, state]


def excel(rows, title):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    book = Workbook()
    ws = book.active
    ws.title = title
    ws.freeze_panes = "B2"
    ws.sheet_view.showGridLines = False
    widths = [23, 26, 29, 38, 36, 13, 48, 48, 12, 16] if len(rows[0]) > 4 else [10, 45, 62, 24]
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    for n, row in enumerate(rows, 1):
        is_header = n == 1
        for i, text in enumerate(row, 1):
            if len(text) > 32767:
                raise Conflict("单元格超出 Excel 上限，请使用文本导出。")
            cell = ws.cell(n, i, text)
            cell.data_type = "s"
            cell.font = Font(name="Calibri", bold=is_header, size=11, color="FFFFFF" if is_header else "243650")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            color = "23416A" if is_header else ("EFF5FB" if n % 2 == 0 else "FFFFFF")
            cell.fill = PatternFill("solid", fgColor=color)
        ws.row_dimensions[n].height = 26 if is_header else min(400, 24 + 16 * max(
            sum(1 + len(line) * 2 // width for line in s.split("\n")) for s, width in zip(row, widths)))
    ws.auto_filter.ref = ws.dimensions
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


def export(design, kind, fmt):
    if kind in ("cases", "drafts") and fmt in ("xlsx", "csv"):
        rows = list(case_rows(design, drafts=kind == "drafts"))
        title = "用例草稿" if kind == "drafts" else "测试用例"
    elif kind == "points" and fmt in ("xlsx", "md"):
        rows = list(point_rows(design))
        title = "测试点"
    else:
        raise Conflict("不支持该导出格式。")
    if len(rows) < 2:
        raise Conflict("尚无可导出的内容。")
    if fmt == "xlsx":
        return excel(rows, title)
    if fmt == "csv":
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, quoting=csv.QUOTE_ALL)
        for row in rows:
            writer.writerow(["'" + cell if cell.lstrip().startswith(("=", "+", "-", "@")) else cell for cell in row])
        return buf.getvalue().encode("utf-8-sig")
    # Indented blocks keep user text literal in a Markdown preview.
    lines = ["# 测试点", "", f"需求编号：{design['id']}", ""]
    for i, point, criteria, state in rows[1:]:
        lines.extend([f"## {i} · {state}", "", *("    " + line for line in point.splitlines()),
                      "", "关联条件", "", *("    " + line for line in criteria.splitlines()), ""])
    return "\n".join(lines).encode()
