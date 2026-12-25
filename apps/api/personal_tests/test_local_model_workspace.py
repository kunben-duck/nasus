"""Use the same local model across restarts, planning, browser control and review."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import (cycle_planning, cycle_reviews, cycle_service,
                                    cycle_ui_decision, provider)
from apps.api.app.personal.storage import Workspace
from apps.api.personal_tests import test_delegate_flow


def local(model="chat", **options):
    return provider.Connection(name="本机", model=model, url="http://127.0.0.1:60091/v1",
                               allow_local=True, allow_http=True, **options)


def reply(value):
    content = value if isinstance(value, str) else json.dumps(value)
    return httpx.Response(200, json={"choices": [dict(finish_reason="stop",
                          message=dict(role="assistant", content=content))]})


class LocalWorkspace(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.send.return_value = reply({"ok": True})
        self.save = self.enterContext(patch.object(provider, "save_key"))
        self.read = self.enterContext(patch.object(provider, "read_key",
                                  side_effect=provider.ModelError("credential unavailable")))

    def test_keyed_and_keyless_at_same_address_remain_distinct_after_restart(self):
        first = self.ws.add_model(local(api_key="  "))
        self.send.return_value = reply({"ok": True})
        second = self.ws.add_model(local(api_key="example-only"))
        self.save.assert_called_once_with(second, "example-only")
        self.assertNotIn("authorization", self.send.call_args_list[0].args[0].headers)
        self.assertEqual(self.send.call_args.args[0].headers["authorization"], "Bearer example-only")
        reopened = Workspace(self.home)
        self.assertNotIn("example-only", str(reopened.overview()))
        reopened.model_keys.clear()
        self.assertTrue(reopened.model_keys.loaded(first))
        self.assertEqual(reopened.model_keys.get(first), "")
        self.read.assert_not_called()
        with self.assertRaises(provider.ModelError):
            reopened.model_keys.get(second)
        self.read.assert_called_once_with(second)
        self.assertFalse(reopened.model_keys.loaded(second))

    def test_failed_test_does_not_persist_approval_or_secret(self):
        self.send.return_value = reply({"ok": False})
        with self.assertRaises(provider.ModelError):
            self.ws.add_model(local())
        self.save.assert_not_called()
        with self.ws.transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM models").fetchall())
            self.assertFalse(db.execute("SELECT * FROM keyless_local_models").fetchall())

    def test_reopened_keyless_model_for_planning_ui_decisions_and_parallel_review(self):
        reference = self.ws.add_model(local())
        ws = Workspace(self.home)
        case = dict(case_id="test", steps=[], content=dict(title="配送", precondition="", steps=[
            dict(action="轻触『查询』以核对配送范围", expected="页面显示『可配送』")]))
        cycle = dict(_model=reference, model_planning=True, entry_path="/app", cases=[case], parallel_review=True)
        self.send.side_effect = [
            reply({"steps": [dict(source_step=1, action="click", selector="查询"),
                             dict(source_step=1, action="expect_text", value="可配送")]}),
            reply(dict(action="new", id="c1")), reply("建议核对覆盖"), reply("建议核对覆盖"),
        ]
        steps, source, reason = cycle_planning.prepare(ws, cycle, case, lambda msg: None)
        self.assertEqual((source, reason), ("model", ""))
        case.update(steps=steps, auto_ui=True)
        view = dict(goal="new", choices=["stop"], controls=[
            dict(id="c1", actions=["new"], role="button", label="新建会话", zone="main")])
        self.assertEqual(cycle_ui_decision.decide(ws, reference, view), dict(action="new", id="c1"))
        notes = cycle_reviews.review(ws, cycle, dict(id="run", triage_id="triage", results=[]), lambda **e: None)
        self.assertEqual(len(notes), 2)
        self.assertTrue(all("建议核对覆盖" in text for text in notes), notes)
        self.assertEqual(self.send.call_count, 5)
        for call in self.send.call_args_list:
            self.assertNotIn("authorization", call.args[0].headers)
        self.save.assert_not_called()
        self.read.assert_not_called()

    def test_keyless_delegation_reaches_human_signoff(self):
        f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with patch.object(provider, "test_connection"):
            analyst = f.ws.add_model(local("analyst"))
            generator = f.ws.add_model(local("generator"))
        f.ws.activate(analyst)
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_settings SET generator=?", (generator,))
        # Reopen without the original fixture's credentials override.
        f.ws = Workspace(f.ws.path.parent)
        f.service = cycle_service.CycleService(f.ws)
        f.start()
        data = f.run_once("awaiting_signoff")
        self.assertTrue(data["runs"][0]["report"]["eligible"])
        self.assertIn("generation", f.calls)
        self.read.assert_not_called()
        self.save.assert_not_called()
