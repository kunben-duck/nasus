"""UI decisions are ephemeral, bounded to one observation and never grant tools."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_model, cycle_ui_decision as ui, provider
from apps.api.app.personal.storage import Workspace


def reply(content, *, finish="stop", **extra):
    if not isinstance(content, str):
        content = json.dumps(content)
    return dict(choices=[dict(message=dict(role="assistant", content=content, **extra), finish_reason=finish)])


class ControllerDecision(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('a','其他','https://example.org/v1','other',1,'now')")
            db.execute("INSERT INTO models VALUES('c','主控','https://example.org/v1','pinned',0,'now')")
        self.keys = self.enterContext(patch.object(self.ws.model_keys, "get", return_value="private-key"))
        self.http = self.enterContext(patch.object(agent_model, "post_chat"))
        self.view = dict(goal="new", target="新建会话", state={"menu": "closed"},
                         controls=[dict(id="c1", role="button", zone="main", label="打开菜单", actions=["expand"]),
                                   dict(id="c2", role="button", zone="main", label="查看帮助", actions=[])],
                         choices=["wait", "stop"], recent=[], experience=["expand"], feedback="")

    def decide(self):
        return ui.decide(self.ws, "c", self.view)

    def test_pinned_controller_receives_only_the_current_sanitized_projection(self):
        self.view["url"] = "private-url"
        self.view["controls"][0].update(locator=object(), value="private-value", selector="private-css")
        self.http.return_value = reply(dict(action="expand", id="c1"))
        self.assertEqual(self.decide(), dict(action="expand", id="c1"))
        self.keys.assert_called_once_with("c")
        self.http.assert_called_once()
        _, _, body = self.http.call_args.args
        self.assertEqual(body["model"], "pinned")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertFalse(body["stream"])
        self.assertNotIn("tools", body)
        self.assertNotIn("private-", str(body))
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        data = json.loads(body["messages"][1]["content"])
        self.assertEqual(data["controls"][0]["label"], "打开菜单")
        self.assertEqual(data["controls"][1]["actions"], [])
        self.assertEqual(data["state"], self.view["state"])
        # A fresh observation supersedes any prior control ID or strategy.
        self.view.update(recent=["expand"], controls=[
            dict(id="c5", role="button", zone="sidebar", label="新对话", actions=["new"])])
        self.http.return_value = reply(dict(action="new", id="c5"))
        self.assertEqual(self.decide(), dict(action="new", id="c5"))
        self.assertNotIn("打开菜单", self.http.call_args.args[2]["messages"][1]["content"])

    def test_usage_receives_only_nonnegative_service_totals(self):
        counts = []
        action = dict(action="expand", id="c1")
        for usage in (None, {"prompt_tokens": 21, "completion_tokens": 7}, {"total_tokens": -1},
                      {"total_tokens": True}, {"total_tokens": "7"}, {"total_tokens": 0}, {"total_tokens": 28}):
            self.http.return_value = dict(reply(action), usage=usage)
            self.assertEqual(ui.decide(self.ws, "c", self.view, usage=counts.append), action)
        self.assertEqual(counts, [0, 28])

    def test_choices_without_controls_are_bound_to_goal_and_offer(self):
        for goal, action in (("new", "ready"), ("submit", "enter"), ("inspect", "inspect"),
                             ("agent", "wait"), ("option", "stop")):
            with self.subTest(goal=goal):
                self.view.update(goal=goal, choices=[action])
                answer = dict(action=action, id="")
                self.http.return_value = reply(answer)
                self.assertEqual(self.decide(), answer)
                self.view["choices"] = []
                with self.assertRaises(ui.InvalidDecision):
                    self.decide()
        self.view.update(goal="composer", choices=["enter"])
        self.http.return_value = reply(dict(action="enter", id=""))
        with self.assertRaises(ui.InvalidDecision):
            self.decide()

    def test_reject_ambiguous_or_unavailable_choices_without_replay(self):
        self.view["controls"][0]["actions"].append("submit")
        for answer in (dict(action="submit", id="c1"), dict(action="expand", id="c2"),
                       dict(action="expand", id="stale"), dict(action="wait", id="c1"),
                       dict(action="expand", id=1), dict(action=["expand"], id="c1"),
                       dict(action="expand"), dict(action="expand", id="c1", reason="private-page"),
                       '{"action":"stop","action":"expand","id":"c1"}', "private-page", "x" * 1025,
                       [dict(action="expand", id="c1")]):
            with self.subTest(answer=answer):
                self.http.reset_mock()
                self.http.return_value = reply(answer)
                with self.assertRaises(ui.InvalidDecision) as exc:
                    self.decide()
                self.assertNotIn("private-", str(exc.exception))
                self.http.assert_called_once()

    def test_instructions_and_native_tool_calls_are_terminal(self):
        valid = dict(action="expand", id="c1")
        for response in (reply(valid, function_call=dict(name="private-tool")),
                         reply(valid, tool_calls=[dict(type="function", id="x", function=dict(
                             name="private-tool", arguments="{}"))]),
                         reply(valid, refusal="private-reason"), reply(valid, finish="length"),
                         reply(dict(valid, script="private-script")),
                         reply(dict(action="tool_calls", id="c1")),
                         reply(dict(valid, instructions=dict(tool_calls=["private-tool"]))),
                         dict(choices=reply(valid)["choices"] * 2)):
            with self.subTest(response=response):
                self.http.return_value = response
                self.http.reset_mock()
                with self.assertRaises(provider.ModelError) as exc:
                    self.decide()
                self.assertNotIn("private-", str(exc.exception))
                self.http.assert_called_once()

    def test_invalid_observation_and_missing_credentials_fail_before_transport(self):
        self.view["controls"][1]["id"] = "c1"
        with self.assertRaises(provider.ModelError):
            self.decide()
        self.keys.assert_not_called()
        self.view["controls"].pop()
        self.keys.side_effect = RuntimeError("private-key")
        with self.assertRaises(provider.ModelError) as exc:
            self.decide()
        self.assertNotIn("private-", str(exc.exception))
        self.http.assert_not_called()

    def test_transport_unknown_is_sanitized_and_not_retried(self):
        self.http.side_effect = provider.ModelError("private-server", unknown=True)
        with self.assertRaises(provider.ModelError) as exc:
            self.decide()
        self.assertTrue(exc.exception.unknown)
        self.assertNotIn("private-", str(exc.exception))
        self.http.assert_called_once()
