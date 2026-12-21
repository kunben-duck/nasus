"""Drive a disposable editor in real Chromium. No live service or model is required."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import os
import sys
from threading import Event, Thread
import unittest
from unittest.mock import patch

from PIL import Image

from apps.api.app.personal import cycle_ui_runner as runner
from apps.api.app.personal.storage import Conflict

EDITOR = b"""<!doctype html>
<meta charset=utf-8><link rel=icon href="data:,">
<style>
  body {margin:0}
  #marker {width:100%;height:5vh;background:#00ff00}
  #draft {position:absolute;left:10vw;top:10vh;width:40vw;height:10vh;background:#0000ff}
  main {margin-top:20vh}
</style>
<div id="marker"></div>
<input id="draft">
<main>
<select id="size"><option>small</option><option>large</option></select>
<input id="public" type="checkbox">
<button id="save">Save</button><a id="other" href="OTHER_ORIGIN/other">Other page</a>
<div id="result">Editing</div>
</main>
<script>
document.querySelector('#save').onclick = async () => {
  const values = ['#draft', '#size'].map(id => document.querySelector(id).value)
  values.push(document.querySelector('#public').checked)
  const response = await fetch('/save', {method: 'POST', body: values.join('|')})
  document.querySelector('#result').textContent = await response.text()
}
</script>"""


class Editor(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, media):
        self.send_response(200)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.calls.append(self.path)
        self.reply(EDITOR.replace(b"OTHER_ORIGIN", self.server.other.encode()), "text/html")

    def do_POST(self):
        self.server.calls.append(self.path)
        self.server.writes.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.saving.set()
        # The outcome cannot appear until a live frame reaches the consumer.
        if self.server.painted.wait(3):
            self.reply(b"Article saved", "text/plain")
        else:
            self.reply(b"No frame", "text/plain")


def ui(action, selector="", value="", *, path=""):
    return dict(method="UI", action=action, selector=selector, value=value, path=path)


class BrowserPreflightTests(unittest.TestCase):
    def setUp(self):
        self.steps = [ui("open", path="/edit"), ui("expect_visible", "#result")]
        self.frames, self.progress = [], []

    def execute(self, stopping=lambda: False):
        return runner.execute("http://127.0.0.1:17658", dict(case_id="article", steps=self.steps),
                              self.progress.append, allow_writes=False,
                              frame=lambda meta, jpeg: self.frames.append((meta, jpeg)), stopping=stopping)

    def test_reject_invalid_or_interrupted_plan_before_browser_launch(self):
        with patch.object(runner, "_run") as launch:
            with self.assertRaises(InterruptedError):
                self.execute(stopping=lambda: True)
            self.steps[-1] = ui("click", "#save")
            with self.assertRaises(Conflict):
                self.execute()
            launch.assert_not_called()
        self.assertFalse(self.progress or self.frames)

    def test_missing_runtime_is_unverified_with_no_fabricated_image(self):
        with patch.dict(sys.modules, {"playwright.async_api": None}):
            result = self.execute()
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["steps"], self.progress)
        self.assertEqual(len(self.progress), 1)
        (meta, jpeg), = self.frames
        self.assertEqual((meta["step"], meta["result"]), (1, "unverified"))
        self.assertIsNone(jpeg)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"),
                     "Set NASUS_PERSONAL_CHROMIUM to run the real Chromium functional checks.")
class BrowserRunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def serve():
            server = ThreadingHTTPServer(("127.0.0.1", 0), Editor)
            cls.addClassCleanup(server.server_close)
            Thread(target=server.serve_forever, args=(0.03,), daemon=True).start()
            cls.addClassCleanup(server.shutdown)
            server.origin = f"http://127.0.0.1:{server.server_port}"
            server.other = server.origin
            return server

        cls.qa, cls.other = serve(), serve()
        cls.qa.other = cls.other.origin

    def setUp(self):
        for server in (self.qa, self.other):
            server.calls, server.writes = [], []
            server.saving, server.painted = Event(), Event()
        self.frames, self.progress = [], []

    def frame(self, meta, jpeg):
        self.frames.append((meta.copy(), jpeg))
        if self.qa.saving.is_set() and meta["phase"] == "live" and jpeg:
            self.qa.painted.set()

    def run_editor(self, *actions, writes=False, stopping=lambda: False):
        case = dict(case_id="article", steps=[ui("open", path="/edit"), *actions])
        result = runner.execute(self.qa.origin, case, self.progress.append, allow_writes=writes,
                                frame=self.frame, stopping=stopping)
        self.assertEqual(result["steps"], self.progress)
        self.assertEqual(result["case_id"], "article")
        for i, record in enumerate(self.progress, 1):
            self.assertEqual((record["method"], record["index"], record["action"]),
                             ("UI", i, case["steps"][i - 1]["action"]))
        return result

    def test_form_actions_masked_screenshots_and_live_progress_while_saving(self):
        result = self.run_editor(
            ui("expect_url", path="/edit"), ui("expect_visible", "#draft"),
            ui("fill", "#draft", "sample-article"), ui("expect_value", "#draft", "sample-article"),
            ui("select", "#size", "large"), ui("check", "#public"), ui("uncheck", "#public"),
            ui("click", "#save"), ui("expect_text", "#result", "saved"), writes=True)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(self.qa.writes, [b"sample-article|large|false"])
        self.assertTrue(self.qa.painted.is_set())
        self.assertEqual(len(self.progress), 10)
        metadata = [meta for meta, _ in self.frames]
        self.assertNotIn("sample-article", str((metadata, result)))
        self.assertEqual([m["step"] for m in metadata if m["phase"] == "after"], list(range(1, 11)))
        self.assertEqual(metadata[-1]["result"], "passed")
        self.assertTrue(any(m["phase"] == "before" and m["step"] == 9 for m in metadata))
        jpeg = next(blob for m, blob in self.frames if m["step"] == 4 and m["phase"] == "after")
        self.assertLessEqual(len(jpeg), 1024 * 1024)
        with Image.open(BytesIO(jpeg)) as view:
            self.assertEqual(view.format, "JPEG")
            # The header is visible but the field interior is covered, even after filling.
            marker = view.getpixel((view.width // 2, view.height // 40))
            field = view.getpixel((view.width // 3, 15 * view.height // 100))
            self.assertGreater(marker[1], 230)
            for actual, expected in zip(field, (100, 116, 139)):
                self.assertAlmostEqual(actual, expected, delta=10)

    def test_assertion_failure_ends_case_before_later_write(self):
        with patch.object(runner, "ASSERT_SECONDS", 0.9):
            result = self.run_editor(ui("expect_text", "#result", "Published"),
                                     ui("click", "#save"), ui("expect_visible", "#result"), writes=True)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(len(self.progress), 2)
        self.assertEqual(self.progress[-1]["status"], "failed")
        self.assertFalse(self.qa.writes)
        meta, jpeg = self.frames[-1]
        self.assertEqual((meta["step"], meta["phase"], meta["result"]), (2, "after", "failed"))
        self.assertTrue(jpeg)

    def test_read_only_workflow_cannot_submit_the_form(self):
        result = self.run_editor(ui("click", "#save"), ui("expect_text", "#result", "saved"))
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("/edit", self.qa.calls)
        self.assertFalse(self.qa.writes)

    def test_navigation_stays_on_the_approved_origin(self):
        result = self.run_editor(ui("click", "#other"), ui("expect_visible", "#draft"), writes=True)
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("/edit", self.qa.calls)
        self.assertFalse(self.other.calls)

    def test_interruption_cancels_subsequent_actions(self):
        with self.assertRaises(InterruptedError):
            self.run_editor(ui("click", "#save"), ui("expect_visible", "#result"), writes=True,
                            stopping=lambda: bool(self.progress))
        self.assertEqual(len(self.progress), 1)
        self.assertEqual(self.progress[0]["status"], "passed")
        self.assertFalse(self.qa.writes)
