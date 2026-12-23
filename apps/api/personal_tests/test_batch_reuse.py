"""Batch-local case ownership, independent approval, execution and result attribution."""
import unittest
from unittest.mock import patch

from apps.api.app.personal import (agent_cases, cycle_batches, cycle_store, cycle_ui, delegate_batch,
                                    delegate_explore, skill_registry)
from apps.api.app.personal.storage import new_id
from apps.api.personal_tests import (test_delegate_flow as fixture, test_delegate_ui as ui,
                                      test_p11_exploration as explore)


FIRST = '点击“创建账号”链接，页面显示“创建 Nasus 账号”。'
SECOND = '点击“使用邮箱创建账号”链接，页面显示“质量负责人账号”。'


class BatchReuseTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def start(self, *texts, **options):
        f = self.f
        requirements = []
        with f.ws.transaction(write=True) as db:
            for title in texts:
                design = new_id()
                db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES(?,?,'draft',?)",
                           (design, f.pid, title))
                requirements.append(dict(design_id=design, design_revision=1))
        cmd = cycle_batches.Batch(url="http://127.0.0.1:8181/login", requirements=requirements,
                                  authorized=True, browser_authorized=True, **options)
        self.batch = f.service.dispatch(f.pid, cmd, new_id())["id"]

    def run_next(self, status="awaiting_signoff"):
        f = self.f
        self.assertTrue(f.service.run_next())
        with f.ws.transaction() as db:
            ids = [r[0] for r in db.execute("""SELECT id FROM test_cycles WHERE project_id=?
                    AND json_extract(data,'$.batch_id')=? AND status<>'queued' ORDER BY rowid""", (f.pid, self.batch))]
            child = cycle_store.detail(db, f.pid, ids[-1])
        self.assertEqual(child["status"], status, child["delegation"])
        return child

    def test_one_shared_login_check_preserves_the_other_actions_and_reports(self):
        f = self.f
        browser = self.enterContext(patch("apps.api.app.personal.cycle_ui_runner.execute", side_effect=self.execute))
        self.start(FIRST + "\n" + SECOND, FIRST + "\n" + ui.SOURCE)
        a, b = self.run_next(), self.run_next()
        self.assertEqual(f.calls, ["review", "review"])
        self.assertEqual(browser.call_count, 4)
        self.assertEqual(a["build_source"], "unknown")
        self.assertEqual(a["build"], b["build"])
        self.assertEqual(a["cases"][0]["case_id"], b["cases"][0]["case_id"])
        self.assertEqual(a["id"], b["cases"][0]["batch_source_cycle_id"])
        self.assertNotIn("batch_source_cycle_id", b["cases"][1])
        self.assertEqual([s["action"] for s in b["cases"][1]["steps"]], ["open", "click", "fill", "expect_value"])
        self.assertEqual(b["delegation"]["batch_reused"], 1)
        self.assertEqual(b["delegation"]["generated"], 1)
        self.assertEqual(a["runs"][0]["report"]["passed"], 2)
        self.assertEqual(b["runs"][0]["report"]["passed"], 2)
        self.assertNotEqual(a["runs"][0]["report"]["id"], b["runs"][0]["report"]["id"])
        self.assertIn(a["id"], b["runs"][0]["report"]["markdown"])
        with f.ws.transaction() as db:
            self.assertEqual(len(list(cycle_store.candidates(db, f.pid))), 3)
            self.assertEqual(cycle_batches.detail(db, f.pid, self.batch)["reused"], 1)

    @staticmethod
    def execute(origin, case, progress, **kwargs):
        steps = []
        for i, step in enumerate(case["steps"], 1):
            result = dict(index=i, status="passed", method="UI", path=cycle_ui.logical_path(step),
                          source_step=step["source_step"], expected="可观察结果", actual="通过",
                          action=step["action"], duration_ms=1)
            steps.append(result)
            progress(result)
        return dict(case_id=case["case_id"], steps=steps, status="passed", summary="通过", duration_ms=len(steps))

    def test_same_get_design_never_shares_a_verdict_or_issue(self):
        f = self.f
        f.visit.side_effect = [("failed", "首次失败"), ("passed", "再次执行通过"), ("passed", "第三次通过")]
        self.start(*([fixture.SOURCE] * 3))
        first = self.run_next("waiting_fix")
        second, third = self.run_next(), self.run_next()
        self.assertEqual(f.calls.count("generation"), 1)
        self.assertEqual(f.calls.count("review"), 3)
        self.assertEqual(f.visit.call_count, 3)
        self.assertEqual(len(first["issues"]), 1)
        for child in (second, third):
            self.assertEqual(child["cases"][0]["batch_source_cycle_id"], first["id"])
            self.assertEqual(child["cases"][0]["case_id"], first["cases"][0]["case_id"])
            self.assertEqual(child["runs"][0]["report"]["passed"], 1)
            self.assertFalse(child["issues"])

    def test_same_click_with_changed_assertion_cannot_reuse(self):
        self.enterContext(patch("apps.api.app.personal.cycle_ui_runner.execute", side_effect=self.execute))
        self.start(FIRST + "\n" + SECOND, FIRST.replace("创建 Nasus 账号", "用户注册") + "\n" + ui.SOURCE)
        a, b = self.run_next(), self.run_next()
        self.assertNotEqual(a["cases"][0]["case_id"], b["cases"][0]["case_id"])
        self.assertEqual(b["delegation"]["reused"], 0)
        self.assertEqual(b["cases"][0]["steps"][-1]["value"], "用户注册")

    def test_matching_discovered_links_require_fresh_inspection_in_each_cycle(self):
        browser = self.enterContext(patch("apps.api.app.personal.cycle_ui_runner.execute", side_effect=self.execute))
        inspect = self.enterContext(patch.object(delegate_explore, "inspect", return_value=explore.LINKS))
        self.start(explore.GOAL, "测试首页的注册链接是否可达")
        a, b = self.run_next(), self.run_next()
        self.assertEqual(inspect.call_count, 2)
        self.assertEqual(browser.call_count, 4)
        self.assertEqual([c["batch_source_cycle_id"] for c in b["cases"]], [a["id"]] * 2)
        self.assertEqual(b["runs"][0]["report"]["passed"], 2)

    def test_history_search_disabled_skips_sibling_lookup(self):
        with self.f.ws.transaction(write=True) as db:
            version = skill_registry.snapshot(db, self.f.pid)["history-search"]
            skill_registry.configure(db, self.f.pid, "history-search", enabled=False, version=version)
        self.start(fixture.SOURCE, fixture.SOURCE)
        a, b = self.run_next(), self.run_next()
        self.assertNotEqual(a["cases"][0]["case_id"], b["cases"][0]["case_id"])
        self.assertEqual(self.f.calls.count("generation"), 2)
        self.assertEqual(b["delegation"]["reused"], 0)

    def test_stale_sibling_is_ignored_without_stalling_the_second_cycle(self):
        self.start(fixture.SOURCE, fixture.SOURCE)
        a = self.run_next()
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id=?", (a["delegation"]["design_id"],))
        b = self.run_next()
        self.assertNotEqual(a["cases"][0]["case_id"], b["cases"][0]["case_id"])
        self.assertEqual(b["delegation"]["reused"], 0)

    def test_signed_report_does_not_freeze_the_original_requirement_for_reuse(self):
        f = self.f
        self.start(fixture.SOURCE, fixture.SOURCE)
        first = self.run_next()
        f.id = first["id"]
        f.action("sign", report_id=first["runs"][0]["report"]["id"], name="测试", note="核对通过")
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id=?", (first["delegation"]["design_id"],))
        second = self.run_next()
        self.assertEqual(f.read()["status"], "released")
        self.assertEqual(second["delegation"]["batch_reused"], 0)
        self.assertEqual(f.calls.count("generation"), 2)

    def test_approval_change_during_second_review_uses_its_own_validated_draft(self):
        f = self.f
        self.start(fixture.SOURCE, fixture.SOURCE)
        case = self.run_next()["cases"][0]

        def supersede(phase, inputs, reply):
            if phase == "review":
                with f.ws.transaction(write=True) as db:
                    agent_cases.adopt(db, f.pid, case["case_id"], case["revision"],
                                      dict(case["content"], title="新的已确认版本"))

        f.hook = supersede
        b = self.run_next()
        self.assertNotEqual(case["case_id"], b["cases"][0]["case_id"])
        self.assertEqual(b["delegation"]["batch_reused"], 0)
        self.assertEqual(b["delegation"]["generated"], 1)
        self.assertEqual(f.calls.count("generation"), 1)

    def test_different_context_or_write_permission_cannot_share(self):
        self.start(fixture.SOURCE, fixture.SOURCE)
        self.run_next()
        with self.f.ws.transaction() as db:
            child_id = db.execute("SELECT id FROM test_cycles WHERE status='queued'").fetchone()[0]
            child = cycle_store.get(db, self.f.pid, child_id)
            for key, value in (("origin", "https://other.example"), ("entry_path", "/other"),
                               ("batch_id", "other"), ("build", "different"), ("allow_writes", True),
                               ("login_required", True), ("project_id", self.f.other)):
                with self.subTest(key=key):
                    self.assertFalse(delegate_batch._candidates(db, child | {key: value}, {fixture.SOURCE}))
