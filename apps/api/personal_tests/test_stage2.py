"""Offline regressions for the personal import, staged generation and recovery boundaries."""
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from apps.api.app.personal import provider
from apps.api.app.personal.api import create_app
from apps.api.app.personal.design import Case
from apps.api.app.personal.documents import preview
from apps.api.app.personal.exports import case_rows, export
from apps.api.app.personal.planning import Outline
from apps.api.app.personal.storage import SCHEMA, Conflict, Workspace
from apps.api.app.personal.tables import ImportCases, Selection, spreadsheet
from apps.api.app.personal.workflow import Action, Start, Workflow


def pdf_sample():
    writer = PdfWriter()
    page = writer.add_blank_page(width=320, height=150)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 100 Td (Order filter) Tj ET")
    page[NameObject("/Contents")] = stream
    writer.add_blank_page(width=320, height=150)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name))

    def test_document_formats_source_and_bounds(self):
        word = Document()
        word.add_paragraph("筛选")
        cells = word.add_table(rows=1, cols=2).rows[0].cells
        cells[0].text, cells[1].text = "操作", "结果"
        word.add_paragraph("完成")
        buf = io.BytesIO()
        word.save(buf)
        doc = preview(self.ws, "1.docx", buf.getvalue())
        self.assertEqual(doc["text"], "筛选\n操作 | 结果\n完成")
        pdf = preview(self.ws, "2.pdf", pdf_sample())
        self.assertEqual(pdf["text"], "Order filter")
        self.assertIn("第 2 页", pdf["warnings"][0])
        self.assertEqual(preview(self.ws, "3.txt", "预期".encode("gb18030"))["text"], "预期")
        md = preview(self.ws, "4.MD", b"# test\r\ncontent")
        self.assertEqual(md["text"], "# test\ncontent")
        draft = Workflow(self.ws).dispatch("draft", Start(project="项目", source_id=md["id"],
                                                           requirement="调整过的正文"))
        item = self.ws.detail(draft["id"])
        self.assertEqual(item["requirement"], "调整过的正文")
        self.assertEqual((self.ws.attachments / item["source"]["digest"]).read_bytes(), b"# test\r\ncontent")
        for filename, data in [("bad.docx", b"not a zip"), ("bad.pdf", b""), ("bad.doc", b"test"),
                               ("big.md", b"x" * 100001), ("binary.txt", b"a\0b")]:
            with self.assertRaises(Conflict):
                preview(self.ws, filename, data)

    def test_http_remap_import_edit_export_reimport(self):
        url = "http://127.0.0.1:17658"
        with TestClient(create_app(self.ws, Path("output/personal/portal"), url), base_url=url) as client:
            token = client.get("/").text.split('name="personal-session" content="')[1].split('"')[0]
            client.headers.update({"X-Personal-Session": token, "Idempotency-Key": "import-cases"})
            payload = '编号,场景名,步骤,预期,需求\nA1,=1+1,"打开\n点击","显示\n完成",REQ1'.encode()
            files = "/local/v1/files"
            source = client.post(files, params={"name": "历史.csv"}, content=payload).json()
            self.assertIn("用例标题", source["issue"])
            path = files + "/" + source["id"]
            columns = {**source["columns"], "title": 1}
            remap = client.post(path + "/preview", json={"columns": columns}).json()
            self.assertEqual(remap["count"], 1)
            self.assertEqual(self.ws.overview()["projects"], [])
            params = {"project": "历史", "columns": columns}
            result = client.post(path + "/import", json=params).json()
            self.assertEqual(client.post(path + "/import", json=params).json(), result)
            client.headers.update({"Idempotency-Key": "duplicate-id"})
            self.assertEqual(client.post(path + "/import", json=params).status_code, 409)
            self.assertEqual(len(self.ws.overview()["designs"]), 1)
            original = self.ws.detail(result["id"])
            case = original["points"][0]["cases"][0]
            self.assertEqual(case["source_row"], 2)
            self.assertEqual(original["jobs"], [])
            self.assertIn("'=1+1", export(original, "cases", "csv").decode("utf-8-sig"))
            change = Case(title="=1+2", steps=case["versions"][0]["steps"], precondition="有订单")
            self.ws.edit_case(result["id"], case["id"], 1, change, True)
            download = "/local/v1/designs/" + result["id"] + "/exports/cases.xlsx"
            self.assertEqual(client.get(download, params={"revision": 1}).status_code, 409)
            data = client.get(download, params={"revision": 2}).content
            cells = load_workbook(io.BytesIO(data)).active
            self.assertEqual((cells["D2"].data_type, cells["D2"].value), ("s", "=1+2"))
            self.assertEqual((cells["I2"].value, cells["J2"].value), ("v2", "个人确认"))
            new = preview(self.ws, "roundtrip.xlsx", data)
            self.assertEqual(new["count"], 1)
            copied = spreadsheet(self.ws, new["id"], ImportCases(project="回读"), "copy")
            copied = self.ws.detail(copied["id"])
            self.assertFalse(copied["points"][0]["cases"][0]["versions"][0]["confirmed"])
            self.assertEqual([r[:8] for r in case_rows(self.ws.detail(result["id"]))],
                             [r[:8] for r in case_rows(copied)])

    def test_invalid_rows_are_atomic_and_formula_is_rejected(self):
        header = "编号,标题,步骤,预期\n"
        for data in ['1,测试,"一\n二",完成', "1,测试,一,完成\n1,重复,二,完成"]:
            source = preview(self.ws, "data.csv", (header + data).encode())
            self.assertIn("行", source["issue"])
            with self.assertRaises(Conflict):
                spreadsheet(self.ws, source["id"], ImportCases(project="未写入"), "invalid")
        self.assertFalse(self.ws.overview()["projects"])
        book = Workbook()
        book.active.append(["用例标题", "步骤", "预期"])
        book.active.append(["标题", "动作", "=1+1"])
        buf = io.BytesIO()
        book.save(buf)
        with self.assertRaisesRegex(Conflict, "公式"):
            preview(self.ws, "a.xlsx", buf.getvalue())

    def test_multiple_sheets_and_duplicate_columns(self):
        book = Workbook()
        sheet = book.create_sheet("用例")
        sheet.append(["标题", "操作步骤", "预期结果"])
        sheet.append(["测试", "打开", "展示"])
        buf = io.BytesIO()
        book.save(buf)
        source = preview(self.ws, "data.xlsx", buf.getvalue())
        self.assertIn("工作表为空", source["issue"])
        self.assertEqual(spreadsheet(self.ws, source["id"], Selection(sheet="用例"))["count"], 1)
        selection = Selection(sheet="用例", columns={"title": 0, "action": 1, "expected": 1})
        self.assertIn("重复映射", spreadsheet(self.ws, source["id"], selection)["issue"])
        duplicate = preview(self.ws, "multi.csv", "标题,步骤,预期,预期结果\nA,B,C,D".encode())
        self.assertNotIn("expected", duplicate["columns"])
        self.assertEqual(duplicate["count"], 0)

    def test_large_case_tables_preview_remap_and_import_through_last_step(self):
        # Leave the final header blank so it must remain available for manual mapping.
        book = Workbook()
        sheet = book.active
        sheet.append(["编号", "标题", "步骤序号", "操作步骤"] + [None] * 60 + ["预期结果"])
        lines = ["编号,标题,步骤序号,操作步骤" + "," * 61 + "预期结果"]
        for i in range(1, 3003):
            sheet.append([f"T{i}", f"标题{i}", 1, "查询"] + [None] * 60 + ["出现结果", "结果可见"])
            lines.append(f"T{i},标题{i},1,查询" + "," * 61 + "出现结果,结果可见")
        sheet.append(["T3002", None, 2, "返回"] + [None] * 60 + ["结束", "回到列表"])
        lines.append("T3002,,2,返回" + "," * 61 + "结束,回到列表")
        buf = io.BytesIO()
        book.save(buf)
        for ext, data in (("xlsx", buf.getvalue()), ("csv", "\n".join(lines).encode())):
            with self.subTest(ext=ext):
                table = preview(self.ws, "大表." + ext, data)
                self.assertEqual(table["columns"]["expected"], 64)
                self.assertEqual((table["count"], len(table["sample"]), len(table["examples"])), (3002, 4, 3))
                self.assertEqual(len(table["headers"]), 66)
                columns = {**table["columns"], "expected": 65}
                remapped = spreadsheet(self.ws, table["id"], Selection(columns=columns))
                self.assertEqual(remapped["examples"][0]["steps"][0]["expected"], "结果可见")
                result = spreadsheet(self.ws, table["id"], ImportCases(project=ext, columns=columns), ext)
                saved = self.ws.detail(result["id"])["points"][0]["cases"]
                self.assertEqual(len(saved), 3002)
                self.assertEqual(saved[-1]["source_row"], 3003)
                self.assertEqual(saved[-1]["versions"][0]["steps"][-1], {"action": "返回", "expected": "回到列表"})

    def test_sparse_excel_preserves_line_numbers_and_checks_unmapped_formulas(self):
        book = Workbook()
        s = book.active
        s.append(["标题", "步骤", "预期"])
        s["XFD1"].number_format = "0.00"
        s["A5008"], s["B5008"], s["C5008"] = "稀疏", "点击", "完成"
        s["XFD10000"].number_format = "0.00"
        buf = io.BytesIO()
        book.save(buf)
        table = preview(self.ws, "sparse.xlsx", buf.getvalue())
        self.assertEqual(table["headers"], ["标题", "步骤", "预期"])
        self.assertEqual(table["examples"][0]["row"], 5008)
        s["CM5800"] = "=1+1"
        buf = io.BytesIO()
        book.save(buf)
        with self.assertRaisesRegex(Conflict, "第 5800 行含公式"):
            preview(self.ws, "formula.xlsx", buf.getvalue())

    def test_late_duplicate_still_rolls_back_large_import(self):
        rows = ["编号,标题,步骤,预期", *(f"{i},测试,操作,成功" for i in range(3001)), "1,重复,操作,成功"]
        table = preview(self.ws, "repeat.csv", "\n".join(rows).encode())
        self.assertIn("第 3003 行编号重复", table["issue"])
        with self.assertRaisesRegex(Conflict, "第 3003 行编号重复"):
            spreadsheet(self.ws, table["id"], ImportCases(project="未写入"), "late")
        self.assertFalse(self.ws.overview()["projects"])

    def test_v1_migration_preserves_case_history(self):
        home = self.ws.path.parent / "legacy"
        home.mkdir()
        with closing(sqlite3.connect(home / "personal.sqlite3")) as db:
            db.executescript(SCHEMA + """
              INSERT INTO models VALUES('m','A','https://example.org','M',1,'now');
              INSERT INTO projects VALUES('p','project');
              INSERT INTO designs(id,project_id,requirement,status) VALUES('d','p','v1','ready');
              INSERT INTO jobs(id,design_id,model_id,phase,version,state,input)
                VALUES('j','d','m','generate','legacy','done','{}');
              INSERT INTO points VALUES('t','d','j','point','[]');
              INSERT INTO cases VALUES('c','t');
              INSERT INTO revisions VALUES('c',1,'{"title":"v1"}',0,'now');
              INSERT INTO revisions VALUES('c',2,'{"title":"v2"}',1,'now');
            """)
        item = Workspace(home).detail("d")
        self.assertEqual([v["title"] for v in item["points"][0]["cases"][0]["versions"]], ["v1", "v2"])
        with closing(sqlite3.connect(next(home.glob("before-v2-*.sqlite3")))) as backup:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(backup.execute("SELECT count(*) FROM revisions").fetchone()[0], 2)


