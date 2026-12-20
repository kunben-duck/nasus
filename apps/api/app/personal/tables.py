"""Case table interchange. A numbered step occupies one row in our export."""
from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path

from pydantic import Field, ValidationError

from .design import Case, Contract
from .documents import decode_text, load_table
from .storage import Conflict, encode, insert_case, new_id, project_id

HEADERS = {
    "number": ("用例编号", "编号", "用例ID", "ID", "Case ID"),
    "reference": ("关联需求", "需求编号", "需求", "Requirement"),
    "point": ("测试点", "模块", "Test point"),
    "title": ("用例标题", "标题", "用例名称", "名称", "Title"),
    "precondition": ("前置条件", "前提", "Precondition"),
    "step": ("步骤序号", "序号", "Step No"),
    "action": ("操作步骤", "步骤", "测试步骤", "操作", "Steps", "Action"),
    "expected": ("预期结果", "预期", "期望结果", "Expected", "Expected result"),
}
REQUIRED = {"title", "action", "expected"}


class Selection(Contract):
    sheet: str | None = None
    columns: dict[str, int] | None = None


class ImportCases(Selection):
    project: str = Field(min_length=1, max_length=80)


def clean_cell(value):
    return "" if value is None else str(value).strip()


def table_rows(ext, data, sheet):
    rows = []
    if ext == ".csv":
        if sheet not in (None, "CSV"):
            raise Conflict("CSV 文件没有其他工作表。")
        reader = csv.reader(io.StringIO(decode_text(data), newline=""), strict=True)
        for i, row in enumerate(reader):
            if i > 3000 or len(row) > 64:
                raise Conflict("表格请控制在 3000 行数据、64 列以内。")
            rows.append([clean_cell(value) for value in row])
        return ["CSV"], rows
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    try:
        sheets = [ws.title for ws in book.worksheets]
        if not sheets:
            raise Conflict("未找到工作表。")
        if sheet and sheet not in sheets:
            raise Conflict("工作表不存在。")
        selected = book[sheet or sheets[0]]
        if (selected.max_column or 0) > 64 or (selected.max_row or 0) > 3001:
            raise Conflict("工作表请控制在 3000 行数据、64 列以内。")
        for i, row in enumerate(selected.iter_rows()):
            if i > 3000 or len(row) > 64:
                raise Conflict("工作表超过行列限制。")
            if any(c.data_type == "f" for c in row):
                raise Conflict(f"第 {i+1} 行含公式，请先将公式转换为值。")
            rows.append([clean_cell(c.value) for c in row])
        return sheets, rows
    finally:
        book.close()


def infer_columns(headers):
    result = {}
    for field, aliases in HEADERS.items():
        names = {a.casefold() for a in aliases}
        matches = [i for i, title in enumerate(headers) if title.casefold() in names]
        if len(matches) == 1:
            result[field] = matches[0]
    return result


def steps_from_cells(action, expected, explicit, line):
    if not action or not expected:
        raise Conflict(f"第 {line} 行缺少操作或预期。")
    if explicit:
        return [{"action": action, "expected": expected}]
    actions, results = action.splitlines(), expected.splitlines()
    if len(actions) != len(results) or not all(s.strip() for s in actions + results):
        raise Conflict(f"第 {line} 行步骤与预期无法逐行对应，请修正原表或使用步骤序号列。")
    return [{"action": a, "expected": b} for a, b in zip(actions, results)]


