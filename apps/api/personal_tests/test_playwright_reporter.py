"""Offline contracts for the optional synchronous Playwright reporter."""
import base64
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from scripts.nasus_preview import Preview, PreviewError


class ReporterTests(TestCase):
    def setUp(self):
        self.pair = {"origin": "http://127.0.0.1:16343", "id": "1" * 32, "task": "2" * 32, "token": "a" * 64}
        self.page = Mock()
        self.page.screenshot.return_value = b"local viewport"
        self.transport = self.enterContext(patch("scripts.nasus_preview.HTTPConnection"))
        self.client = self.transport.return_value
        self.client.getresponse.return_value.status = 200
        self.client.getresponse.return_value.read.return_value = b'{"ok":true}'

    def messages(self):
        return [json.loads(call.kwargs["body"]) for call in self.client.request.call_args_list]

    def test_step_sequence_screenshots_and_failure_propagation(self):
        with self.assertRaisesRegex(AssertionError, "internal value"):
            with Preview(json.dumps(self.pair), mask=[".private"]) as monitor:
                with monitor.step(self.page, "填写标题", assertion="标题长度为 80"):
                    pass
                with monitor.step(self.page, "保存", assertion="原标题不变"):
                    raise AssertionError("internal value")
        messages = self.messages()
        self.assertEqual([m["index"] for m in messages], [1, 2, 3, 4, 5])
        self.assertEqual([m["result"] for m in messages], ["info", "passed", "info", "failed", "info"])
        self.assertTrue(messages[-1]["end"])
        self.assertEqual(base64.b64decode(messages[3]["image"]), b"local viewport")
        self.assertNotIn("internal value", str(messages))
        self.assertNotIn(self.pair["token"], str(messages))
        self.assertEqual(len(self.page.screenshot.call_args.kwargs["mask"]), 2)
        for call in self.client.request.call_args_list:
            self.assertEqual(call.args, ("POST", "/preview/v1/tasks/" + self.pair["task"] + "/browser/" + self.pair["id"]))
            self.assertEqual(call.kwargs["headers"]["X-Nasus-Preview"], self.pair["token"])

    def test_invalid_pair_never_contacts_a_remote_origin(self):
        for origin in ("http://example.org", "http://127.0.0.1:8000/path", "http://127.0.0.1:65536"):
            with self.assertRaises(PreviewError):
                Preview(json.dumps(dict(self.pair, origin=origin)))
        self.transport.assert_not_called()

    def test_unavailable_mask_does_not_fall_back_to_an_unmasked_image(self):
        self.page.screenshot.side_effect = Exception("sensitive")
        with Preview(json.dumps(self.pair)) as monitor:
            monitor.capture(self.page, "查看详情")
        self.assertEqual(self.page.screenshot.call_count, 1)
        self.assertNotIn("image", self.messages()[0])
        self.assertNotIn("sensitive", str(self.messages()))

    def test_revoked_pair_does_not_repeat_the_test_or_mask_its_exception(self):
        monitor = Preview(json.dumps(self.pair))
        with self.assertRaisesRegex(AssertionError, "original"):
            with monitor:
                with monitor.step(self.page, "执行一步"):
                    self.client.getresponse.return_value.status = 403
                    raise AssertionError("original")
        self.assertEqual(self.page.screenshot.call_count, 1)
        with self.assertRaises(PreviewError):
            monitor.capture(self.page, "再次提交")
