"""P23 receipts remain verifiable after the P24 switch to native browser networking."""
import os
import unittest

from pydantic import ValidationError

from apps.api.app.personal import (browser_scope, cycle_store, delegate_acceptance,
                                   delegate_scope, delegate_store)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_p18_grant, test_p19_dialogue as original, test_p23_exweb

MAIN = "https://web.test"
A = "https://api.test"
B = "https://other.test:8443"


def blocked(cid, *origins):
    items = [dict(severity="blocked", grantable=True, origin=o, method="POST", phase="prepare",
                  step=1, resource_type="fetch") for o in origins]
    return dict(case_id=cid, status="unverified", summary="请求受阻", network=items,
                steps=[dict(index=1, method="UI", actual="请求受阻")])


def sealed(rows):
    ids = [r["case_id"] for r in rows]
    return dict(status="blocked", authorized=True, browser_authorized=True, allow_writes=True, origin=MAIN,
                build="v1", issues=[], history=[], cases=[dict(case_id=cid) for cid in ids],
                runs=[dict(id="initial", case_ids=ids, build="v1", results=rows, report={"id": "r"},
                           finished_at="12:00", error="")])


class ServiceGrants(unittest.TestCase):
    def test_exact_origins_no_urls_or_credentials(self):
        self.assertEqual(browser_scope.normalize([B, "https://API.test:443/"], MAIN), [A, B])
        for value in [MAIN + "/", "https://*.test", "https://x.test:0", A + "/chat", A + "?q=private",
                      A + "#/home", "https://user@api.test", "ftp://files.test", "http://127.0.0.1",
                      "http://169.254.1.2", "http://[::1]", "https://api.test:65537", "https://.test"]:
            with self.subTest(value=value), self.assertRaises(Conflict):
                browser_scope.normalize([value], MAIN)
        with self.assertRaises(Conflict):
            browser_scope.normalize([A, "HTTPS://API.test:443/"], MAIN)
        with self.assertRaises(ValidationError):
            cycle_store.Action(revision=1, action="authorize_origins", browser_origins=[A] * 17)

    def test_new_commands_do_not_accept_a_network_allowlist(self):
        with self.assertRaises(ValidationError):
            cycle_store.Action(revision=1, action="authorize_origins", browser_origins=[A])
        with self.assertRaises(ValidationError):
            cycle_store.Delegate(design_id="d", design_revision=1, url=MAIN, authorized=True,
                                 browser_authorized=True, browser_origins=[A])

    def test_legacy_retained_evidence_is_still_checked(self):
        from copy import deepcopy
        cycle = sealed([blocked("one", A), blocked("two", A, B)])
        old = cycle["runs"][-1]
        run = dict(kind="retry", network_source_run=old["id"], build=old["build"], case_ids=old["case_ids"],
                   results=[deepcopy(old["results"][1])], retained_case_ids=["two"], browser_origins=[A])
        cycle["runs"].append(run)
        self.assertTrue(browser_scope.matches_evidence(cycle, run))
        run["results"][0]["steps"].append({"edited": True})
        self.assertFalse(browser_scope.matches_evidence(cycle, run))

    def test_downstream_recovery_excludes_unrelated_cases(self):
        rows = [blocked("a", A), dict(case_id="b", status="unverified", steps=[], summary="前置场景 AC-001 未验证"),
                dict(case_id="c", status="failed", steps=[])]
        cycle = sealed(rows)
        cycle["delegation"] = dict(
            scenarios=[dict(id=i, rule=i, status="ready", depends_on=parents)
                       for i, parents in [("a", []), ("b", ["a"]), ("c", [])]],
            coverage=[dict(criterion=i, checks=[dict(case_id=i)]) for i in "abc"])
        self.assertEqual(browser_scope._retry_cases(cycle, cycle["runs"][-1], {A}), {"a", "b"})

    def test_declared_services_are_pinned_and_cannot_expand_a_read_grant(self):
        grant = test_p18_grant.GrantFlow()
        self.addCleanup(grant.doCleanups)
        grant.setUp()
        grant.plan.start()
        f = grant.f
        with f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, f.pid, f.id)
            old["browser_origins"] = [A]
            old["_authorization"] = delegate_store.authorization(old)
            cycle_store.save(db, old)
            old["browser_origins"] = [B]
            self.assertTrue(cycle_store.stale(db, old))
        before = f.read()
        self.assertEqual(before["browser_origins"], [A])
        grant.authorize(before)
        self.assertTrue(f.read()["allow_writes"])


