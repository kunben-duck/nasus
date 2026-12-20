"""Exercise the personal agent's real tool schemas against a temporary workspace."""
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from langchain_core.tools import BaseTool
from pydantic import ValidationError

from apps.api.app.personal import code_index, code_tree, provider
from apps.api.app.personal.agent_tools import make_tools
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, encode, insert_case, new_id, project_id


def sample(title):
    return Case(title=title, precondition="private-setup",
                steps=[{"action": "private-action", "expected": "private-result"}])


class AgentToolsTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ws = Workspace(self.home / "workspace")
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "订单")
            self.other = project_id(db, "其他项目")
        self.seen = []
        self.tools = {t.name: t for t in make_tools(self.ws, self.project, self.seen.append)}
        for module, name in [(provider, "request"), (provider, "read_key"), (code_tree, "scan")]:
            forbidden = self.enterContext(patch.object(module, name, side_effect=AssertionError(name)))
            self.addCleanup(forbidden.assert_not_called)

    def invoke(self, name, **args):
        return json.loads(self.tools[name].invoke(args))

    def design(self, text, status="ready", *, project=None, mode="auto", document=False):
        did = new_id()
        with self.ws.transaction(write=True) as db:
            source = new_id() if document else None
            if source:
                db.execute("INSERT INTO sources(id,filename,digest,kind) VALUES(?,'private.pdf','x','document')",
                           (source,))
            db.execute("""INSERT INTO designs(id,project_id,requirement,status,mode,source_id)
                          VALUES(?,?,?,?,?,?)""", (did, project or self.project, text, status, mode, source))
        return did

    def case(self, did, title, number=None):
        point = new_id()
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO points VALUES(?,?,NULL,'测试点','[]')", (point, did))
            return insert_case(db, point, sample(title), number=number)

    def test_allowlist_and_bound_parameters(self):
        self.report(self.root(project=self.other))
        self.assertEqual(set(self.tools), {"project_summary", "search_requirements", "search_cases",
                                          "code_summary", "change_reports"})
        for name, tool in self.tools.items():
            self.assertIsInstance(tool, BaseTool)
            self.assertTrue(tool.description)
            self.assertEqual(set(tool.args), {"query"} if name.startswith("search_") else set())
            if name.startswith("search_"):
                self.assertTrue(tool.args["query"]["description"])
                with self.assertRaises(ValidationError):
                    tool.invoke({"project_id": self.other})
                with self.assertRaises(ValidationError):
                    tool.invoke({"query": "x" * 81})
            else:
                # LangChain discards all supplied arguments for zero-argument tools.
                self.assertEqual(tool.invoke({"project_id": self.other}), tool.invoke({}))
        self.assertEqual(self.invoke("project_summary"), {"project": "订单", "requirements": 0, "cases": 0,
                                                        "confirmed_cases": 0, "draft_cases": 0})
        self.assertEqual(self.seen, [])

    def test_current_cases_counts_and_project_scope(self):
        did = self.design("支付确认\nprivate-body")
        cid = self.case(did, "旧标题")
        self.ws.edit_case(did, cid, 1, sample("支付超时"), True)
        self.ws.edit_case(did, cid, 2, sample("支付失败"), False)
        draft = self.case(did, "旧草稿", "API_KEY=private-key")
        self.ws.edit_case(did, draft, 1, sample("支付重试"), False)
        imported = self.design("private.xlsx", mode="imported")
        other = self.case(imported, "导入", "Pay-01")
        self.ws.edit_case(imported, other, 1, sample("支付成功"), True)
        self.case(self.design("半成品", "queued"), "支付未完成")
        self.case(self.design("支付跨项目", project=self.other), "支付跨项目")
        self.assertEqual(self.invoke("project_summary"), {"project": "订单", "requirements": 2, "cases": 3,
                                                        "confirmed_cases": 2, "draft_cases": 1})
        self.assertEqual(self.invoke("search_requirements", query="支付"),
                         [{"title": "支付确认", "status": "ready"}])
        current = self.invoke("search_cases", query="支付")
        self.assertEqual(current, [
            {"number": "Pay-01", "title": "支付成功", "revision": 2, "confirmed": True},
            {"number": "[已隐藏]", "title": "支付重试", "revision": 2, "confirmed": False},
            {"number": "TC-" + cid[:12], "title": "支付超时", "revision": 2, "confirmed": True},
        ])
        self.assertEqual(self.invoke("search_cases", query="  pay-01 "), current[:1])
        self.assertEqual(self.invoke("search_cases", query="测试点"), current)
        for term in ("旧标题", "支付失败", "旧草稿", "跨项目", "未完成",
                     "private-setup", "private-action", "private-result", "%", "' OR 1=1 --"):
            self.assertEqual(self.invoke("search_cases", query=term), [])
        self.assertEqual(self.seen, [])

    def test_minimal_text_and_literal_search(self):
        self.design("附件正文 private-document", "draft", document=True)
        self.design("满 50%_减免\nprivate-body", "draft")
        self.assertEqual(self.invoke("search_requirements", query="%_"),
                         [{"title": "满 50%_减免", "status": "draft"}])
        self.assertEqual(self.invoke("search_requirements", query="附件"),
                         [{"title": "文档需求", "status": "draft"}])
        self.case(self.design("API_KEY=private-key"), r"C:\private\file", "/Users/private")
        self.design("sk-example1234567890")
        self.design("测试sk-private")
        self.design("标题\rprivate-body")
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE projects SET name='/private/project' WHERE id=?", (self.project,))
        for name in self.tools:
            result = self.tools[name].invoke({})
            self.assertNotIn("private", result)
            self.assertNotIn("sk-example", result)

    def test_row_and_text_limits(self):
        for i in range(12):
            text = f"{i} " + "长" * 150
            self.case(self.design(text), text, text)
        for name in ("search_requirements", "search_cases"):
            rows = self.invoke(name)
            self.assertEqual(len(rows), 10)
            self.assertTrue(rows[0]["title"].startswith("11 "))
            for row in rows:
                self.assertEqual(len(row["title"]), 80)
                self.assertLessEqual(len(row.get("number", "")), 80)

    def root(self, *, project=None, active=True, valid=True):
        rid, sid = new_id(), new_id()
        directory = self.home / rid
        directory.mkdir()
        identity = code_index.identity(directory) if valid else "wrong-identity"
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions,current_id,active)
                          VALUES(?,?,?,?,'private-rules',?,?)""",
                       (rid, project or self.project, str(directory), identity, sid, active))
            for key, files in [(new_id(), 99), (sid, 3)]:
                summary = {"files": files, "symbols": 4, "routes": 1, "edges": 2,
                           "unresolved": 0, "skipped": "private-skip"}
                db.execute("""INSERT INTO code_snapshots(id,root_id,signature,manifest,summary)
                              VALUES(?,?,'private-signature','private-manifest',?)""", (key, rid, encode(summary)))
        return rid

    def report(self, rid, state="done"):
        body = {"changes": [{"path": "/private/file", "hunks": [{"plus": "private-source"}]}],
                "impacts": [], "recommendations": [{"title": "private-case"}], "gaps": ["private-path"],
                "unknown_count": 2, "meta": {"base": "private-branch"}}
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO code_reports(id,root_id,args,fingerprint,state,body)
                          VALUES(?,?,'private-args','private-snapshot',?,?)""", (new_id(), rid, state, encode(body)))

    def test_authorized_current_profile_and_done_reports_only(self):
        rid = self.root()
        self.report(rid)
        self.report(rid)
        self.report(rid, "failed")
        self.report(rid, "running")
        for denied in (self.root(project=self.other), self.root(active=False), self.root(valid=False)):
            self.report(denied)
        with patch.object(code_index, "check", wraps=code_index.check) as check:
            profiles = self.invoke("code_summary")
            reports = self.invoke("change_reports")
        self.assertEqual(check.call_count, 4)
        self.assertEqual(self.seen, [rid, rid])
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0]["files"], 3)
        self.assertEqual(profiles[0]["symbols"], 4)
        self.assertEqual(len(reports), 2)
        for row in reports:
            self.assertEqual(row["root"], profiles[0]["root"])
            self.assertEqual((row["changes"], row["impacts"], row["recommendations"],
                              row["gaps"], row["unknown_count"]), (1, 0, 1, 1, 2))
        for value in ("private", str(self.home)):
            self.assertNotIn(value, encode([profiles, reports]))

    def test_record_outside_transaction_and_recheck_revocation(self):
        rid = self.root()
        self.report(rid)
        transaction = self.ws.transaction
        open_reads = []

        @contextmanager
        def guarded(*, write=False):
            with transaction(write=write) as db:
                if write:
                    self.assertFalse(open_reads)
                    yield db
                else:
                    db.execute("PRAGMA query_only=ON")
                    open_reads.append(db)
                    try:
                        yield db
                    finally:
                        open_reads.pop()

        def revoke(identifier):
            self.seen.append(identifier)
            with self.ws.transaction(write=True) as db:
                db.execute("UPDATE code_roots SET active=0 WHERE id=?", (identifier,))

        with patch.object(self.ws, "transaction", guarded):
            for tool in make_tools(self.ws, self.project, revoke):
                if tool.name == "change_reports":
                    self.assertEqual(json.loads(tool.invoke({})), [])
        self.assertEqual(self.invoke("code_summary"), [])
        self.assertEqual(self.invoke("change_reports"), [])
        self.assertEqual(self.seen, [rid])

    def test_bounded_code_results_and_record_failure(self):
        for _ in range(6):
            self.report(self.root())
        for name in ("code_summary", "change_reports"):
            self.assertEqual(len(self.invoke(name)), 5)

        def reject(_):
            raise Conflict("授权失效")

        for tool in make_tools(self.ws, self.project, reject):
            if tool.name in ("code_summary", "change_reports"):
                with self.assertRaises(Conflict):
                    tool.invoke({})
