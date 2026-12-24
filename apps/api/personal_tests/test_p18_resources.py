"""Check the isolation boundary with the 22-condition dialogue example and real planner."""
from collections import Counter
from copy import deepcopy
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_business, cycle_events, cycle_intent, cycle_ui_runner,
                                   delegate_dependencies as graph, delegate_environment as env)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14 as strategy
from apps.api.personal_tests.test_p16_isolation import authorized, CHAT, UPLOAD, GAP, GET, FORM


def prepared(*rules, header=""):
    return dict(authorized(*rules, header=header), prepare_sessions=True)


def isolate(cycle, *keys):
    return graph.select(cycle, [dict(criteria=[key], implementation=True, reason="缺少独立验证服务",
                                    question=key + " · 暂时无法验证") for key in keys], derive=True)


def turn(i):
    return CHAT.replace("回款计划", f"第{i}季度回款")


class Resources(unittest.TestCase):
    def test_twenty_two_conditions_one_gap_twenty_one_provisioned_instances(self):
        rules = [turn(i) for i in range(21)] + [UPLOAD]
        cycle = prepared(*rules)
        rows = isolate(cycle, "AC-022")
        self.assertEqual([r["source"] for r in rows], rules[:-1])
        scenes = cycle["delegation"]["scenarios"]
        self.assertEqual([s["environment"]["instance"] for s in scenes[:-1]], [s["id"] for s in scenes[:-1]])
        self.assertEqual(env.impacts(scenes)[0]["roots"], ["AC-022"])
        self.assertEqual(env.impacts(scenes)[0]["affected"], [])
        for option in ("prepare_sessions", "allow_writes", "authorized", "browser_authorized"):
            cycle = prepared(*rules)
            cycle[option] = False
            self.assertFalse(isolate(cycle, "AC-022"))
            self.assertFalse(any(s.get("environment") for s in cycle["delegation"]["scenarios"]))

    def test_setup_does_not_merge_same_named_files_using_distinct_business_instances(self):
        empty = '会话不存在，仅上传“预算.v2.xlsx”，会话标题显示“预算.v2”。'
        item = prepared(UPLOAD, empty, GAP)
        self.assertEqual(len(isolate(item, "AC-003")), 2)
        first, second, _ = item["delegation"]["scenarios"]
        self.assertEqual(first["environment"], {"instance": "AC-001", "mode": "existing"})
        self.assertEqual(second["environment"], {"instance": "AC-002", "mode": "fresh"})

    def test_only_downstream_conditions_are_deferred_after_local_failure(self):
        item = prepared(turn(1), turn(2), turn(3), turn(4), header="AC-002 依赖 AC-001\nAC-003 依赖 AC-002")
        self.assertEqual([r["source"] for r in isolate(item, "AC-002")], [turn(1), turn(4)])
        scenes = item["delegation"]["scenarios"]
        self.assertEqual([s["status"] for s in scenes], ["ready", "blocked", "dependent", "ready"])
        cause, = env.impacts(scenes)
        self.assertEqual((cause["roots"], cause["affected"]), (["AC-002"], ["AC-003"]))

    def test_partial_graph_inherits_only_the_matching_predecessor_including_reverse_order(self):
        item = prepared(turn(1), turn(2), turn(3), GAP, header="AC-001 依赖 AC-003\nAC-002 依赖 AC-001")
        self.assertEqual(len(isolate(item, "AC-004")), 3)
        a, b, c, _ = item["delegation"]["scenarios"]
        self.assertEqual(a["environment"], b["environment"])
        self.assertEqual(a["environment"], dict(instance=c["id"], mode="continue"))
        self.assertEqual(c["environment"]["mode"], "fresh")
        item = prepared(turn(1), turn(2), turn(3), GET, header="AC-003 依赖 AC-001\nAC-003 依赖 AC-002")
        self.assertEqual(graph.analyze(item)[2]["code"], "ambiguous_session")

    def test_shared_uncontrolled_targets_keep_their_safeguards(self):
        item = prepared(FORM, FORM.replace("小明", "小红"), turn(3), GAP)
        self.assertEqual([r["source"] for r in isolate(item, "AC-004")], [turn(3)])
        self.assertEqual(item["delegation"]["scenarios"][0]["code"], "shared_target")
        item = prepared(CHAT, UPLOAD, GET, header="不得新建会话。")
        self.assertEqual([s["code"] for s in graph.analyze(item)], ["setup_excluded", "setup_excluded", "ready"])
        item = prepared(CHAT, UPLOAD, GET, header="AC-002 禁止新建会话。")
        self.assertEqual([s["code"] for s in graph.analyze(item)], ["ready", "setup_excluded", "ready"])
        self.assertEqual([r["source"] for r in isolate(item, "AC-003")], [CHAT])

    def test_transitive_impact_terminates_and_deduplicates_shared_descendants(self):
        item = prepared(turn(1), turn(2), turn(3), turn(4), turn(5),
                        header="AC-003 依赖 AC-001\nAC-003 依赖 AC-002\nAC-004 依赖 AC-003")
        isolate(item, "AC-001", "AC-002")
        cause, = env.impacts(item["delegation"]["scenarios"])
        self.assertEqual(cause["roots"], ["AC-001", "AC-002"])
        self.assertEqual(cause["affected"], ["AC-003", "AC-004"])

    def test_frozen_steps_cannot_be_used_for_a_different_logical_resource(self):
        item = prepared(CHAT)
        scene, = graph.analyze(item)
        case = dict(auto_ui=True, basis=CHAT, steps=cycle_intent.plan(cycle_business.plan(CHAT, ""), "/"))
        self.assertEqual(env.expected(item, case), dict(instance="AC-001", mode="fresh"))
        wrong = deepcopy(case)
        wrong["steps"][1]["value"] = "其他内容"
        with self.assertRaises(Conflict):
            env.expected(item, wrong)
        scene["environment"]["instance"] = "AC-999"
        with self.assertRaises(Conflict):
            env.expected(item, case)


class ResourceFlow(unittest.TestCase):
    def test_preparation_gap_retains_independent_writes_and_frozen_low_coverage_report(self):
        plan = strategy.StrategyFlow()
        self.addCleanup(plan.doCleanups)
        plan.setUp()
        f = plan.f
        plan.rules = [strategy.READ, CHAT, UPLOAD, "模拟断网后，网络指示器显示离线。"]
        visits = []

        def execute(origin, case, progress, **kwargs):
            visits.append(case["environment"]["instance"])
            return dict(case_id=case["case_id"], status="unverified", summary="测试页缺少新建会话入口。",
                        steps=[], duration_ms=0)

        with patch.object(cycle_ui_runner, "execute", side_effect=execute):
            plan.start(allow_writes=True, prepare_sessions=True)
            detail = f.run_once("blocked")
        self.assertEqual(Counter(visits), Counter(["AC-002", "AC-003"]))
        f.visit.assert_called_once()
        report = detail["runs"][-1]["report"]
        self.assertFalse(report["eligible"])
        self.assertIn("受限根因及影响范围", report["markdown"])
        self.assertEqual(report["passed"], 1)
        self.assertTrue(detail["delegation"]["impacts"])
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=500)
        self.assertTrue(any("受限根因" in e["text"] for e in events))
