"""Opt-in control screenshots on a disposable local Chromium document."""
from io import BytesIO
import os
import unittest
from unittest.mock import patch

from PIL import Image

from apps.api.app.personal import cycle_ui_runner as runner, cycle_ui_vision as vision


CHAT = """<main><button data-testid=new-chat>+</button><h1 data-testid=session-title>上次会话</h1>
    <textarea data-testid=chat-input></textarea><button id=send style="background:#3467ab" title="发送">➤</button>
    <div data-testid=agent-trigger>🤖</div></main>"""


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class ControlScreenshots(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(
            "http://127.0.0.1:8264", True, lambda: False, None))
        await self.page.route("http://127.0.0.1:8264/", lambda route: route.fulfill(
            body="<meta charset=utf-8>" + CHAT, content_type="text/html"))
        await self.page.goto("http://127.0.0.1:8264/#/home")

    async def capture(self):
        return await vision.capture(self.page, self.scope, pixels=True)

    async def test_opt_in_only_and_true_pixels_for_approved_controls(self):
        with patch.object(vision, "_pixels", wraps=vision._pixels) as pixels:
            local = await vision.capture(self.page, self.scope)
            self.assertIsNone(local.pixels)
            self.assertIsNone(vision.screenshot_pair(local, local))
            pixels.assert_not_awaited()
        before = await self.capture()
        self.assertIsNone(vision.screenshot_pair(local, before))
        self.assertEqual(vision.pair(local, local), vision.pair(before, before))
        self.assertNotIn("pixels", vision.compare(before, before))
        await self.page.evaluate("document.getElementById('send').style.background = '#AB6745'")
        after = await self.capture()
        data = vision.screenshot_pair(before, after)
        self.assertIsNotNone(data)
        self.assertLessEqual(len(data), 256 * 1024)
        self.assertNotEqual(data, vision.pair(before, after))
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertFalse(image.info)
            colors = dict((c, n) for n, c in image.getcolors(99999))
            for color in ((52, 103, 171), (171, 103, 69)):
                self.assertGreater(colors[color], 50)
        with patch.object(vision, "_PAIR_LIMIT", len(data)-1):
            self.assertIsNone(vision.screenshot_pair(before, after))

    async def test_private_areas_never_contribute_pixels_or_text(self):
        await self.page.set_content(CHAT + """<aside><button>发送</button></aside>
          <section data-role=assistant><button>发送</button></section>
          <div data-nasus-mask><button>知识问答</button></div>
          <div class=user-message>private-query</div><canvas width=30 height=30></canvas>
          <button aria-label="发送">private-button</button>
          <button aria-label="密码">发送</button><button><span>发送</span></button>
          <style>textarea::placeholder {color:red} #send::before {content:attr(data-secret)}</style>""")
        await self.page.evaluate("""() => {
            document.querySelector('textarea').placeholder = 'private-1';
            document.querySelector('#send').dataset.secret = 'private-1';
        }""")
        before = await self.capture()
        await self.page.evaluate("""() => {
            document.querySelector('textarea').placeholder = 'private-2';
            document.querySelector('#send').dataset.secret = 'private-2';
            for (const el of document.querySelectorAll('body > button,aside *,section *,[data-nasus-mask] *,canvas,'+
                                                       'h1,.user-message')) el.style.background = '#ff00ff';
            document.querySelector('h1').textContent = '新对话';
        }""")
        after = await self.capture()
        self.assertTrue(vision.compare(before, after)["title_changed"])
        self.assertTrue(before.pixels and after.pixels)
        self.assertEqual(before.pixels, after.pixels)
        self.assertNotIn(b"private-", vision.screenshot_pair(before, after))

    async def test_ambiguous_or_obscured_page_falls_back_to_local_comparison(self):
        for extra in ("<textarea></textarea>", "<iframe srcdoc='private'></iframe>",
                      "<div role=dialog>private</div>", "<style>textarea{position:absolute;top:0;left:0}</style>"
                      "<span style='pointer-events:none;position:fixed;top:0;left:0'>private</span>"):
            with self.subTest(extra=extra):
                await self.page.set_content(CHAT + extra)
                frame = await self.capture()
                self.assertIsNotNone(frame)
                self.assertIsNone(vision.screenshot_pair(frame, frame))
                self.assertTrue(vision.compare(frame, frame)["available"])
        await self.page.set_content(CHAT)
        await self.page.locator("textarea").fill("private-draft")
        self.assertIsNone((await self.capture()).pixels)

    async def test_detect_transient_caption_and_failed_mask_even_if_layout_is_unchanged(self):
        shot = self.page.screenshot

        async def swap(**kwargs):
            if "style" not in kwargs:
                return await shot(**kwargs)
            button = self.page.locator("#send")
            await button.evaluate("el => el.textContent = 'private'")
            data = await shot(**kwargs)
            await button.evaluate("el => el.textContent = '➤'")
            return data

        with patch.object(self.page, "screenshot", side_effect=swap):
            self.assertIsNone((await self.capture()).pixels)
        with patch.object(vision, "_HIDE", ""):
            self.assertIsNone((await self.capture()).pixels)

    async def test_login_and_navigation_reject_pixels(self):
        await self.page.set_content(CHAT + "<input type=password>")
        with patch.object(self.page, "screenshot") as shot:
            self.assertIsNone(await self.capture())
            shot.assert_not_called()
        await self.page.set_content(CHAT)
        shot = self.page.screenshot

        async def change(**kwargs):
            data = await shot(**kwargs)
            if "style" in kwargs:
                await self.page.evaluate("location.hash='/different'")
            return data

        with patch.object(self.page, "screenshot", side_effect=change):
            self.assertIsNone(await self.capture())
