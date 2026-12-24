"""Real browser and SQLite scheduler with simulated Ex-Web pages and offline model responses."""
import os
import unittest

from apps.api.app.personal import (agent_service, agent_store, cycle_events, cycle_service, cycle_store,
                                   delegate_acceptance)
from apps.api.app.personal.storage import new_id
from apps.api.personal_tests import test_delegate_flow, test_dialogue_clarifications as evidence
from apps.api.personal_tests import test_dialogue_clarified_browser as clarified, test_p19_dialogue as original

ENVIRONMENT = "Ex-Web 本地模拟站点 · 离线模型响应 · Playwright + Chromium"


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class ExWebLoop(unittest.TestCase):
    def setUp(self):
        self.f = test_delegate_flow.DelegationTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_chat_to_report_after_one_grant(self):
        f = self.f
        with original.site() as (url, chats):
            chat = agent_service.AgentService(f.ws).dispatch(new_id(), agent_store.Start(
                project="配送", message="请帮我全程测试以下需求。\n" + original.BRIEF), project=f.pid)
            with f.ws.transaction() as db:
                proposal = agent_store.detail(db, chat["id"])["messages"][1]["test_proposal"]
            self.assertFalse(f.service.run_next())
            link = dict(task_id=chat["id"], turn_id=chat["turn_id"])
            command = cycle_store.Delegate(**proposal, chat=link, url=url, environment=ENVIRONMENT,
                                           title="Ex-Web 对话与标题 · 新建周期", authorized=True,
                                           browser_authorized=True, allow_writes=True, prepare_sessions=True)
            request = (f.pid, command, new_id())
            f.id = f.service.dispatch(*request)["id"]
            self.assertEqual(f.read()["delegation"]["requirement"], original.BRIEF)
            self.complete(request, chats, resumed=False)
            with f.ws.transaction() as db:
                message = agent_store.detail(db, chat["id"])["messages"][1]
            self.assertEqual(message["test_proposal"]["cycle_id"], f.id)
            self.assertIn("通过 2/2", message["content"])

    def test_previous_design_stop(self):
        self.resume(original.BRIEF, blocked_count=3)

    def test_previous_design_stop_with_descriptive_prefix(self):
        # This spelling previously fell back to model analysis and planning on every retry.
        self.resume("需求：" + original.BRIEF, blocked_count=2)

    def resume(self, brief, *, blocked_count):
        f = self.f
        with clarified.site() as (url, chats):
            with f.ws.transaction(write=True) as db:
                db.execute("UPDATE designs SET requirement=? WHERE id='req'", (brief,))
            f.start(url=url, environment=ENVIRONMENT, allow_writes=True, prepare_sessions=True,
                    title=f"Ex-Web 对话与标题 · 恢复历史周期（{blocked_count} 项受限）")
            with f.ws.transaction(write=True) as db:
                evidence.snapshot(db, f)
                # Older persisted cycles predate the separate grant snapshot and decision log.
                old = cycle_store.get(db, f.pid, f.id)
                old.pop("_authorization", None)
                d = old["delegation"]
                d.pop("agent_actions", None)
                if blocked_count == 2:
                    # Also replay the later symptom where only AC-001 and AC-002 were present.
                    for field in ("acceptance", "criteria", "scenarios", "strategies"):
                        d[field] = d[field][:2]
                    old["_work"]["design_stop"] = "2 项受限"
                    fault = d["issue"]
                    d["issue"] = fault.replace("3 项受限", "2 项受限")
                    for row in old["runs"][-1]["plan"]["changes"]:
                        if row["reason"] == fault:
                            row["reason"] = d["issue"]
                    for row in old["history"]:
                        if row["text"] == fault:
                            row["text"] = d["issue"]
                    old.pop("_preparation_report", None)
                cycle_store.save(db, old)
            blocked = f.read()
            self.assertEqual(blocked["preparation_report"]["direct"], blocked_count)
            self.assertFalse(f.service.run_next())
            request = (f.pid, cycle_store.Action(revision=blocked["revision"], action="retry"), new_id(), f.id)
            f.service.dispatch(*request)
            queued = f.read()
            self.assertEqual(queued["runs"][0]["id"], blocked["runs"][0]["id"])
            self.assertNotEqual(queued["delegation"]["stage"], "analysis")
            self.assertEqual(queued["delegation"]["acceptance"], blocked["delegation"]["acceptance"])
            self.assertEqual(queued["delegation"]["decisions"], blocked["delegation"]["decisions"])
            self.assertFalse(chats)
            self.complete(request, chats, resumed=True)

    def complete(self, request, chats, *, resumed):
        f = self.f
        # A new worker must use the persisted scope and progress. Replaying a receipt
        # after completion must neither enqueue a new run nor send another message.
        with f.ws.transaction() as db:
            scope = cycle_store.get(db, f.pid, f.id)["_authorization"]
        f.service = cycle_service.CycleService(f.ws)
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(f.service.dispatch(*request)["id"], f.id)
        self.assertFalse(f.service.run_next())
        self.assertEqual(f.read()["revision"], detail["revision"])
        self.assertEqual(f.calls, ["review"])
        self.assertFalse(f.decision_calls)
        f.visit.assert_not_called()
        self.assertEqual(sorted(chats.values()), [
            [("false", "法国的首都是哪座城市？请只回答中文城市名")],
            [("true", "太阳系中最大的行星是哪一颗？请只回答中文名称")],
        ])
        grants = ("authorized", "browser_authorized", "allow_writes", "prepare_sessions")
        self.assertTrue(all(detail[k] for k in grants))
        d = detail["delegation"]
        self.assertEqual(d["answers"], evidence.ANSWERS if resumed else [])
        self.assertFalse(d["questions"])
        self.assertEqual(d["clarification_rounds"], 2 if resumed else 0)
        self.assertTrue(delegate_acceptance.valid(d))
        actions = d["agent_actions"]
        self.assertEqual([item["step"] for item in actions], list(range(1, len(actions) + 1)))
        self.assertTrue(all(item["action"] and item["reason"] for item in actions))
        names = [item["action"] for item in actions]
        self.assertEqual(names.count("需求分析"), 0 if resumed else 1)
        for action in ("覆盖复核", "执行用例", "生成报告"):
            self.assertEqual(names.count(action), 1)
        if resumed:
            self.assertFalse(detail["preparation_report"]["current"])
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=500)
            self.assertEqual(cycle_store.get(db, f.pid, f.id)["_authorization"], scope)
        started = [e["label"] for e in events if e["kind"] == "activity.started"]
        self.assertLessEqual(started.count("需求质量与风险评估"), 0 if resumed else 1)
        self.assertLessEqual(started.count("测试点设计与历史复用"), 1)
        self.assertEqual(sum(e["kind"] == "report.created" for e in events), 1)
        run, = detail["runs"]
        report = run["report"]
        self.assertTrue(report["eligible"])
        self.assertEqual((report["passed"], report["failed"], report["unverified"]), (2, 0, 0))
        self.assertFalse(detail["signature"])
        self.assertEqual([row["status"] for row in report["coverage"]], ["passed", "passed"])
        self.assertTrue(all(key not in report["markdown"] for key in chats))
        self.assertEqual(len(d["acceptance"]), 2)
        for card, result, reply in zip(d["acceptance"], run["results"], ["巴黎", "木星"], strict=True):
            expected = ["expect_reply", "expect_changed", "expect_topic" if resumed else "expect_text"]
            self.assertEqual([s["action"] for s in result["steps"] if s["action"].startswith("expect_")], expected)
            self.assertTrue(all(s["status"] == "passed" for s in result["steps"]))
            assertions = card["assertions"]
            self.assertEqual([a["type"] for a in assertions], expected)
            self.assertEqual(assertions[0]["value"], reply)
            for assertion in assertions:
                self.assertIn(assertion["id"], report["markdown"])
                refs = assertion["evidence"]
                self.assertTrue(refs and all(1 <= i <= len(card["evidence"]) for i in refs))
            if resumed:
                sources = {card["evidence"][n - 1]["source"] for n in assertions[-1]["evidence"]}
                self.assertIn("第 2 次补充", sources)
