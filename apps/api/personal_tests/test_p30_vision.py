"""Visual comparisons in disposable Chromium documents. No network or external model."""
from io import BytesIO
import os
import unittest
from unittest.mock import patch

from PIL import Image

from apps.api.app.personal import cycle_ui_runner as runner, cycle_ui_vision as vision


class Unavailable(unittest.TestCase):
    def test_missing_frame_never_confirms_a_change_or_generates_an_image(self):
        self.assertFalse(any(vision.compare(None, None).values()))
        self.assertIsNone(vision.pair(None, None))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class VisualState(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(
            "http://127.0.0.1:8264", True, lambda: False, None))
        await self.page.route("http://127.0.0.1:8264/", lambda route: route.fulfill(body="<main></main>"))
        await self.page.goto("http://127.0.0.1:8264/#/home")

    async def frame(self):
        frame = await vision.capture(self.page, self.scope)
        self.assertIsNotNone(frame)
        return frame

    async def test_exweb_title_change_with_no_dom_marker_or_layout_change(self):
        await self.page.set_content("""<main><button>新建会话</button>
          <h1 class=chat-title>上次会话</h1><textarea aria-label="问题"></textarea></main>""")
        before = await self.frame()
        self.assertFalse(vision.compare(before, await self.frame())["changed"])
        await self.page.evaluate("document.querySelector('h1').textContent='新对话'")
        after = await self.frame()
        result = vision.compare(before, after)
        self.assertTrue(result["available"] and result["changed"] and result["title_changed"])
        self.assertFalse(result["layout_changed"])
        self.assertTrue(result["editor_visible"])
        self.assertTrue(all(type(value) is bool for value in result.values()))
        self.assertNotEqual(vision.pair(before, after), vision.pair(before, before))

    async def test_visual_but_not_textual_change_and_disabled_editor(self):
        await self.page.set_content("""<main><section style="background:#f00;height:140px"></section>
            <textarea disabled></textarea></main>""")
        before = await self.frame()
        await self.page.evaluate("document.querySelector('section').style.background = '#0f0'")
        after = await self.frame()
        diff = vision.compare(before, after)
        self.assertTrue(diff["body_changed"] and diff["changed"])
        self.assertFalse(diff["editor_visible"] or diff["layout_changed"] or diff["title_changed"])
        await self.page.evaluate("document.querySelector('textarea').disabled=false")
        enabled = vision.compare(after, await self.frame())
        self.assertTrue(enabled["editor_visible"] and enabled["layout_changed"])

    async def test_private_data_is_masked_and_pixels_never_appear_in_model_pair(self):
        await self.page.set_content("""<aside>private-name</aside><main>
          <textarea>private-question</textarea><section data-role=assistant>private-answer</section>
          <div data-nasus-mask>private-data</div></main>""")
        before = await self.frame()
        await self.page.evaluate("""() => {
            document.querySelector('textarea').value='different';
            for (const el of document.querySelectorAll('aside,section,div')) el.textContent='different';
        }""")
        after = await self.frame()
        self.assertFalse(vision.compare(before, after)["changed"])
        png = vision.pair(before, after)
        self.assertEqual(png, vision.pair(before, before))
        self.assertNotIn(b"private-", png)
        with Image.open(BytesIO(png)) as diagram:
            self.assertEqual(diagram.size, (544, 216))
            self.assertFalse(diagram.info)
            self.assertLessEqual(len(diagram.getcolors()), 6)

    async def test_skip_login_unapproved_origin_and_oversized_capture(self):
        with patch.object(self.page, "screenshot") as shot:
            await self.page.set_content("<input type=password>")
            self.assertIsNone(await vision.capture(self.page, self.scope))
            await self.page.set_content("<main>Test</main>")
            await self.page.evaluate("location.hash='/login'")
            self.assertIsNone(await vision.capture(self.page, self.scope))
            await self.page.evaluate("location.hash='/home'")
            with patch.object(self.scope, "on_target", return_value=False):
                self.assertIsNone(await vision.capture(self.page, self.scope))
            with patch.object(vision, "_MAX_PIXELS", 128):
                self.assertIsNone(await vision.capture(self.page, self.scope))
            shot.assert_not_called()

    async def test_drop_frame_after_dom_or_login_transition_during_capture(self):
        screenshot = self.page.screenshot

        async def switch(**kwargs):
            result = await screenshot(**kwargs)
            await self.page.evaluate("location.hash='/login'")
            return result

        with patch.object(self.page, "screenshot", side_effect=switch):
            self.assertIsNone(await vision.capture(self.page, self.scope))

    async def test_resizing_alone_never_counts_as_a_transition(self):
        before = await self.frame()
        await self.page.set_viewport_size({"width": 600, "height": 400})
        after = await self.frame()
        self.assertFalse(vision.compare(before, after)["available"])
        self.assertFalse(vision.compare(before, after)["changed"])
        self.assertIsNone(vision.pair(before, after))
