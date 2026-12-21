"""Admission is atomic, limited to a pinned requirement and confirmed evidence."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from apps.api.app.personal import case_search, cycle_store, delegate_scope as scope, project_library
from apps.api.app.personal.agent_tools import make_tools
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, encode, insert_case, project_id

HOME = "打开首页，页面显示“配送查询”"
CITY = "在城市输入框输入“上海”，点击“查询”，页面显示“可配送”"
BRIEF = HOME + "。\n" + CITY
TITLE = "配送范围"
HOME_CASE = Case(title="首页配送查询", precondition="", steps=[dict(action="打开首页", expected="页面显示“配送查询”")])
CITY_CASE = Case(title=TITLE, precondition="", steps=[
    dict(action="在城市输入框输入“上海”，点击“查询”", expected="页面显示“可配送”")])
NEW = dict(point="城市查询", source=CITY, content=CITY_CASE.model_dump())


class DelegateScopeTests(TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(TemporaryDirectory())))
        with self.ws.transaction(write=True) as db:
            self.project, self.other = project_id(db, "配送"), project_id(db, "其他")
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('input',?,'draft',?)",
                       (self.project, BRIEF))
            self.ids = {}
            for key in ("old", "draft", "foreign"):
                project = self.other if key == "foreign" else self.project
                db.execute("INSERT INTO designs(id,project_id,status,requirement,mode) "
                           "VALUES(?,?,'ready','导入批次','imported')", (key, project))
                db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,'配送查询','[]')", (key, key))
                self.ids[key] = insert_case(db, key, HOME_CASE, number=key)
                if key != "draft":
                    db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=?", (self.ids[key],))

    def reuse(self, name="old"):
        return dict(case_id=self.ids[name], revision=1, design_revision=1, source=HOME, point="首页",
                    content=HOME_CASE.model_dump())

    def test_requirement_rejects_import_wrong_project_and_stale_evidence(self):
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET dialogue=? WHERE id='input'",
                       (encode([{"questions": ["模型建议"], "answer": "实际需求"}]),))
            self.assertEqual(scope.requirement(db, self.project, "input", 1), BRIEF + "\n实际需求")
            for project, key, revision in ((self.other, "input", 1), (self.project, "old", 1),
                                           (self.project, "input", 2)):
                with self.subTest(key=key), self.assertRaises(Conflict):
                    scope.requirement(db, project, key, revision)

    def test_admission_keeps_order_origin_and_versions_without_duplicate_requirement(self):
        with self.ws.transaction(write=True) as db:
            ctx = scope.context(db, self.project, BRIEF, False)
            self.assertEqual([r["case_id"] for r in ctx["history"]], [self.ids["old"]])
            scope.validate(db, self.project, ctx)
            refs = scope.publish(db, self.project, "input", 1, BRIEF, [NEW, self.reuse()], "cycle")
            self.assertEqual(refs[1].case_id, self.ids["old"])
            self.assertEqual(refs[0].design_revision, 1)
            cycle = dict(project_id=self.project, cases=[], auto_ui=True)
            cycle_store.bind(db, cycle, refs, browser_authorized=True)
            self.assertEqual([r["design_id"] for r in cycle["cases"]], ["cycle", "old"])
            visible = project_library.page(db, self.project, "case", q="input", visibility="confirmed")
            self.assertEqual(visible["total"], 1)
            self.assertEqual(visible["items"][0]["source"], "delegated")
            self.assertEqual(project_library.page(db, self.project, "requirement")["total"], 1)
            with self.assertRaises(Conflict):
                scope.publish(db, self.project, "input", 1, BRIEF, [NEW], "cycle")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(self.ws.detail("input")["revision"], 1)
        self.assertEqual(self.ws.detail("old")["revision"], 1)
        design = self.ws.detail("cycle")
        self.assertEqual(design["criteria"], [CITY])
        self.assertEqual(design["points"][0]["cases"][0]["requirement_ref"], "input")
        self.assertEqual(design["coverage"][0]["state"], "confirmed")
        tools = {t.name: t for t in make_tools(self.ws, self.project, lambda _: None)}
        self.assertEqual(json.loads(tools["project_summary"].invoke({}))["requirements"], 1)
        self.assertEqual(len(json.loads(tools["search_requirements"].invoke({"query": "城市"}))), 1)

    def test_confirmed_search_excludes_unreviewed_import_even_on_exact_number_match(self):
        with self.ws.transaction() as db:
            self.assertEqual(case_search.ranked(db, self.project, "draft", generation=True)[0]["case_id"],
                             self.ids["draft"])
            self.assertEqual(scope.context(db, self.project, "draft", False)["history"], [])

    def test_no_empty_design_for_reuse_only_and_no_partial_admission(self):
        with self.ws.transaction(write=True) as db:
            for bad in (self.reuse("draft"), self.reuse("foreign"), self.reuse() | {"revision": 2},
                        self.reuse() | {"design_revision": 2}, self.reuse() | {"content": CITY_CASE.model_dump()},
                        NEW, dict(NEW, source="无此依据"), dict(NEW, source=HOME)):
                with self.subTest(row=bad), self.assertRaises(Conflict):
                    scope.publish(db, self.project, "input", 1, BRIEF, [NEW, bad], "test")
            refs = scope.publish(db, self.project, "input", 1, BRIEF, [self.reuse()], "test")
            self.assertEqual(refs[0].case_id, self.ids["old"])
            self.assertFalse(db.execute("SELECT id FROM designs WHERE id='test'").fetchall())
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0], 3)

    def test_changed_history_is_detected_before_binding(self):
        with self.ws.transaction() as db:
            ctx = scope.context(db, self.project, BRIEF, False)
        self.ws.edit_case("old", self.ids["old"], 1, HOME_CASE, True)
        with self.ws.transaction() as db:
            with self.assertRaises(Conflict):
                scope.validate(db, self.project, ctx)
            with self.assertRaises(Conflict):
                scope.publish(db, self.project, "input", 1, BRIEF, [self.reuse()], "cycle")

    def test_related_history_does_not_export_credential_examples(self):
        sample = HOME_CASE.model_copy(update={"precondition": "token=sample-data"})
        self.ws.edit_case("old", self.ids["old"], 1, sample, True)
        with self.ws.transaction() as db:
            self.assertEqual(scope.context(db, self.project, BRIEF, False)["history"], [])

    def test_project_code_summary_is_optional_filtered_and_revocable(self):
        with self.ws.transaction(write=True) as db:
            for key, project, active in (("live", self.project, 1), ("revoked", self.project, 0),
                                         ("foreign", self.other, 1)):
                db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions,current_id,active)
                    VALUES(?,?,'private-path','private-id','',?,?)""", (key, project, key, active))
                db.execute("INSERT INTO code_snapshots(id,root_id,signature,manifest,summary) VALUES(?,?,'s','{}',?)",
                           (key, key, encode({"files": 7, "routes": 2, "private": "private-code"})))
                data = dict(changes=[{"path": "private-file"}], recommendations=[
                    dict(id=self.ids["old"], revision=1, level="direct", reason="private text")])
                db.execute("INSERT INTO code_reports(id,root_id,args,fingerprint,state,body) "
                           "VALUES(?,?,'{}','s','done',?)", (key, key, encode(data)))
            self.assertFalse(scope.context(db, self.project, BRIEF, False)["code_summary"])
            ctx = scope.context(db, self.project, BRIEF, True)
            self.assertEqual([r["id"] for r in ctx["_roots"]], ["live"])
            self.assertIn("7 个文件", ctx["code_summary"])
            self.assertIn("历史用例序号 1", ctx["code_summary"])
            self.assertNotIn("private", encode(ctx))
            scope.validate(db, self.project, ctx)
            db.execute("UPDATE code_roots SET active=0 WHERE id='live'")
            with self.assertRaises(Conflict):
                scope.validate(db, self.project, ctx)
