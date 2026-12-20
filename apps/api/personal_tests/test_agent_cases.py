"""Offline checks for case selection, generator evidence and human adoption."""
import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from openpyxl import load_workbook

from apps.api.app.personal import agent_cases, case_search, code_index
from apps.api.app.personal.agent_tools import make_tools
from apps.api.app.personal.design import Case
from apps.api.app.personal.documents import preview
from apps.api.app.personal.exports import export
from apps.api.app.personal.storage import Conflict, Workspace, encode, insert_case, project_id
from apps.api.app.personal.tables import ImportCases, spreadsheet


def sample(title, action="打开", expected="完成"):
    return Case(title=title, precondition="", steps=[{"action": action, "expected": expected}])


class AgentCasesTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "订单")
            self.other = project_id(db, "其他")
            for design, pid, status in [("main", self.project, "ready"), ("busy", self.project, "queued"),
                                        ("other", self.other, "ready")]:
                db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES(?,?,'需求',?)",
                           (design, pid, status))
                db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,'测试点','[]')",
                           (design, design))
            self.cid = insert_case(db, "main", sample("初始草稿"))

    def approve(self):
        self.ws.edit_case("main", self.cid, 1, sample("支付", "扫码", "余额扣减"), True)

    def test_step_search_in_large_project_and_exact_number(self):
        with self.ws.transaction(write=True) as db:
            old = sample("文章编辑", "填写 Summer Notes 并保存", "回读显示修改后的标题")
            old.precondition = "设置繁体语言"
            cid = insert_case(db, "main", old, number="RW-ARTICLE-01")
            short = insert_case(db, "main", sample("文章编辑"), number="A")
            db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=?", (cid,))
            for i in range(2000):
                insert_case(db, "main", sample(f"文章编辑 {i}", "点击保存", "标题未变"), number="RW-" + str(i))
            insert_case(db, "other", old, number="RW-ARTICLE-01")
            insert_case(db, "busy", old, number="RW-ARTICLE-01")
            for query in ["繁体语言", "Summer Notes", "回读显示修改后的标题", "rw-article-01"]:
                self.assertEqual(case_search.ranked(db, self.project, query, limit=1)[0]["case_id"], cid)
            self.assertEqual(case_search.ranked(db, self.project, "A")[0]["case_id"], short)
            self.assertEqual([r["case_id"] for r in case_search.ranked(db, self.project, "文章编辑 Summer Notes")], [cid])
            self.assertEqual([r["case_id"] for r in case_search.ranked(db, self.project, "rw-article-01")], [cid])
            self.assertEqual([x["case_id"] for x in agent_cases.history(db, self.project, "Summer Notes")], [cid])
            self.assertFalse(case_search.ranked(db, self.project, "找不到的字段"))

    def test_migrate_v5_and_rollback_index(self):
        self.approve()
        with self.ws.transaction(write=True) as db:
            db.execute("DROP TABLE case_terms")
            db.execute("PRAGMA user_version=5")
        ws = Workspace(self.ws.path.parent)
        self.assertEqual(len(list(ws.path.parent.glob("before-v6-*.sqlite3"))), 1)
        with self.assertRaisesRegex(Conflict, "rollback"):
            with ws.transaction(write=True) as db:
                insert_case(db, "main", sample("不得留下索引"))
                raise Conflict("rollback")
        with ws.transaction() as db:
            self.assertEqual(case_search.ranked(db, self.project, "余额扣减")[0]["revision"], 2)
            self.assertFalse(case_search.ranked(db, self.project, "初始草稿"))
            self.assertFalse(db.execute("SELECT 1 FROM case_terms WHERE term='留下'").fetchone())

    def test_effective_version_across_regression_tools_and_history(self):
        self.approve()
        self.ws.edit_case("main", self.cid, 2, sample("退款"), True)
        self.ws.edit_case("main", self.cid, 3, sample("未审核修改"), False)
        with self.ws.transaction() as db:
            row, = code_index.case_list(db, self.project)
            self.assertEqual((row["title"], row["revision"], row["confirmed"]), ("退款", 3, True))
            item = agent_cases.lookup(db, self.project, self.cid)
            self.assertEqual(agent_cases.history(db, self.project, "退款"), [item])
            self.assertEqual(item["content"], sample("退款").model_dump())
            for old in ("支付", "初始草稿", "未审核修改"):
                self.assertEqual(agent_cases.history(db, self.project, old), [])
        tools = {tool.name: tool for tool in make_tools(self.ws, self.project, self.fail)}
        summary = json.loads(tools["project_summary"].invoke({}))
        self.assertEqual((summary["confirmed_cases"], summary["draft_cases"]), (1, 0))
        self.assertEqual(json.loads(tools["search_cases"].invoke({"query": "未审核修改"})), [])
        self.assertEqual(json.loads(tools["search_cases"].invoke({})), [
            {"number": item["number"], "title": "退款", "revision": 3, "confirmed": True}])

    def test_import_and_step_matches_do_not_include_unapproved_edits(self):
        self.approve()
        source = preview(self.ws, "history.csv", "编号,标题,步骤,预期\nH1,回读,选择,到账通知".encode())
        imported = spreadsheet(self.ws, source["id"], ImportCases(project="订单"), "import")["id"]
        with self.ws.transaction() as db:
            item = agent_cases.lookup(db, self.project, self.cid)
            for term in ("扫码", "请检查余额扣减规则", "支付"):
                self.assertEqual(agent_cases.history(db, self.project, term), [item])
            original, = agent_cases.history(db, self.project, "到账通知")
            self.assertEqual((original["number"], original["confirmed"]), ("H1", False))
            self.assertEqual(agent_cases.history(db, self.other, "到账通知"), [])
        self.ws.edit_case(imported, original["case_id"], 1, sample("待确认编辑"), False)
        with self.ws.transaction() as db:
            self.assertEqual(agent_cases.history(db, self.project, "待确认编辑"), [])

    def test_history_is_bounded_and_scoped(self):
        with self.ws.transaction(write=True) as db:
            hidden = [insert_case(db, design, sample("订单")) for design in ("other", "busy")]
            for i in range(20):
                insert_case(db, "main", sample(f"订单{i}", "A" * 1800))
            db.execute("UPDATE revisions SET confirmed=1 WHERE case_id!=?", (self.cid,))
            items = agent_cases.history(db, self.project, "订单")
            self.assertTrue(items)
            self.assertLessEqual(len(items), 8)
            self.assertLessEqual(len(encode(items)), 12000)
            self.assertTrue(all(item["design_id"] == "main" for item in items))
            for item in items:
                self.assertEqual(item["content"]["steps"][0]["action"], "A" * 1800)
            for cid in hidden:
                with self.assertRaises(Conflict):
                    agent_cases.lookup(db, self.project, cid)
            for term in ("", "   ", "初始草稿", "无关内容"):
                self.assertEqual(agent_cases.history(db, self.project, term), [])

    def test_standard_and_draft_exports(self):
        self.approve()
        with self.assertRaises(Conflict):
            export(self.ws.detail("main"), "drafts", "xlsx")
        self.ws.edit_case("main", self.cid, 2, sample("未审核"), False)
        with self.ws.transaction(write=True) as db:
            insert_case(db, "main", sample("历史草稿"))
        design = self.ws.detail("main")
        book = load_workbook(io.BytesIO(export(design, "cases", "xlsx")))
        sheet = book.active
        self.assertEqual((sheet["D2"].value, sheet["I2"].value, sheet["J2"].value), ("支付", "v2", "个人确认"))
        self.assertEqual(sheet["D3"].value, "历史草稿")
        self.assertIn("草稿", sheet["J3"].value)
        self.assertNotIn("未审核", export(design, "cases", "csv").decode("utf-8-sig"))
        drafts = load_workbook(io.BytesIO(export(design, "drafts", "xlsx"))).active
        self.assertIn("草稿", drafts.title)
        self.assertEqual((drafts["D2"].value, drafts["I2"].value), ("未审核", "v3"))
        self.assertIn("草稿", drafts["J2"].value)

    def test_never_confirmed_uses_latest_draft_without_promoting_it(self):
        self.ws.edit_case("main", self.cid, 1, sample("修订草稿"), False)
        with self.ws.transaction() as db:
            case, = code_index.case_list(db, self.project)
            self.assertEqual((case["title"], case["revision"], case["confirmed"]), ("修订草稿", 2, False))
            self.assertFalse(agent_cases.lookup(db, self.project, self.cid)["confirmed"])
            self.assertEqual(agent_cases.history(db, self.project, "修订草稿"), [])
        tools = {tool.name: tool for tool in make_tools(self.ws, self.project, self.fail)}
        self.assertEqual(json.loads(tools["project_summary"].invoke({}))["draft_cases"], 1)
        result, = json.loads(tools["search_cases"].invoke({"query": "修订草稿"}))
        self.assertEqual((result["revision"], result["confirmed"]), (2, False))

    def test_adopt_requires_a_current_confirmation_and_valid_case(self):
        proposal = sample("拟采用").model_dump()
        with self.ws.transaction(write=True) as db:
            with self.assertRaises(Conflict):
                agent_cases.adopt(db, self.project, self.cid, 1, proposal)
        self.approve()
        with self.ws.transaction(write=True) as db:
            for project, base, content in [(self.other, 2, proposal), (self.project, 1, proposal),
                                           (self.project, 2, {**proposal, "steps": []})]:
                with self.assertRaises(Conflict):
                    agent_cases.adopt(db, project, self.cid, base, content)
        self.ws.edit_case("main", self.cid, 2, sample("在途编辑"), False)
        with self.ws.transaction(write=True) as db:
            for base in (2, 3):
                with self.assertRaises(Conflict):
                    agent_cases.adopt(db, self.project, self.cid, base, proposal)
        design = self.ws.detail("main")
        self.assertEqual(design["revision"], 3)
        self.assertEqual([v["title"] for v in design["points"][0]["cases"][0]["versions"]],
                         ["初始草稿", "支付", "在途编辑"])

    def test_adoption_shares_caller_transaction_and_preserves_other_drafts(self):
        self.approve()
        proposal = sample("已复核").model_dump()
        with self.assertRaisesRegex(Conflict, "rollback"):
            with self.ws.transaction(write=True) as db:
                self.assertEqual(agent_cases.adopt(db, self.project, self.cid, 2, proposal), 3)
                raise Conflict("rollback")
        with self.ws.transaction(write=True) as db:
            insert_case(db, "main", sample("其他草稿"))
            self.assertEqual(agent_cases.adopt(db, self.project, self.cid, 2, proposal), 3)
            self.assertEqual(agent_cases.lookup(db, self.project, self.cid)["content"], proposal)
        design = self.ws.detail("main")
        self.assertEqual((design["status"], design["revision"]), ("ready", 3))
        self.assertEqual([v["confirmed"] for v in design["points"][0]["cases"][0]["versions"]],
                         [False, True, True])

    def test_two_adoptions_of_same_base_cannot_overwrite_each_other(self):
        self.approve()

        def adopt(title):
            try:
                with self.ws.transaction(write=True) as db:
                    agent_cases.adopt(db, self.project, self.cid, 2, sample(title).model_dump())
                return title
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = [name for name in pool.map(adopt, ["甲", "乙"]) if name]
        self.assertEqual(len(winners), 1)
        design = self.ws.detail("main")
        self.assertEqual((design["status"], design["revision"]), ("confirmed", 3))
        versions = design["points"][0]["cases"][0]["versions"]
        self.assertEqual([(v["revision"], v["title"]) for v in versions],
                         [(1, "初始草稿"), (2, "支付"), (3, winners[0])])
