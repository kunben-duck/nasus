"""One interactive, non-persistent browser per project and target origin.

Only the browser manages sign-in. The local task stores a window reference, never a
browser profile, authentication material, callback URL or captured login screen.
"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
import os
from threading import Lock, Thread
from typing import Literal
from urllib.parse import parse_qsl

from pydantic import Field

from . import browser_runtime, cycle_ui
from .cycle_login_state import LoginRequired, diagnostic
from .design import Contract
from .storage import Conflict, new_id

_HEADLESS = False
_EXPIRED = diagnostic("window_closed")["message"]
_CLOSED = {"failed", "expired"}
_CHECK = "请在专用窗口完成登录，回到被测系统的业务页面后再确认。"
_IDLE = """<!doctype html><meta charset="utf-8"><title>nasus · 测试专用窗口</title>
<body style="font:18px system-ui;text-align:center;color:#23364a;margin-top:24vh">
<h2>nasus · 已确认登录</h2>请保留此窗口，回到 nasus 继续。<p>关闭窗口将结束本次登录。</p></body>"""


async def _parked(route):
    """The dedicated tab must remain blank between uses by its owner."""
    await route.abort()


async def _park(page):
    """Install the idle guard only on the dedicated empty tab."""
    await page.context.route("**/*", _parked)
    await page.goto("about:blank", wait_until="load", timeout=5000)
    if page.url != "about:blank" or len(page.context.pages) != 1:
        raise LoginRequired("park_failed")
    await page.set_content(_IDLE, timeout=3000)
    if page.is_closed() or page.url != "about:blank" or len(page.context.pages) != 1:
        raise LoginRequired("park_failed")


class LoginCommand(Contract):
    action: Literal["status", "open", "confirm", "forget"]
    url: str = Field(min_length=1, max_length=2048)
    login_id: str = Field(default="", max_length=100)


def entry(url):
    try:
        origin, path = cycle_ui.entry_url(url)
        # Accept a stable business entry, not a URL copied from an IdP callback.
        for part in path.split("#"):
            query = part.partition("?")[2]
            for name, _ in parse_qsl(query, keep_blank_values=True, max_num_fields=100):
                if name.lower() in {"code", "state", "ticket", "samlresponse", "samlrequest",
                                     "relaystate", "session_state", "authcode", "assertion"}:
                    raise ValueError
        return origin, path
    except ValueError:
        raise Conflict("请填写真实业务入口，移除登录回调参数、账号和凭据。") from None


async def _launch(playwright, path, stack):
    return await browser_runtime.launch(playwright, manual=path, stack=stack, headless=_HEADLESS)


@dataclass
class _Window:
    origin: str
    browser_path: str = ""
    failure: dict | None = None
    identifier: str = field(default_factory=new_id)
    state: str = "opening"
    message: str = "正在打开独立的登录窗口。"
    stack: AsyncExitStack = field(default_factory=AsyncExitStack)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    page: object = None
    opener: asyncio.Task | None = None
    driver_ready: bool = False
    issue: dict | None = None
    rebind: bool = False
    path: str = field(default="/", repr=False)
    confirmed_entry: str = field(default="", repr=False)
    closed: asyncio.Event = field(default_factory=asyncio.Event)

    def view(self):
        detail = self.failure or dict(message=self.message)
        if self.issue and not self.failure:
            detail.update(diagnostic=self.issue, message=self.issue["message"])
        return dict(state=self.state, login_id=self.identifier, **detail)

    def notice(self, item):
        if self.state == "ready":
            self.issue = diagnostic(**item)

    async def hand_back(self, exc):
        """Keep this same tab interactive. No task can reuse it until the user confirms."""
        if self.state in _CLOSED:
            return
        page = self.page
        if not page or page.is_closed():
            await self.expire()
            return
        self.rebind = self.rebind or self.state == "ready"
        self.state = "pending"
        self.issue = diagnostic(**exc.diagnostic)
        self.message = _CHECK
        # The owner no longer has page listeners. Remove the idle network
        # guard as well, including after a failed HTTP probe on a parked tab.
        try:
            await page.context.unroute("**/*", _parked)
            if page.url == "about:blank":
                from html import escape
                link = escape(self.origin + self.path, quote=True)
                await page.set_content(
                    '<!doctype html><meta charset=utf-8><title>nasus · 等待登录</title>'
                    '<h2>请核对登录状态</h2><a href="' + link + '">返回被测系统登录</a>'
                    '<p>回到业务页后，请在 nasus 确认登录。</p>', timeout=3000)
        except Exception:
            if self.state not in _CLOSED:
                self.issue = diagnostic("park_failed", phase="idle")

    async def expire(self, message=_EXPIRED, *, failure=None):
        if self.state in _CLOSED:
            if self.opener is not asyncio.current_task():
                await self.closed.wait()
            return
        # Keep only the public diagnostic, never the driver's traceback or request details.
        self.issue = None if failure else diagnostic("window_closed")
        self.failure = failure.detail() if failure else None
        self.state = "failed" if failure else "expired"
        self.message = failure.message if failure else message
        try:
            if self.opener and self.opener is not asyncio.current_task() and not self.opener.done():
                # Do not cancel Playwright's __aenter__ between spawning the
                # driver and registering its cleanup on the exit stack.
                if self.driver_ready:
                    self.opener.cancel()
                await asyncio.gather(self.opener, return_exceptions=True)
            with suppress(Exception):
                await self.stack.aclose()
        finally:
            self.page = None
            self.closed.set()

    def _disconnected(self, _page):
        if self.state == "opening":
            issue = browser_runtime.Failure("page", "closed", "专用窗口在加载前已关闭。",
                                            "请保持窗口打开，检查本机浏览器策略或改选其他浏览器。")
            asyncio.create_task(self.expire(failure=issue))
        elif self.state not in _CLOSED:
            asyncio.create_task(self.expire())

    async def open(self, path):
        self.path = path
        stage = "driver"
        try:
            if self.state in _CLOSED:
                return
            pw = await browser_runtime.driver(self.stack)
            self.driver_ready = True
            if self.state in _CLOSED:
                return
            stage = "launch"
            opened = await _launch(pw, self.browser_path, self.stack)
            self.page = opened.page
            self.page.on("close", self._disconnected)
            self.page.on("crash", self._disconnected)
            stage = "navigation"
            await self.page.goto(self.origin + path, wait_until="commit", timeout=30000)
            if self.state == "opening":
                self.state, self.message = "pending", _CHECK
        except Exception as exc:
            # An IdP may start its own navigation before goto commits.
            # Keep a live web document for the owner, but still diagnose an
            # actual startup failure (no document, DNS, TLS or driver error).
            if (stage == "navigation" and self.state == "opening" and not self.page.is_closed()
                    and isinstance(self.page.url, str) and self.page.url.startswith(("https://", "http://"))):
                await self.hand_back(LoginRequired("navigation_failed", phase="open", write_uncertain=False))
                return
            await self.expire(failure=browser_runtime.diagnose(stage, exc))

    async def confirm(self):
        from . import cycle_login_ui
        async with self.lock:
            if self.state == "ready":
                return
            if self.state != "pending":
                raise Conflict(_CHECK)
            page = self.page
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=3000)
                if len(page.context.pages) != 1 or await cycle_login_ui.is_login(page, self.origin):
                    raise Conflict(_CHECK)
                landing = page.url
                if entry(landing)[0] != self.origin:
                    raise Conflict(_CHECK)
            except Exception:
                raise Conflict(_CHECK) from None
            try:
                await _park(page)
                if self.state != "pending" or page.is_closed():
                    raise LoginRequired()
                if self.rebind:
                    # A new grant on the same page cannot silently resume
                    # another run that holds the previous login identifier.
                    self.identifier, self.rebind = new_id(), False
                # Retain only the clean business path confirmed in this
                # window, never an SSO query, callback or browser state.
                self.confirmed_entry = landing if "?" not in landing else ""
                self.issue = None
                self.state = "ready"
                self.message = "已确认登录。请保留专用窗口，关闭后需要重新登录。"
            except Exception:
                error = LoginRequired("park_failed", phase="confirm")
                await self.hand_back(error)
                raise Conflict(_EXPIRED if self.state in _CLOSED else str(error)) from None


class LoginManager:
    """Keep Playwright on its own event loop, independent of FastAPI and cycle workers."""
    def __init__(self, browser_path=None):
        self._browser_path = browser_path
        self._windows = {}
        self._lock = Lock()
        self._loop = None
        self._closed = False

    def _submit(self, function, *args):
        with self._lock:
            if self._closed:
                raise LoginRequired()
            if not self._loop:
                # Windows browser drivers require a subprocess-capable loop.
                self._loop = asyncio.ProactorEventLoop() if os.name == "nt" else asyncio.new_event_loop()
                self._thread = Thread(target=self._loop.run_forever, daemon=True, name="nasus-login")
                self._thread.start()
            pending = asyncio.run_coroutine_threadsafe(function(*args), self._loop)
        return pending.result()

    def command(self, project, action, url, login_id=""):
        origin, path = entry(url)
        selected = self._browser_path() if action == "open" and self._browser_path else ""
        return self._submit(self._command, (project, origin), action, path, login_id, selected)

    async def _command(self, key, action, path, identifier, selected):
        window = self._windows.get(key)
        if window and action == "open" and window.state in _CLOSED:
            await window.closed.wait()
            window = self._windows.get(key)
        if self._closed:
            raise Conflict("nasus 正在退出。")
        if action == "open" and (not window or window.state in _CLOSED):
            window = self._windows[key] = _Window(key[1], browser_path=selected)
            window.opener = asyncio.create_task(window.open(path))
        elif action in ("confirm", "forget"):
            if not window or window.identifier != identifier:
                raise Conflict("登录窗口已变更，请重新检查当前登录状态。")
            if action == "forget":
                await window.expire()
                if self._windows.get(key) is window:
                    self._windows.pop(key)
                window = None
            else:
                await window.confirm()
        return window.view() if window else dict(state="none", login_id="", message="尚未登录。")

    def require(self, project, origin, login_id):
        # Memory check only. Never wait for a browser operation under a DB lock.
        window = self._windows.get((project, origin))
        if self._closed or not window or window.state in _CLOSED:
            raise LoginRequired("window_closed", write_uncertain=False)
        if window.identifier != login_id:
            raise LoginRequired("window_changed", write_uncertain=False)
        if window.state != "ready":
            if window.issue:
                raise LoginRequired(**{**window.issue, "write_uncertain": False})
            raise LoginRequired("not_confirmed", write_uncertain=False)

    async def _use(self, cycle, action):
        key = cycle["project_id"], cycle["origin"]
        identifier = cycle["_login_id"]
        self.require(*key, identifier)
        window = self._windows[key]
        async with window.lock:
            self.require(*key, identifier)
            page = window.page
            try:
                if page.is_closed():
                    raise LoginRequired("window_closed", write_uncertain=False)
                if len(page.context.pages) != 1:
                    raise LoginRequired("extra_tabs", write_uncertain=False)
                if page.url != "about:blank":
                    raise LoginRequired("tab_changed", write_uncertain=False)
                window.issue = None
                return await action(page)
            except LoginRequired as exc:
                await window.hand_back(exc)
                raise
            except Exception:
                if page.is_closed() or window.state != "ready":
                    raise LoginRequired("window_closed") from None
                raise

    def execute_ui(self, cycle, case, progress, *, frame, stopping):
        from . import cycle_login_ui

        async def run(page):
            owner = self._windows[cycle["project_id"], cycle["origin"]]
            return await cycle_login_ui.execute(page, cycle["origin"], case, progress,
                                                allow_writes=cycle["allow_writes"], frame=frame, stopping=stopping,
                                                notice=owner.notice, confirmed_entry=(
                                                    owner.confirmed_entry if case.get("entry_path") == owner.path else ""))
        return self._submit(self._use, cycle, run)

    def _fetch(self, cycle, step):
        from . import cycle_login_http
        return self._submit(self._use, cycle, lambda page: cycle_login_http.request(
            page.context, cycle["origin"], step))

    def execute_http(self, cycle, case, progress):
        from . import cycle_login_http
        return cycle_login_http.execute(lambda step: self._fetch(cycle, step), cycle["origin"], case,
                                        progress, allow_writes=cycle["allow_writes"])

    def read_build(self, cycle):
        from . import cycle_login_http
        return cycle_login_http.read_build(lambda step: self._fetch(cycle, step), cycle["origin"],
                                           cycle["build_path"], cycle["build_field"])

    async def _shutdown(self):
        await asyncio.gather(*(w.expire() for w in list(self._windows.values())), return_exceptions=True)
        self._windows.clear()

    def close(self):
        with self._lock:
            self._closed = True
            if not self._loop or not self._loop.is_running():
                return
            pending = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
        with suppress(Exception):
            pending.result(timeout=6)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=2)
        if not self._thread.is_alive():
            self._loop.close()
