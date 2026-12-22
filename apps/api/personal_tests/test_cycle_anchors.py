"""Exercise document fragment navigation in a disposable browser and HTTP fixture."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_intent, cycle_ui_runner as runner


TITLE = "构建持续演进的系统画像"
SECTION = f'<section id="system-image"><h2>{TITLE}</h2></section>'
SPACER = '<div style="height:1400px"></div>'


class Pages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append(self.path)
        data = ('<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">'
                + self.server.pages.get(self.path, "")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(data)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium")
class AnchorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Pages))
        Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"

    def check(self, content, *, href="/welcome#system-image", location=None, name="系统画像",
              expected=TITLE, reason="", manual="", delay="", visible=False, unverified=False):
        # Simulate a router which updates the URL and mounts the new DOM without
        # triggering the browser's native jump to a fragment.
        behavior = ""
        if location:
            behavior = f"""<script>
                document.querySelector('a').onclick = event => {{
                  event.preventDefault();
                  history.pushState(null, '', '{location}');
                  document.body.replaceChildren(document.querySelector('template').content);
                  {delay}
                }};
            </script><template>{content}</template>"""
        self.server.calls = []
        self.server.pages = {"/login": f'<a href="{href}">{name}</a>' + behavior, "/welcome": content}
        if manual:
            steps = [dict(method="UI", action="open", path="/login"),
                     dict(method="UI", action="click", selector="a"),
                     dict(method="UI", action="expect_text", selector=manual, value=expected)]
            case = dict(case_id="navigation", steps=steps)
        else:
            outcome = f"“{expected}”可见" if visible else f"页面显示“{expected}”"
            source = dict(steps=[dict(action=f"点击“{name}”链接", expected=outcome)])
            case = dict(case_id="navigation", auto_ui=True, entry_path="/login", content=source,
                        steps=cycle_intent.plan(source, "/login"))
        records, frames = [], []
        with patch.object(runner, "ASSERT_SECONDS", 0.55):
            result = runner.execute(self.origin, case, records.append, allow_writes=False,
                                    frame=lambda meta, jpeg: frames.append((meta, bool(jpeg))), stopping=lambda: False)
        self.assertEqual(self.server.calls, ["/login"] if location else ["/login", "/welcome"])
        self.assertEqual(result["steps"], records)
        self.assertEqual([item["status"] for item in records[:2]], ["passed", "passed"], result)
        self.assertEqual(result["status"], "unverified" if unverified else "failed" if reason else "passed", result)
        self.assertEqual(records[-1]["action"], "expect_visible" if visible else "expect_text")
        self.assertIn(reason, records[-1]["actual"])
        self.assertTrue(frames[-1][1])
        self.assertNotIn("private-data", str((result, frames)))
        if not manual:
            self.assertEqual(records[-1]["source_step"], 1)

    def test_route_change_without_scroll_fails_on_the_text_assertion(self):
        self.check(SPACER + SECTION, location="/welcome#system-image", reason="视口")
        self.check(SPACER + '<section id="quality-loop"><h2>建立质量闭环</h2></section>',
                   location="/welcome#quality-loop", href="/welcome#quality-loop", name="质量闭环",
                   expected="建立质量闭环", reason="视口")

    def test_native_scroll_and_delayed_app_scroll_are_observed(self):
        self.check(SPACER + SECTION)
        self.check(SPACER + SECTION, location="/welcome#system-image",
                   delay="setTimeout(() => document.querySelector('section').scrollIntoView(), 220)")

    def test_visible_duplicate_elsewhere_and_clipped_text_cannot_pass(self):
        self.check(f'<h2>{TITLE}</h2><section id="system-image">其他模块</section>', reason="预期文本")
        self.check(f'<section id="system-image">{SPACER}<p>{TITLE}</p></section>', reason="视口")
        self.check(f'<section id="system-image" style="overflow:hidden;height:20px">'
                   f'<h2 style="margin-top:100px">{TITLE}</h2></section>', reason="视口")

    def test_route_and_hash_must_match_without_echoing_either(self):
        self.check(SECTION, location="/private-data#system-image", reason="路径")
        self.check(SECTION, location="/welcome#private-data", reason="锚点")
        self.check(f"<h2>{TITLE}</h2>", reason="锚点")

    def test_hash_routes_and_plain_links_retain_page_text_semantics(self):
        for href in ("/welcome#/dashboard", "/welcome#!/dashboard", "/welcome"):
            with self.subTest(href=href):
                self.check(SPACER + SECTION, href=href)

    def test_encoded_fragment_and_inline_markup(self):
        self.check('<section id="质量闭环"><h2>建立<b>质量闭环</b></h2></section>',
                   href="/welcome#%E8%B4%A8%E9%87%8F%E9%97%AD%E7%8E%AF", name="质量闭环", expected="建立质量闭环")

    def test_manual_body_contains_is_scoped_only_after_document_fragment_clicks(self):
        self.check(SPACER + SECTION, location="/welcome#system-image", manual="body", reason="视口")
        self.check(SECTION, expected="持续演进", manual="body")

    def test_text_visibility_requires_the_text_itself_to_be_in_view(self):
        self.check(f'<section id="system-image" style="padding-top:1300px">{TITLE}</section>',
                   visible=True, reason="视口")
        self.check(SECTION, visible=True)

    def test_ambiguous_anchor_and_sensitive_manual_target_are_unverified(self):
        self.check(SECTION * 2, reason="唯一", unverified=True)
        self.check(f'<section id="system-image"><output name="secret">{TITLE}</output></section>',
                   manual="output", reason="敏感", unverified=True)
        self.check(f'<section id="system-image"><h2 data-nasus-mask>{TITLE}</h2></section>', reason="预期文本")