def parse_cases(rows, columns):
    cases = []
    seen = set()
    missing = sorted(REQUIRED - columns.keys())
    if missing:
        raise Conflict("请映射：" + "、".join(HEADERS[k][0] for k in missing))
    if len(set(columns.values())) != len(columns):
        raise Conflict("同一列不可重复映射。")
    for line, row in rows:
        record = {k: row[i] if i < len(row) else "" for k, i in columns.items()}
        number = record.get("number", "")
        order = record.get("step", "")
        if order and (not order.isdecimal() or len(order) > 3 or int(order) < 1):
            raise Conflict(f"第 {line} 行步骤序号无效。")
        title = record["title"]
        steps = steps_from_cells(record["action"], record["expected"], order, line)
        if order and int(order) > 1:
            if not cases or not number or cases[-1]["number"] != number:
                raise Conflict(f"第 {line} 行缺少同编号的前一步。")
            previous = cases[-1]
            if int(order) != len(previous["steps"]) + 1 or any(
                    record.get(k) and record[k] != previous[k]
                    for k in ("title", "precondition", "point", "reference")):
                raise Conflict(f"第 {line} 行用例信息不一致或步骤不连续。")
            previous["steps"].extend(steps)
            continue
        if number and number in seen:
            raise Conflict(f"第 {line} 行编号重复。多行用例请映射步骤序号列。")
        seen.add(number)
        if not title or len(title) > 2000 or len(number) > 200:
            raise Conflict(f"第 {line} 行标题为空或字段超长。")
        cases.append({"number": number, "reference": record.get("reference", ""),
                      "point": record.get("point") or "历史用例", "title": title,
                      "precondition": record.get("precondition", ""), "steps": steps, "row": line})
    if not cases:
        raise Conflict("未找到用例数据。")
    for item in cases:
        try:
            Case(**{k: item[k] for k in ("title", "steps", "precondition")})
        except ValidationError:
            raise Conflict(f"第 {item['row']} 行字段过长、步骤为空或超过 16 步。") from None
        if max(len(item["point"]), len(item["reference"])) > 2000:
            raise Conflict(f"第 {item['row']} 行需求或测试点超过 2000 字。")
    return cases


def table_preview(ext, data, selection=None, *, commit=False):
    selection = selection or Selection()
    sheets, entries = table_rows(ext, data, selection.sheet)
    rows = [(i, row) for i, row in enumerate(entries, 1) if any(row)]
    if not rows:
        if not commit and len(sheets) > 1:
            return {"headers": [], "columns": {}, "sheets": sheets, "sheet": selection.sheet or sheets[0],
                    "sample": [], "issue": "当前工作表为空，请选择其他工作表。", "count": 0, "examples": []}
        raise Conflict("表格为空。")
    _, headers = rows[0]
    columns = selection.columns if selection.columns is not None else infer_columns(headers)
    if any(k not in HEADERS or i < 0 or i >= len(headers) for k, i in columns.items()):
        raise Conflict("列映射无效。")
    result = {"headers": headers, "columns": columns, "sheets": sheets,
              "sheet": selection.sheet or sheets[0], "sample": [row for _, row in rows[1:5]]}
    try:
        cases = parse_cases(rows[1:], columns)
    except Conflict as exc:
        if commit:
            raise
        return {**result, "issue": str(exc), "count": 0, "examples": []}
    if commit:
        return cases
    return {**result, "count": len(cases), "examples": cases[:3]}


def spreadsheet(workspace, source, selection, key=None):
    filename, data = load_table(workspace, source)
    try:
        rows = table_preview(Path(filename).suffix.lower(), data, selection, commit=key is not None)
    except (ValueError, csv.Error, KeyError):
        raise Conflict("工作表内容无效。") from None
    if key is None:
        return rows
    digest = hashlib.sha256(encode([source, selection.model_dump()]).encode()).hexdigest()
    with workspace.transaction(write=True) as db:
        previous = db.execute("SELECT * FROM commands WHERE id=?", (key,)).fetchone()
        if previous:
            if previous["fingerprint"] != digest:
                raise Conflict("操作编号已使用。")
            return json.loads(previous["result"])
        project = project_id(db, selection.project)
        duplicate = db.execute("""SELECT c.number,c.id FROM cases c JOIN points p ON p.id=c.point_id
                                  JOIN designs d ON d.id=p.design_id WHERE d.project_id=?""", (project,))
        numbers = {r["number"] or "TC-" + r["id"][:12] for r in duplicate}
        design = new_id()
        db.execute("""INSERT INTO designs(id,project_id,requirement,status,mode,source_id)
                      VALUES(?,?,?,'ready','imported',?)""",
                   (design, project, f"历史用例 · {filename} · {selection.sheet or '默认表'}", source))
        points = {}
        for row in rows:
            if row["number"] and row["number"] in numbers:
                raise Conflict(f"第 {row['row']} 行编号在当前项目已存在，未覆盖原用例。")
            title = row["point"]
            if title not in points:
                points[title] = new_id()
                db.execute("INSERT INTO points VALUES(?,?,NULL,?,'[]')", (points[title], design, title))
            case = Case(**{k: row[k] for k in ("title", "steps", "precondition")})
            insert_case(db, points[title], case, number=row["number"] or None,
                        reference=row["reference"], row=row["row"])
        result = {"id": design}
        db.execute("INSERT INTO commands VALUES(?,?,?)", (key, digest, encode(result)))
        return result