class ReadOnlyDialogue(unittest.TestCase):
    def setUp(self):
        grant = self.grant = test_p18_grant.GrantFlow()
        self.addCleanup(grant.doCleanups)
        grant.setUp()
        self.f = grant.f
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (original.BRIEF,))

    def test_exact_first_turns_wait_for_consent_without_calling_the_model(self):
        f = self.f
        f.start()
        readonly = f.run_once("blocked")
        self.assertTrue(readonly["can_grant_writes"])
        self.assertEqual(readonly["delegation"]["criteria"], [original.FIRST, original.SECOND])
        self.assertEqual([s["code"] for s in readonly["delegation"]["scenarios"]], ["write_denied"] * 2)
        self.assertEqual(readonly["preparation_report"]["direct"], 2)
        self.assertFalse(readonly["cases"] or f.calls)
        self.grant.authorize(readonly, prepare_sessions=False)
        sessions = f.read()
        self.assertEqual(sessions["status"], "blocked")
        self.assertTrue(sessions["can_grant_writes"])
        self.assertTrue(sessions["allow_writes"])
        self.assertFalse(sessions["prepare_sessions"] or sessions["cases"] or f.calls)
        self.assertEqual([s["code"] for s in sessions["delegation"]["scenarios"]], ["shared_target"] * 2)
        self.assertIn("Agent 写入已授权", sessions["preparation_report"]["markdown"])

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
    def test_legacy_three_item_read_only_report_to_multi_origin_execution(self):
        f = self.f
        site = test_p23_exweb.MultiOriginExWeb()
        self.addCleanup(site.doCleanups)
        site.setUp()
        f.start(url=site.url)
        with f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, f.pid, f.id)
            rules = [original.FIRST, original.SECOND, "根据首次提问的内容自动生成会话标题"]
            cards, _ = delegate_acceptance.prepare(original.BRIEF, rules, [], retry=True)
            scenes = [dict(id=x["id"], rule=x["statement"], status="blocked", access="write",
                           code="unsupported_operation" if i < 2 else "unsupported", depends_on=[],
                           reason="当前周期未授权浏览器写入，不能执行本项操作。" if i < 2 else "标题生成规则受限。",
                           suggestion="核对写入授权。") for i, x in enumerate(cards)]
            old["delegation"].update(criteria=rules, acceptance=cards, scenarios=scenes, stage="planning",
                                     recovery_exhausted=True, p7=True)
            old["_work"].update(context=delegate_scope.context(db, f.pid, original.BRIEF, False), design_stop="3 项受限")
            delegate_store.block(db, old, "3 项受限")
        stopped = f.read()
        self.assertTrue(stopped["preparation_report"]["current"])
        self.assertEqual(stopped["preparation_report"]["direct"], 3)
        self.grant.authorize(stopped)
        result = f.run_once("awaiting_signoff")
        self.assertFalse(result["preparation_report"]["current"])
        self.assertEqual(stopped["preparation_report"]["markdown"], result["preparation_report"]["markdown"])
        self.assertEqual(result["runs"][0]["id"], stopped["runs"][0]["id"])
        self.assertEqual(result["delegation"]["criteria"], [original.FIRST, original.SECOND])
        self.assertEqual(result["runs"][0]["report"]["passed"], 2)
        self.assertEqual(sorted(site.chats.values()), [test_p23_exweb.ORDINARY, test_p23_exweb.KNOWLEDGE])