def reply(**values):
    return provider.Reply(json.dumps(values), {"total_tokens": 20}, "model")


def batch(*numbers):
    return reply(items=[{"number": n, "cases": [
        {"title": f"用例 {n}", "precondition": "", "steps": [{"action": f"选择条件{n}", "expected": f"显示结果{n}"}]}
    ]} for n in numbers])


class Generation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name))
        self.flow = Workflow(self.ws)
        with self.ws.transaction(write=True) as db:
            for name, active in [("enabled", 1), ("another", 0)]:
                db.execute("INSERT INTO models VALUES(?,?,'https://example.org','M',?,'now')",
                           (name, name, active))
        self.enterContext(patch.object(provider, "read_key", return_value="test"))
        self.request = self.enterContext(patch.object(provider, "request"))
        criteria = [f"条件{i}" for i in range(1, 6)]
        self.outline = Outline(points=[{"title": f"测试点{i}", "criteria": [i]} for i in range(1, 6)])
        self.initial = [reply(criteria=criteria, questions=[]), reply(**self.outline.model_dump())]
        self.start = Start(project="P", requirement="共享前提：" + "，".join(criteria),
                           mode="staged", model_id="enabled")

    def drain(self):
        for _ in range(15):
            if not self.flow.process_next():
                return
        self.fail("queue did not drain")

    def command(self, action, **kwargs):
        return Action(action=action, revision=self.ws.detail(self.design)["revision"],
                      model_id="enabled", **kwargs)

    def prepare(self, *remaining):
        self.request.side_effect = [*self.initial, *remaining]
        self.design = self.flow.dispatch("new", self.start)["id"]
        self.drain()
        self.assertEqual(self.ws.detail(self.design)["status"], "scope")
        self.assertEqual(self.request.call_count, 2)

    def test_stage_save_selection_restart_without_resend(self):
        self.prepare(batch(1, 2, 3), batch(4))
        self.outline.points[1].included = False
        self.outline.points[0].title = "已修改"
        save = self.command("save_scope", scope=self.outline)
        self.flow.dispatch("save", save, self.design)
        self.flow = Workflow(Workspace(self.ws.path.parent))
        self.drain()
        saved = self.ws.detail(self.design)
        self.assertEqual([r["state"] for r in saved["coverage"]], ["scope", "excluded", "scope", "scope", "scope"])
        self.assertIn("已排除", export(saved, "points", "md").decode())
        self.assertEqual(load_workbook(io.BytesIO(export(saved, "points", "xlsx"))).active["B2"].value, "已修改")
        with self.assertRaises(Conflict):
            self.flow.dispatch("different-key", save, self.design)
        confirm = self.command("confirm_scope", scope=Outline(points=saved["scope"]))
        receipt = self.flow.dispatch("confirm", confirm, self.design)
        self.flow.process_next()
        self.assertEqual(self.ws.detail(self.design)["jobs"][-1]["state"], "received")
        self.flow = Workflow(Workspace(self.ws.path.parent))
        self.assertEqual(self.flow.dispatch("confirm", confirm, self.design), receipt)
        self.flow.process_next()
        pending = self.ws.detail(self.design)
        self.assertEqual((len(pending["points"]), pending["status"]), (3, "queued"))
        self.assertEqual(pending["coverage"][-1]["state"], "pending")
        self.flow = Workflow(Workspace(self.ws.path.parent))
        self.drain()
        done = self.ws.detail(self.design)
        self.assertEqual(done["status"], "ready")
        self.assertEqual([p["criteria"] for p in done["points"]], [[1], [3], [4], [5]])
        self.assertEqual([r["state"] for r in done["coverage"]], ["draft", "excluded", "draft", "draft", "draft"])
        self.assertEqual(self.request.call_count, 4)
        for call in self.request.call_args_list[2:]:
            self.assertNotIn("条件2", str(call.args[3]))
            self.assertNotIn("background", call.args[3])

    def test_second_batch_unknown_retry_only_unfinished(self):
        self.prepare(batch(1, 2, 3), provider.ModelError("未收到", unknown=True), batch(4, 5))
        self.flow.dispatch("ok", self.command("confirm_scope", scope=self.outline), self.design)
        self.drain()
        partial = self.ws.detail(self.design)
        self.assertEqual((partial["status"], len(partial["points"])), ("unknown", 3))
        self.assertIn("共享前提", str(self.request.call_args.args[3]["background"]))
        self.assertEqual(len(list(case_rows(partial))), 4)
        with self.assertRaises(Conflict):
            self.flow.dispatch("revise", self.command("revise_scope"), self.design)
        self.flow = Workflow(self.ws)
        self.drain()
        self.assertEqual(self.request.call_count, 4)
        self.flow.dispatch("retry", self.command("retry"), self.design)
        self.drain()
        self.assertEqual(self.request.call_args_list[3].args[3], self.request.call_args_list[4].args[3])
        current = self.ws.detail(self.design)
        self.assertEqual(current["points"][:3], partial["points"])
        self.assertEqual((current["status"], len(current["points"])), ("ready", 5))

    def test_bad_batch_returns_to_scope_no_partial_writes(self):
        self.prepare(batch(1, 3))
        self.flow.dispatch("bad", self.command("confirm_scope", scope=self.outline), self.design)
        self.drain()
        item = self.ws.detail(self.design)
        self.assertEqual((item["status"], item["points"]), ("failed", []))
        self.flow.dispatch("revise", self.command("revise_scope"), self.design)
        self.assertEqual(self.ws.detail(self.design)["status"], "scope")
        for p in self.outline.points:
            p.included = False
        with self.assertRaises(Conflict):
            self.flow.dispatch("empty", self.command("confirm_scope", scope=self.outline), self.design)
        self.assertEqual(self.ws.detail(self.design)["scope"], item["scope"])

    def test_switch_model_or_context_pauses_queued_batch(self):
        self.prepare()
        self.flow.dispatch("ok", self.command("confirm_scope", scope=self.outline), self.design)
        self.ws.activate("another")
        self.drain()
        self.assertEqual(self.ws.detail(self.design)["status"], "paused")
        self.assertEqual(self.request.call_count, 2)
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement='修改' WHERE id=?", (self.design,))
        with self.assertRaises(Conflict):
            self.flow.dispatch("invalid", self.command("retry"), self.design)

    def test_one_click_large_requirement_also_resumes_by_batch(self):
        self.request.side_effect = [*self.initial, batch(1, 2, 3), batch(4, 5)]
        self.start.mode = "auto"
        design = self.flow.dispatch("auto", self.start)["id"]
        self.drain()
        item = self.ws.detail(design)
        self.assertEqual([j["phase"] for j in item["jobs"]], ["review", "outline", "batch", "batch"])
        self.assertEqual((item["status"], len(item["points"])), ("ready", 5))
