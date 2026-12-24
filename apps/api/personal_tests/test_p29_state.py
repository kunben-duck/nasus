"""The controller may judge state but cannot create authority or replace browser evidence."""
from base64 import b64decode
from dataclasses import replace
import json
import unittest

from apps.api.app.personal import (cycle_ui_agent as agent, cycle_ui_decision as ui,
                                   cycle_ui_transition as transition, provider)
from apps.api.personal_tests import test_p26_decision as base


class StateDecision(unittest.TestCase):
    png = b"\x89PNG\r\n\x1a\n" + b"diagram"

    def setUp(self):
        self.fixture = base.ControllerDecision()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.view = self.fixture.view
        self.view.update(goal="verify_new", target="", choices=["proceed", "recheck", "stop", "visual", "wait"])
        self.http = self.fixture.http

    def ask(self, action, identity="", **kwargs):
        self.http.return_value = base.reply(dict(action=action, id=identity))
        return ui.decide(self.fixture.ws, "c", self.view, **kwargs)

    def test_read_only_goals_never_allow_control_actions_or_repeated_submission(self):
        for action in self.view["choices"]:
            self.assertEqual(self.ask(action), dict(action=action, id=""))
        self.view["choices"].extend(["submit", "enter", "new"])
        for action, identity in (("expand", "c1"), ("submit", ""), ("new", ""), ("enter", ""), ("proceed", "c1")):
            with self.assertRaises(ui.InvalidDecision):
                self.ask(action, identity)
        self.view.update(goal="verify_identity")
        for action in ("proceed", "visual"):
            with self.assertRaises(ui.InvalidDecision):
                self.ask(action)
        self.assertEqual(self.ask("recheck")["action"], "recheck")
        self.view.update(goal="verify_new", choices=["stop"])
        with self.assertRaises(ui.InvalidDecision):
            self.ask("proceed")

    def test_image_only_from_dedicated_parameter_and_only_for_transition(self):
        self.view["image_url"] = "private-url"
        self.ask("recheck")
        message = self.http.call_args.args[2]["messages"][-1]["content"]
        self.assertNotIn("private-url", message)
        self.assertFalse(any(c["actions"] for c in json.loads(message)["controls"]))
        self.ask("proceed", diagram=self.png)
        text, image = self.http.call_args.args[2]["messages"][-1]["content"]
        self.assertEqual(text, dict(type="text", text=message))
        self.assertEqual(image["type"], "image_url")
        self.assertEqual(b64decode(image["image_url"]["url"].split(",")[1]), self.png)
        self.http.reset_mock()
        for goal, diagram in (("verify_identity", self.png), ("new", self.png),
                              ("verify_new", self.png * 10000), ("verify_new", b"not an image")):
            self.view.update(goal=goal)
            with self.assertRaises(provider.ModelError):
                self.ask("wait", diagram=diagram)
        self.http.assert_not_called()

    def test_only_known_http_rejection_of_an_image_permits_local_recovery(self):
        for status, unknown, png, downgrade in ((400, False, self.png, True), (415, False, self.png, True),
                                                (422, False, self.png, True), (400, True, self.png, False),
                                                (429, False, self.png, False), (400, False, None, False)):
            self.http.reset_mock()
            self.http.side_effect = provider.ModelError(f"模型请求失败（HTTP {status}），private", unknown=unknown)
            with self.assertRaises(provider.ModelError) as exc:
                self.ask("wait", diagram=png)
            self.assertEqual(isinstance(exc.exception, ui.ImageRejected), downgrade)
            self.assertEqual(exc.exception.unknown, unknown)
            self.assertNotIn("private", str(exc.exception))
            self.http.assert_called_once()


class StateEvidence(unittest.TestCase):
    def test_require_actual_transition_and_consistent_observations(self):
        old = transition.Surface("unknown", "populated", False, True, False, False)
        new = replace(old, title="default")
        visual = dict(changed=True, title_changed=True, body_changed=False, layout_changed=False)
        no_title = dict(visual, title_changed=False)
        valid = lambda a, b, v=visual, stable=True: transition._evidence(a, b, v, stable)[1]
        self.assertTrue(valid(old, new))
        self.assertFalse(valid(new, new))
        self.assertFalse(valid(old, new, no_title))
        self.assertFalse(valid(old, new, stable=False))
        self.assertFalse(valid(replace(old, loading=True), new))
        self.assertTrue(valid(replace(old, messages=True), new, dict(no_title, changed=False)))
        self.assertTrue(valid(replace(new, messages=True), new, dict(no_title, body_changed=True)))
        for changes in (dict(editor=False), dict(loading=True), dict(blocked=True), dict(messages=True),
                        dict(title="missing"), dict(title="mismatch"), dict(signal="route")):
            self.assertFalse(valid(old, replace(new, **changes)))

    def test_missing_or_out_of_order_proof_cannot_pass_coverage(self):
        case = dict(environment=dict(mode="fresh"), steps=[dict(action="open"), dict(action="send")])
        flags = ["bound_id", "empty_editor", "empty_surface", "stable", "title_reset", "visual_changed"]
        rows = [dict(step=step, goal=goal, action=action, outcome="selected")
                for step, goal, action in ((1, "new", "new"), (1, "verify_new", "proceed"),
                                           (2, "composer", "composer"), (2, "submit", "submit"))]
        rows[1]["evidence"] = flags
        self.assertTrue(agent.covered(case, rows, provisional=True))
        for sample in (rows[1:], rows[:1] + rows[2:], rows[::-1], rows[:1] + rows, rows + rows[1:]):
            self.assertFalse(agent.covered(case, sample, provisional=True))
        for bad in [flags + ["pending_id"], flags + ["loading"], flags + [[]], *[
                [item for item in flags if item != omit] for omit in flags]]:
            rows[1]["evidence"] = bad
            self.assertFalse(agent.covered(case, rows, provisional=True))
