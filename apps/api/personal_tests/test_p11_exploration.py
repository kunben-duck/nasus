"""Read-only navigation discovery, clarification, design integrity and real execution."""
from copy import deepcopy
from http.server import ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_quality, cycle_runner, delegate_acceptance, delegate_clarify, delegate_contract,
                                    delegate_coverage, delegate_explore as explore)
from apps.api.personal_tests import test_cycle_anchors, test_delegate_flow

GOAL = "Nasus 登录页上的注册入口是否正常，自主探索页面、设计并执行测试，生成测试报告。只做只读检查，不提交注册。"
LINKS = [dict(name="创建账号", path="/register"), dict(name="使用邮箱创建账号", path="/register")]


def goal_cycle(text=GOAL):
    return dict(authorized=True, browser_authorized=True, _skills={}, entry_path="/login", delegation=dict(
        requirement=text, answers=[], p6=True, p7=True, include_code=False))


class DiscoveryTests(unittest.TestCase):
    def test_query_is_only_the_named_action_and_immediate_text(self):
        for verb in ("点击", "按动", "点按", "轻触"):
            text = verb + "『查询』，页面显示『可配送』。"
            self.assertEqual(delegate_contract.visible_query(goal_cycle(text))["source"], text)
        for different in ("禁止" + text, text + "仅限上海。", text.replace("查询", "提交"), text.replace("查询", "查询并支付"),
                          text.replace("显示", "不显示"), "如果有权限，" + text, text + text):
            self.assertIsNone(delegate_contract.visible_query(goal_cycle(different)), different)
        self.assertIsNone(delegate_contract.visible_query(goal_cycle(text) | dict(allow_writes=True)))

    def test_only_read_only_independent_navigation(self):
        self.assertEqual(explore.supported(goal_cycle()), "注册")
        for topic in ("帮助中心", "关于", "文档"):
            self.assertTrue(explore.supported(goal_cycle("测试首页的" + topic + "链接是否可达")))
        for key, value in (("browser_authorized", False), ("authorized", False), ("allow_writes", True),
                           ("login_required", True)):
            self.assertFalse(explore.supported(goal_cycle() | {key: value}))
        for text in ("不要点击注册入口", "do not click 注册入口", "never click 注册入口", "no 注册入口",
                     "注册入口，只查看但不点击", GOAL + "同时点击确认。", GOAL + "页面显示“欢迎”。",
                     "提交注册", "登录入口是否可用", "注册入口是否可用，跳转到 /orders"):
            self.assertFalse(explore.supported(goal_cycle(text)), text)

    def test_filter_routes_and_reject_ambiguity_or_unrelated_targets(self):
        entries = [("创建账号", "/register"), ("使用邮箱创建账号", "/register")]
        self.assertEqual(explore.select("注册", entries + [("删除账号", "/delete")], "/login"), LINKS)
        self.assertFalse(explore.select("注册", entries + entries, "/login"))
        for path in ("", "//foreign/register", "/register?token=abc", "/register#section", "/delete",
                     "/auth/logout", "/../register", "/register/123", "https://example.test/register"):
            self.assertFalse(explore.select("注册", [("创建账号", path)], "/login"), path)

    def test_frozen_goal_and_path_cannot_be_rewritten(self):
        c = goal_cycle()
        d = c["delegation"]
        d["exploration"] = dict(entry="/login", links=deepcopy(LINKS))
        brief, rows, cards = explore.design(d)
        d.update(criteria=[r["source"] for r in rows], acceptance=cards)
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual(explore.verify(c, rows), brief)
        self.assertEqual(d["requirement"], GOAL)
        self.assertNotIn("/register", GOAL)
        self.assertTrue(all(card["evidence"][0]["source"] == "只读探索设计" for card in cards))
        d["exploration"]["links"][0]["path"] = "/signup"
        self.assertFalse(delegate_acceptance.valid(d))
        with self.assertRaises(explore.Conflict):
            explore.verify(c, rows)

    def test_scope_and_status_are_distinct(self):
        for note in ("其余三条保持原文。", "其他项保持不变。", "其余场景沿用原文。"):
            self.assertEqual(delegate_coverage.checklist(note, [], answers=[note]), [])
        note = "其余三条保持原文。订单状态保持不变。"
        self.assertEqual(delegate_coverage.checklist(note, [], answers=[note]), ["订单状态保持不变。"])

    def test_answer_known_navigation_only_and_keep_other_review_issues(self):
        rules = ["点击“创建账号”链接，页面显示“创建账号页面”。", "点击“使用邮箱创建账号”链接，页面显示“质量负责人账号”。"]
        c = goal_cycle("\n".join(rules))
        c["delegation"]["criteria"] = rules
        rows = [dict(source=r, content=dict(precondition="", steps=[delegate_coverage.ui_step(r, min_actions=1)]))
                for r in rules]
        repeated = "未说明“使用邮箱创建账号”链接出现在哪个页面上，也未说明“质量负责人账号”是页面标题还是其他文案。"
        others = ["“创建账号”链接出现在哪个页面上，需要提交数据吗？", "目标与原文冲突",
                  "“使用邮箱创建账号”链接在哪个页面，是否显示“未知”？"]
        self.assertEqual(delegate_clarify.navigation_questions(c, rows, [repeated, *others]), others)
        rows[1]["content"]["steps"][0]["expected"] = "页面显示“其他”"
        self.assertEqual(delegate_clarify.navigation_questions(c, rows, [repeated]), [repeated])


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.f = f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (GOAL,))

    def test_missing_or_ambiguous_link_asks_once_without_continuation_loop(self):
        with patch.object(explore, "inspect", return_value=[]) as read:
            self.f.start()
            d = self.f.run_once("blocked")["delegation"]
            read.assert_called_once()
        self.assertFalse(d.get("can_continue"))
        self.assertEqual(len(d["questions"]), 1)
        self.assertIn("链接名称", d["questions"][0])
        self.assertFalse(self.f.calls)

    def test_version_mismatch_prevents_entry_visit(self):
        with patch.object(explore, "inspect") as read, patch.object(cycle_runner, "read_build", return_value="v2"):
            self.f.start(build="v1", build_path="/build")
            detail = self.f.run_once("blocked")
            self.assertIn("构建", detail["delegation"]["issue"])
            read.assert_not_called()

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium")
    def test_explicit_query_runs_once_without_asking_about_optional_inputs(self):
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), test_cycle_anchors.Pages))
        server.calls = []
        server.pages = {"/": """<button onclick="document.querySelector('output').textContent='可配送'">查询</button>
                                <output></output>"""}
        Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("按动『查询』，页面显示『可配送』。",))
        self.f.start(url=f"http://127.0.0.1:{server.server_port}/")
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(server.calls.count("/"), 1)
        self.assertFalse(self.f.calls)
        self.assertFalse(detail["delegation"]["answers"])
        self.assertEqual([s["action"] for s in detail["cases"][0]["steps"]], ["open", "click", "expect_text"])

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium")
    def test_discover_navigation_service_before_design_then_continue_original_run(self):
        def serve(pages):
            site = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), test_cycle_anchors.Pages))
            site.calls, site.pages = [], pages
            Thread(target=site.serve_forever, args=(0.02,), daemon=True).start()
            self.addCleanup(site.shutdown)
            return site, f"http://127.0.0.1:{site.server_port}"

        assets, dep = serve({"/base.css": ""})
        _, origin = serve({"/login": f'<link rel="stylesheet" href="{dep}/base.css"><a href="/register">创建账号</a>',
                           "/register": "<h1>账号</h1>"})
        self.f.start(url=origin + "/login")
        before = self.f.run_once("blocked")
        self.assertEqual(before["pending_origins"], [dep])
        self.assertFalse(before["cases"] or before["runs"][0]["results"] or assets.calls or self.f.calls)
        self.assertEqual(before["runs"][0]["exploration_network"][0]["resource_type"], "stylesheet")
        self.f.action("authorize_origins", browser_origins=[dep])
        resumed = self.f.run_once("awaiting_signoff")
        run, = resumed["runs"]
        self.assertEqual(run["id"], before["runs"][0]["id"])
        self.assertNotIn("exploration_network", run)
        self.assertEqual(run["report"]["passed"], 1)
        self.assertEqual(assets.calls, ["/base.css", "/base.css"])
        self.assertFalse(self.f.calls)

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium")
    def test_goal_to_report_using_real_browser_with_delayed_link(self):
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), test_cycle_anchors.Pages))
        server.calls = []
        server.pages = {"/login": """<a href='/register'>创建账号</a>
            <a href='/unrelated'>其他操作</a>
            <script>setTimeout(() => document.body.insertAdjacentHTML('beforeend',
            '<form><a href="/register">使用邮箱创建账号</a></form>'), 150)</script>""",
                        "/register": "<h1>账号</h1>"}
        Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.f.start(url=f"http://127.0.0.1:{server.server_port}/login")
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(detail["delegation"]["exploration"]["links"], LINKS)
        self.assertFalse(self.f.calls)
        self.assertEqual(server.calls.count("/login"), 3)
        self.assertEqual(server.calls.count("/register"), 2)
        self.assertNotIn("/unrelated", server.calls)
        run = detail["runs"][0]
        self.assertEqual(run["report"]["passed"], 2)
        self.assertIn("自主探索范围", run["report"]["markdown"])
        self.assertTrue(run["report"]["eligible"])
        self.assertFalse(detail["signature"])
        detail["cases"][0]["explored_path"] = "/other"
        blockers = []
        cycle_quality._coverage(detail, [], blockers)
        self.assertIn("验收条件与用例步骤的关联缺失或已变化", blockers)
