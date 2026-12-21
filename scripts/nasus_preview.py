"""Optional, write-only step reporter for a local synchronous Playwright test.

Use Preview.prompt() in your test, or run this file to verify pairing on an
in-memory example page. Never put pairing credentials in command arguments.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager, suppress
from getpass import getpass
from http.client import HTTPConnection, HTTPException
import json
import re


class PreviewError(RuntimeError):
    """The local monitor could not accept a step."""


class Preview:
    def __init__(self, pairing: str, *, mask=()):
        try:
            data = json.loads(pairing)
            address = re.fullmatch(r"http://127\.0\.0\.1:([1-9]\d{0,4})", data["origin"])
            if not address or int(address[1]) > 65535:
                raise ValueError
            if not all(re.fullmatch(r"[0-9a-f]{32}", data[k]) for k in ("task", "id")):
                raise ValueError
            if not re.fullmatch(r"[0-9a-f]{64}", data["token"]):
                raise ValueError
        except (TypeError, KeyError, ValueError, RecursionError):
            raise PreviewError("配对信息无效，请从本机 nasus 重新复制。") from None
        self._port = int(address[1])
        self._token = data["token"]
        self._path = f"/preview/v1/tasks/{data['task']}/browser/{data['id']}"
        self._index = 0
        self._failed = False
        self._mask = ("input[type=password]", *mask)

    @classmethod
    def prompt(cls, *, mask=()):
        return cls(getpass("粘贴本机 nasus 的 Playwright 配对信息（输入不回显） "), mask=mask)

    def _send(self, action, assertion="", result="info", *, image=None, end=False):
        if not self._token:
            raise PreviewError("预览连接已关闭。")
        body = dict(index=self._index + 1, action=action, assertion=assertion, result=result, end=end)
        if image:
            body["image"] = base64.b64encode(image).decode("ascii")
        # Fixed loopback destination. No environment proxy, redirects or global session cookie.
        client = HTTPConnection("127.0.0.1", self._port, timeout=5)
        try:
            client.request("POST", self._path, body=json.dumps(body).encode(), headers={
                "Content-Type": "application/json", "X-Nasus-Preview": self._token,
            })
            response = client.getresponse()
            if response.status != 200 or json.loads(response.read(256)) != {"ok": True}:
                raise PreviewError(f"预览未接收步骤（HTTP {response.status}），请检查配对、帧大小或有效期。")
            self._index += 1
            self._failed |= result == "failed"
        except (OSError, HTTPException, ValueError):
            raise PreviewError("本机预览连接中断，未重发测试操作。") from None
        finally:
            client.close()

    def capture(self, page, action, *, assertion="", result="info"):
        """Send a single viewport screenshot. Include extra sensitive selectors in mask."""
        try:
            image = page.screenshot(type="jpeg", quality=65, scale="css", timeout=4000,
                                    mask=[page.locator(selector) for selector in self._mask])
        except Exception:
            # Never retry without masks or record an exception containing page data.
            image = None
        if not image or len(image) > 1024 * 1024:
            action = action[:212] + "（截图不可用或超过 1 MiB）"
            image = None
        self._send(action, assertion, result, image=image)

    @contextmanager
    def step(self, page, action, *, assertion=""):
        """Wrap the actual action/assertion, retaining the test's original exception."""
        self._send("开始 · " + action[:230])
        try:
            yield
        except Exception as exc:
            with suppress(PreviewError):
                self.capture(page, action, assertion=assertion if isinstance(exc, AssertionError) else "步骤异常，未完成验证",
                             result="failed")
            raise
        else:
            self.capture(page, action, assertion=assertion, result="passed" if assertion else "info")

    def close(self, *, interrupted=False):
        if self._token:
            try:
                self._send("测试中断" if interrupted else "步骤采集结束",
                           result="failed" if interrupted and not self._failed else "info", end=True)
            finally:
                self._token = ""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            with suppress(PreviewError):
                self.close(interrupted=True)
        else:
            self.close()


def example():
    """Pairing check only. Does not exercise a user's project or access remote pages."""
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as runtime, Preview.prompt() as preview:
        browser = runtime.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 900, "height": 540})
            page.set_content("""<h1>nasus · Local pairing check</h1>
                <label>Title <input maxlength="80"></label>""")
            title = page.get_by_label("Title")
            preview.capture(page, "本机连接示例 · 打开离线表单")
            with preview.step(page, "本机连接示例 · 输入标题", assertion="回读标题与输入一致"):
                title.fill("nasus")
                expect(title).to_have_value("nasus")
        finally:
            browser.close()


if __name__ == "__main__":
    example()
