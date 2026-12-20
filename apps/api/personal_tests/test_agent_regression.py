"""Offline regression comparisons against disposable local repositories."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from dulwich import porcelain

from apps.api.app.personal import agent_regression, code_index, impact, provider
from apps.api.app.personal.agent_regression import ChangeConfirmation, compare, current
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, encode, insert_case, new_id, project_id

ACTOR = b"Offline <offline@example.invalid>"
ORIGINAL = "def checkout(amount):\n    return 'pending'\n"
UPDATED = "def checkout(amount):\n    return 'declined'\n"


def sample(title, action="打开页面", expected="页面可见"):
    return Case(title=title, precondition="", steps=[{"action": action, "expected": expected}])


class AgentRegressionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ws = Workspace(self.home / "workspace")
        self.root = self.home / "local-repo"
        self.root.mkdir()
        self.file = self.root / "payment.py"
        self.file.write_text(ORIGINAL)
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "订单")
            self.other = project_id(db, "其他")
        self.task = {"project_id": self.project, "id": new_id(), "turn_id": new_id()}
        for method in ("request", "read_key"):
            mock = self.enterContext(patch.object(provider, method, side_effect=AssertionError(method)))
            self.addCleanup(mock.assert_not_called)

    def bind(self, directory, project):
        rid = new_id()
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions) VALUES(?,?,?,?,'')""",
                       (rid, project, str(directory), code_index.identity(directory)))
        self.snapshot(rid)
        return rid

    def snapshot(self, rid):
        with self.ws.transaction() as db:
            root = code_index.active(db, rid)
        code_index.refresh(self.ws, root)
        with self.ws.transaction() as db:
            return code_index.active(db, rid)["current_id"]

    def git(self):
        self.repo = self.enterContext(closing(porcelain.init(self.root)))
        self.base = self.commit()
        self.rid = self.bind(self.root, self.project)

    def commit(self):
        porcelain.add(self.repo, paths=[self.file])
        return porcelain.commit(self.repo, message=b"offline", author=ACTOR, committer=ACTOR,
                                sign=False, no_verify=True).decode()

    def case(self, content, *, path=None, project=None, status="ready"):
        did, point = new_id(), new_id()
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO designs(id,project_id,requirement,status,mode)
                          VALUES(?,?,'导入记录',?,'imported')""", (did, project or self.project, status))
            db.execute("INSERT INTO points VALUES(?,?,NULL,'历史用例','[]')", (point, did))
            cid = insert_case(db, point, content, number="test-" + point[:6])
            if path:
                db.execute("INSERT INTO code_links VALUES(?,?,1,?)", (self.rid, cid, path))
        return did, cid

    def compare(self, previous=None, acknowledged=False, **options):
        return compare(self.ws, self.task, options, previous, acknowledged=acknowledged)

    def reports(self):
        with self.ws.transaction() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT body FROM code_reports ORDER BY rowid")]

    def test_unbound_steps_expectations_links_and_revisions(self):
        self.git()
        shop = self.root / "shop.py"
        shop.write_text("from payment import checkout\ncheckout(1)\n")
        porcelain.add(self.repo, paths=[shop])
        self.commit()
        self.file.write_text(UPDATED)
        content = sample("历史场景", "调用 checkout", "返回 declined")
        did, must = self.case(content)
        _, linked = self.case(sample("文件关联"), path="payment.py")
        _, dep = self.case(sample("下游关联"), path="shop.py")
        _, weak = self.case(sample("checkout declined payment"))
        self.case(content, project=self.other)
        self.case(content, status="queued")
        self.case(sample("无关"))
        first = self.compare()
        self.assertEqual([(c["priority"], c["case_id"]) for c in first["recommendations"][:1]], [("must", must)])
        self.assertEqual({i["case_id"]: i["priority"] for i in first["recommendations"]},
                         {must: "must", linked: "should", dep: "should", weak: "verify"})
        self.assertIn("第 1 步", first["recommendations"][0]["reason"])
        self.assertEqual(first["recommendations"][0]["paths"], ["payment.py"])
        self.assertEqual(first["gaps"], ["payment.py"])
        self.assertFalse(first["recommendations"][0]["confirmed"])
        self.ws.edit_case(did, must, 1, sample("无关"), True)
        self.assertFalse(current(self.ws, self.task, {}, first))
        with patch.object(impact, "build", side_effect=AssertionError("immutable report")):
            refreshed = self.compare(first)
            reused = self.compare(first, report_id=first["report_id"])
        self.assertEqual(refreshed["report_id"], first["report_id"])
        self.assertEqual(reused["recommendations"], refreshed["recommendations"])
        self.assertNotIn(must, [c["case_id"] for c in reused["recommendations"]])
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 7)

    def test_incremental_scores_match_a_full_rerank_and_drop_reverted_changes(self):
        self.git()
        self.file.write_text(UPDATED)
        self.case(sample("场景一", "执行 checkout", "显示 declined"))
        self.case(sample("场景二", "编辑文章标题", "获取新地址"))
        first = self.compare()
        self.assertEqual(len(first["recommendations"]), 1)
        (self.root / "edit.py").write_text("def update_article(title):\n    slug = slugify(title)\n")
        with patch.object(agent_regression, "_score", wraps=agent_regression._score) as score:
            second = self.compare(first)
        self.assertEqual(score.call_count, 1)
        self.assertEqual([c["priority"] for c in second["recommendations"]], ["must", "must"])
        self.assertEqual(self.compare(report_id=second["report_id"])["recommendations"], second["recommendations"])
        self.file.write_text(ORIGINAL)
        third = self.compare(second)
        self.assertEqual([c["title"] for c in third["recommendations"]], ["场景二"])
        self.assertNotIn("payment.py", third["scores"])

    def test_only_completed_reports_and_latest_links(self):
        self.git()
        self.file.write_text(UPDATED)
        did, cid = self.case(sample("关联"), path="payment.py")
        first = self.compare()
        self.ws.edit_case(did, cid, 1, sample("已修改"), True)
        refreshed = self.compare(first)
        item = refreshed["recommendations"][0]
        self.assertEqual((item["revision"], item["confirmed"], item["priority"]), (2, True, "verify"))
        self.assertEqual(refreshed["gaps"], ["payment.py"])
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE code_reports SET state='failed'")
        self.assertFalse(current(self.ws, self.task, {}, refreshed))
        with self.assertRaises(Conflict):
            self.compare(report_id=refreshed["report_id"])

    def test_draft_head_does_not_displace_an_approval_or_invalidate_its_scores(self):
        self.git()
        self.file.write_text(UPDATED)
        approved = sample("已确认场景", "调用 checkout", "返回 declined")
        did, cid = self.case(sample("原始导入"))
        self.ws.edit_case(did, cid, 1, approved, True)
        first = self.compare()
        self.ws.edit_case(did, cid, 2, sample("未采纳 checkout 修改"), False)
        self.assertEqual(first["gaps"], [])
        self.assertEqual(first["recommendations"][0]["evidence_paths"], ["payment.py"])
        self.assertTrue(current(self.ws, self.task, {}, first))
        self.task["turn_id"] = new_id()
        for result in (self.compare(), self.compare(report_id=first["report_id"]), self.compare(first)):
            self.assertEqual(len(result["recommendations"]), 1)
            item = result["recommendations"][0]
            self.assertEqual((item["case_id"], item["revision"], item["title"], item["confirmed"], item["priority"]),
                             (cid, 2, approved.title, True, "must"))
        for report in self.reports():
            self.assertEqual(report["recommendations"][0]["revision"], 2)
            self.assertNotIn("未采纳", encode(report))
        self.ws.edit_case(did, cid, 3, sample("新确认场景"), True)
        self.assertFalse(current(self.ws, self.task, {}, first))
        self.assertEqual(self.compare(first)["recommendations"], [])

    def test_never_confirmed_case_uses_latest_draft(self):
        self.git()
        self.file.write_text(UPDATED)
        did, cid = self.case(sample("初始版本"))
        first = self.compare()
        self.assertEqual(first["recommendations"], [])
        self.ws.edit_case(did, cid, 1, sample("修订草稿", "调用 checkout", "返回 declined"), False)
        self.assertFalse(current(self.ws, self.task, {}, first))
        item = self.compare(first)["recommendations"][0]
        self.assertEqual((item["case_id"], item["revision"], item["confirmed"]), (cid, 2, False))

    def test_workspace_layers_replay_and_incremental_refresh(self):
        self.git()
        self.file.write_text(UPDATED)
        porcelain.add(self.repo, paths=[self.file])
        self.file.write_text(ORIGINAL)
        first = self.compare()
        self.assertFalse(first["gaps"])
        self.assertTrue(current(self.ws, self.task, {}, first))
        with patch.object(impact, "build", side_effect=AssertionError("replay")):
            self.assertEqual(self.compare(), first)
        self.assertEqual(len(self.reports()), 1)
        layers = self.reports()[0]["meta"]["layers"]
        self.assertEqual(layers["staged"], ["payment.py"])
        self.assertEqual(layers["unstaged"], ["payment.py"])
        porcelain.add(self.repo, paths=[self.file])
        self.assertFalse(current(self.ws, self.task, {}, first))
        self.task["turn_id"] = new_id()
        self.file.write_text(UPDATED)
        extra = self.root / "extra.py"
        extra.write_text("flag = True\n")
        second = self.compare(first)
        self.assertEqual(second["delta"], {"added": 2, "removed": 0, "updated": 0})
        self.assertEqual(second["gaps"], ["extra.py", "payment.py"])
        self.assertTrue(current(self.ws, self.task, {}, second))
        self.file.write_text("def checkout(amount):\n    return 'approved'\n")
        extra.unlink()
        self.assertFalse(current(self.ws, self.task, {}, second))
        third = self.compare(second)
        self.assertEqual(third["delta"], {"added": 0, "removed": 1, "updated": 1})
        self.assertEqual(third["gaps"], ["payment.py"])
        self.assertEqual(len(self.reports()), 3)

    def test_merge_base_direct_and_commit_endpoints(self):
        self.git()
        self.file.write_text(UPDATED)
        feature = self.commit()
        self.repo.refs[b"refs/heads/feature"] = feature.encode()
        self.repo.refs[b"HEAD"] = self.base.encode()
        self.file.write_text("def checkout(amount):\n    return 'confirmed'\n")
        main = self.commit()
        options = {"kind": "branch", "base": "HEAD", "target": "feature"}
        merged = self.compare(**options)
        self.assertTrue(current(self.ws, self.task, options, merged))
        self.compare(**options, direct=True)
        self.compare(kind="commit", base=feature, target=main)
        self.assertEqual([(body["meta"]["start"], body["meta"]["end"]) for body in self.reports()],
                         [(self.base, feature), (main, feature), (feature, main)])
        self.assertEqual(self.repo.head().decode(), main)
        self.assertIn("confirmed", self.file.read_text())

    def test_branch_switch_fast_forward_and_rewrite(self):
        self.git()
        first = self.compare()
        self.repo.refs[b"refs/heads/other"] = self.base.encode()
        self.repo.refs.set_symbolic_ref(b"HEAD", b"refs/heads/other")
        self.assertFalse(current(self.ws, self.task, {}, first))
        with self.assertRaises(ChangeConfirmation):
            self.compare(first)
        self.assertEqual(len(self.reports()), 1)
        other = self.compare(first, acknowledged=True)
        self.file.write_text(UPDATED)
        self.commit()
        advanced = self.compare(other)
        self.assertNotEqual(other["version"], advanced["version"])
        self.repo.refs[b"HEAD"] = self.base.encode()
        with self.assertRaises(ChangeConfirmation):
            self.compare(advanced)

    def test_snapshot_and_report_scope(self):
        rid = self.bind(self.root, self.project)
        base = self.snapshot(rid)
        self.file.write_text(UPDATED)
        target = self.snapshot(rid)
        options = {"kind": "snapshot", "base": base, "target": target}
        result = self.compare(**options)
        self.assertEqual(result["gaps"], ["payment.py"])
        other = self.bind(self.root, self.other)
        with self.assertRaises(Conflict):
            self.compare(kind="snapshot", base=base, target=self.snapshot(other))
        with self.assertRaises(Conflict):
            self.compare(root_id=other, **options)
        self.assertTrue(current(self.ws, self.task, options, result))
        with self.assertRaises(Conflict):
            compare(self.ws, {**self.task, "project_id": self.other}, {"report_id": result["report_id"]}, None)
        second = self.home / "second"
        second.mkdir()
        other_root = self.bind(second, self.project)
        with self.assertRaises(Conflict):
            self.compare(**options)
        with self.assertRaises(Conflict):
            self.compare(root_id=other_root, report_id=result["report_id"])
        reused = self.compare(report_id=result["report_id"])
        self.assertEqual(reused["report_id"], result["report_id"])
        self.assertEqual(len(self.reports()), 1)
        (self.root / ".gitignore").write_text("payment.py\n")
        self.assertFalse(current(self.ws, self.task, {"report_id": result["report_id"]}, reused))
        with self.assertRaises(Conflict):
            self.compare(report_id=result["report_id"])

    def test_revoked_during_build_and_invalid_identity(self):
        self.git()
        build = impact.build

        def revoke(*args):
            body = build(*args)
            with self.ws.transaction(write=True) as db:
                db.execute("UPDATE code_roots SET active=0")
            return body

        with patch.object(impact, "build", revoke), self.assertRaises(Conflict):
            self.compare()
        self.assertEqual(self.reports(), [])
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE code_roots SET active=1,identity='wrong'")
        with patch.object(impact, "build") as mock, self.assertRaises(Conflict):
            self.compare()
        mock.assert_not_called()

    def test_major_change_and_model_evidence_bounds(self):
        self.git()
        first = self.compare()
        for i in range(15):
            (self.root / f"local_{i}.py").write_text(
                f"def payment_{i}():\n    return '/Users/private/hidden'\n")
        with self.assertRaises(ChangeConfirmation) as caught:
            self.compare(first)
        self.assertNotIn(str(self.root), str(caught.exception))
        self.assertEqual(len(self.reports()), 1)
        result = self.compare(first, acknowledged=True)
        self.assertEqual(len(result["gaps"]), 15)
        self.assertTrue(result["evidence"]["truncated"])
        evidence = encode(result["evidence"])
        self.assertLess(len(evidence), 4096)
        for private in (str(self.root), "local_", ".py", "private", "hidden", "return"):
            self.assertNotIn(private, evidence)
