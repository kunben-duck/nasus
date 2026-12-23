"""Offline project, authorization, version and human release invariants."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
import unittest

from apps.api.app.personal import cycle_quality, cycle_store as store
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, insert_case, project_id


def sample(title):
    return Case(title=title, precondition="已进入文章页", steps=[{"action": "查看", "expected": "有标题"}])


class CycleStoreTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        self.ids = {}
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "文章")
            self.other = project_id(db, "订单")
            for name, pid in (("base", self.project), ("extra", self.project), ("other", self.other)):
                db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES(?,?,'查看标题','ready')",
                           (name, pid))
                db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,'标题','[]')", (name, name))
                self.ids[name] = insert_case(db, name, sample("初稿"), number="TC-" + name)
            self.draft = insert_case(db, "base", sample("未确认"))
        for name, cid in self.ids.items():
            self.ws.edit_case(name, cid, 1, sample("已审 " + name), True)

    def binding(self, name="base", method="GET", **changes):
        return dict(case_id=self.ids[name], revision=2, design_revision=2,
                    steps=[dict(method=method, path="/article", status=200, field="extra", expected=None)]) | changes

    def start(self, **changes):
        return store.Start.model_validate(dict(
            title="核对文章", environment="QA", build="b1", origin="https://qa.example.org/",
            auto_regress=False, auto_bug=True, allow_writes=False, parallel_review=False,
            authorized=True, cases=[self.binding()]) | changes)

    def create(self, **changes):
        with self.ws.transaction(write=True) as db:
            cycle = store.new(db, self.project, self.start(**changes))
            store.save(db, cycle)
            return cycle

    def act(self, cycle, action, **changes):
        command = store.Action.model_validate(dict(action=action, revision=cycle["revision"]) | changes)
        with self.ws.transaction(write=True) as db:
            store.act(db, cycle, command)
            store.save(db, cycle)

    def finish(self, cycle, status="passed"):
        run = cycle["runs"][-1]
        run.update(started_at=store.now(), finished_at=store.now())
        for case in cycle["cases"]:
            step = case["steps"][0]
            evidence = dict(index=1, method=step["method"], path=step["path"],
                            status=status, expected="HTTP 200", actual=status, duration_ms=10)
            run["results"].append(dict(case_id=case["case_id"], status=status, steps=[evidence],
                                       duration_ms=10, summary=status))
        cycle_quality.reconcile(cycle, run, store.now())
        run["report"] = cycle_quality.make_report(cycle, run)
        cycle["status"] = store.outcome(cycle)
        with self.ws.transaction(write=True) as db:
            store.save(db, cycle)
        return run["report"]["id"]

    def test_migration_from_v8_keeps_approved_cases_and_one_verified_backup(self):
        with self.ws.transaction(write=True) as db:
            db.executescript("""DROP TABLE cycle_output;
                                DROP TABLE cycle_receipts;
                                DROP TABLE test_cycles;
                                PRAGMA user_version=8;""")
        for _ in range(2):
            with Workspace(self.home).transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
                self.assertEqual(len(list(store.candidates(db, self.project))), 2)
                self.assertEqual(store.summaries(db, self.project), [])
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        backup, = self.home.glob("before-v9-*.sqlite3")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 8)
            self.assertEqual(db.execute("SELECT count(*) FROM revisions WHERE confirmed=1").fetchone()[0], 3)

    def test_authorization_project_and_binding_fail_before_queue(self):
        for changes in (
            dict(authorized=False), dict(parallel_review=True), dict(auto_regress=True),
            dict(build_path="/version", build_field=""), dict(origin="https://qa.example.org/unknown"),
            dict(cases=[self.binding("other")]), dict(cases=[self.binding(case_id=self.draft, revision=1)]),
            dict(cases=[self.binding(), self.binding()]), dict(cases=[self.binding(revision=1)]),
            dict(cases=[self.binding(design_revision=1)]),
            *(dict(cases=[self.binding(method=m)]) for m in ("POST", "PATCH", "PUT", "DELETE")),
        ):
            with self.subTest(changes=changes), self.assertRaises(Conflict):
                self.create(**changes)
        with self.ws.transaction() as db:
            self.assertEqual(store.summaries(db, self.project), [])
        cycle = self.create(allow_writes=True, cases=[self.binding(method="POST")])
        self.assertEqual(cycle["cases"][0]["steps"][0]["method"], "POST")

    def test_only_latest_approval_is_bound_and_command_key_is_scoped(self):
        self.ws.edit_case("base", self.ids["base"], 2, sample("新草稿"), False)
        command = self.start(cases=[self.binding(design_revision=3)])
        with self.ws.transaction(write=True) as db:
            cycle = store.new(db, self.project, command)
            store.save(db, cycle)
            key = "create-cycle"
            digest = store.fingerprint(self.project, None, command)
            db.execute("INSERT INTO cycle_receipts VALUES(?,?,?)", (key, digest, cycle["id"]))
            self.assertEqual(store.replay(db, key, digest), cycle["id"])
            with self.assertRaises(Conflict):
                store.replay(db, key, store.fingerprint(self.other, None, command))
            self.assertEqual(store.summaries(db, self.other), [])
            with self.assertRaises(Conflict):
                store.detail(db, self.other, cycle["id"])
            current = store.detail(db, self.project, cycle["id"])
            self.assertFalse(any(k.startswith("_") for k in current))
            bound, = current["cases"]
            self.assertEqual((bound["revision"], bound["design_revision"]), (2, 3))
            self.assertEqual(bound["content"]["title"], "已审 base")
            self.assertIsNone(bound["steps"][0]["expected"])

    def test_new_approval_is_stale_and_never_replaces_the_snapshot(self):
        cycle = self.create()
        report = self.finish(cycle)
        self.ws.edit_case("base", self.ids["base"], 2, sample("重新核对"), True)
        with self.ws.transaction() as db:
            view = store.detail(db, self.project, cycle["id"])
            self.assertEqual(view["status"], "stale")
            self.assertTrue(view["stale_reason"])
            self.assertEqual(view["cases"][0]["content"]["title"], "已审 base")
        with self.assertRaises(Conflict):
            self.act(cycle, "sign", report_id=report, name="审批人", note="同意")
        with self.assertRaises(Conflict):
            self.act(cycle, "regress", build="b2")

    def test_change_to_original_requirement_invalidates_same_numbered_snapshot(self):
        cycle = self.create()
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement='已替换原文' WHERE id='base'")
            self.assertTrue(store.stale(db, cycle))

    def test_release_requires_current_eligible_evidence_and_named_human(self):
        cycle = self.create()
        rid = self.finish(cycle)
        self.assertEqual(cycle["status"], "awaiting_signoff")
        sign = dict(report_id=rid, name="评审人", note="已核对")
        for changes in (dict(revision=1), dict(report_id="older"), dict(name=" "), dict(note="")):
            with self.subTest(changes=changes), self.assertRaises(Conflict):
                self.act(cycle, "sign", **(sign | changes))
        # The prior frozen flag cannot replace valid current evidence.
        broken = deepcopy(cycle)
        broken["runs"][-1]["results"].clear()
        with self.assertRaises(Conflict):
            self.act(broken, "sign", **sign)
        self.act(cycle, "sign", **sign)
        self.assertEqual(cycle["status"], "released")
        self.assertEqual(cycle["signature"]["report_id"], rid)
        self.assertEqual(cycle["signature"]["run_id"], cycle["runs"][-1]["id"])
        self.assertEqual(cycle["signature"]["build"], "b1")
        self.ws.edit_case("base", self.ids["base"], 2, sample("下一版"), True)
        with self.ws.transaction() as db:
            self.assertEqual(store.detail(db, self.project, cycle["id"])["status"], "released")
        with self.assertRaises(Conflict):
            self.act(cycle, "regress", build="b2")

    def test_return_and_supplement_cannot_broaden_write_permissions_or_reuse_report(self):
        cycle = self.create()
        previous = self.finish(cycle)
        self.act(cycle, "return", report_id=previous, note="补充第二组场景")
        self.assertEqual(cycle["status"], "returned")
        for extra in (self.binding("other"), self.binding(), self.binding("extra", "POST")):
            with self.assertRaises(Conflict):
                self.act(cycle, "supplement", cases=[extra], note="增补")
        self.act(cycle, "supplement", cases=[self.binding("extra")], note="增加独立场景")
        original, added = cycle["runs"]
        self.assertEqual(original["case_ids"], [self.ids["base"]])
        self.assertEqual(added["kind"], "supplement")
        self.assertEqual(len(added["case_ids"]), 2)
        current = self.finish(cycle)
        self.assertNotEqual(previous, current)
        self.assertEqual(original["report"]["total"], 1)
        with self.assertRaises(Conflict):
            self.act(cycle, "sign", report_id=previous, name="审批人", note="旧报告")

    def test_manual_issue_gate_pauses_watch_and_prioritizes_failed_case_on_new_build(self):
        cycle = self.create(auto_bug=False, auto_regress=True, build_path="/version")
        self.finish(cycle, "failed")
        self.assertEqual(cycle["status"], "awaiting_issue")
        issue = cycle["issues"][0]["id"]
        self.act(cycle, "file", issue_id=issue)
        self.act(cycle, "assign", issue_id=issue, owner="小李")
        self.act(cycle, "fixed", issue_id=issue)
        self.assertEqual(cycle["status"], "waiting_fix")

        def scheduled():
            with self.ws.transaction() as db:
                return db.execute("SELECT next_check FROM test_cycles WHERE id=?", (cycle["id"],)).fetchone()[0]

        self.assertIsNotNone(scheduled())
        self.act(cycle, "pause")
        self.assertIsNone(scheduled())
        self.act(cycle, "resume")
        self.assertIsNotNone(scheduled())
        with self.assertRaises(Conflict):
            self.act(cycle, "regress", build="b1")
        self.act(cycle, "regress", build="b2")
        self.assertEqual(cycle["runs"][-1]["priority"], [self.ids["base"]])
        self.assertIsNone(scheduled())
        self.finish(cycle)
        self.assertEqual(cycle["issues"][0]["state"], "closed")
        self.assertEqual(cycle["status"], "awaiting_signoff")

    def test_blocked_requires_explicit_retry_without_overwriting_evidence(self):
        cycle = self.create()
        report = self.finish(cycle, "unverified")
        self.assertEqual(cycle["status"], "blocked")
        self.assertFalse(cycle["issues"])
        with self.assertRaises(Conflict):
            self.act(cycle, "resume")
        self.act(cycle, "retry")
        self.assertEqual(cycle["runs"][0]["report"]["id"], report)
        self.assertEqual(cycle["runs"][-1]["kind"], "retry")
        self.assertEqual(cycle["runs"][-1]["results"], [])
