"""Run a reviewed case in the dedicated tab the local user has just approved."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import re
from time import monotonic
from urllib.parse import unquote

import httpx

from . import cycle_login, cycle_ui_runner as runner
from .cycle_login import LoginRequired
from .storage import Conflict


_LOGIN_ROUTE = re.compile(
    r"(?:^|[/#!])(?:log[-_]?in|sign[-_]?in|loginpage|sso|saml2?|oauth2?|authorize|"
    r"j_spring_security_check|authenticate|auth|mfa|2fa|captcha)(?=[/?#.;]|$)", re.I)
_LOGIN_FORM = (
    'input[type=password],input[autocomplete~=current-password],input[autocomplete~=one-time-code],'
    'input[autocomplete~=username],input[name*=captcha i],form[action*=login i],'
    'iframe[src*=login i],iframe[src*=signin i],iframe[src*=sso i]')
_LOGIN_PROMPT = re.compile(
    r"^(?:请(?:先|重新)?登[录陆](?:后.*|账号)?|重新登[录陆]|(?:统一身份认证|统一认证|单点|扫码|账号|密码|账户)?登[录陆]|"
    r"(?:用户)?(?:登录|会话|认证)(?:状态)?已?(?:超时|失效|过期).*|统一身份认证|"
    r"(?:please )?(?:sign in|log ?in)(?: again| to continue)?|(?:your )?session (?:has )?expired)[。！.!]?$", re.I)
_CHALLENGE = re.compile(
    br"""<(?:input\b[^>]{0,512}(?:type\s*=\s*["']?password|autocomplete\s*=\s*["']?one-time-code)"""
    br"""|form\b[^>]{0,512}action\s*=\s*[^>]{0,200}(?:login|signin))""", re.I)


def _login_route(url):
    return bool(_LOGIN_ROUTE.search(url.path) or _LOGIN_ROUTE.search(unquote(url.fragment)))


async def is_login(page, origin):
    """Inspect only origin, route and presence of sign-in controls. Never read their values."""
    from playwright.async_api import Error

    try:
        if page.is_closed():
            return True
        url = httpx.URL(page.url)
        if cycle_login.entry(page.url)[0] != origin or _login_route(url):
            return True
        controls = page.locator(_LOGIN_FORM).or_(page.get_by_text(_LOGIN_PROMPT))
        async with asyncio.timeout(2):
            return bool(await controls.filter(visible=True).count())
    except (TimeoutError, Error, Conflict, ValueError, httpx.InvalidURL):
        # Do not approve or record a page whose identity cannot be established.
        return True


class _Traffic(runner._Traffic):
    """Detect session expiry passively, without fetching or fulfilling any request."""

    def __init__(self, page, origin, writes, stopping):
        super().__init__(origin, writes, stopping)
        self.page = page
        self.origin = origin
        self.expired = False
        self.probes = set()

    def check(self):
        if self.expired or self.page.is_closed():
            raise LoginRequired()
        super().check()

    def navigation(self, frame):
        if frame == self.page.main_frame and (not self.on_target(frame.url) or _login_route(httpx.URL(frame.url))):
            self.expired = True

    async def check_page(self, page):
        self.check()
        if page.url != "about:blank" and await is_login(page, self.origin):
            self.expired = True
        self.check()

    def watch(self, request):
        # Include initial session probes. Dependencies on other origins use
        # independent authentication and cannot invalidate this login.
        return request.resource_type in {"xhr", "fetch"} and self.on_target(request.url)

    def response(self, response):
        super().response(response)
        req = response.request
        if not self.on_target(req.url):
            return
        document = req.resource_type == "document" and req.frame == self.page.main_frame
        if not document and req not in self._pending:
            return
        if response.status in (401, 419, 440) or (document and response.status == 403):
            self.expired = True
        elif 300 <= response.status < 400:
            location = response.headers.get("location", "")
            with suppress(ValueError, httpx.InvalidURL):
                if location and _login_route(httpx.URL(location)):
                    self.expired = True
        elif not document and response.ok:
            # A gateway can return a small sign-in form instead of a business
            # response. Inspect only bounded same-site HTML, never log its body.
            size = response.headers.get("content-length", "")
            if (size.isdecimal() and len(size) < 6 and 0 < int(size) <= 65536
                    and response.headers.get("content-type", "").lower().startswith("text/html")):
                task = asyncio.create_task(self._challenge(response))
                self.probes.add(task)
                task.add_done_callback(self.probes.discard)

    async def _challenge(self, response):
        from playwright.async_api import Error
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(.75):
                if _CHALLENGE.search(await response.body(), 0, 65536):
                    self.expired = True

    @property
    def pending(self):
        return super().pending or (bool(self.probes) and monotonic() < self._deadline)


@asynccontextmanager
async def active_tab(page, origin, writes, stopping):
    """The owner serializes use. An active tab has no route handlers."""
    from playwright.async_api import Error

    context = page.context
    if page.is_closed() or page.url != "about:blank" or len(context.pages) != 1:
        raise LoginRequired()
    scope = _Traffic(page, origin, writes, stopping)
    try:
        page.set_default_timeout(runner.ACTION_SECONDS * 1000)
        await context.unroute("**/*", cycle_login._parked)
        try:
            async with scope.observe(page):
                yield scope
        finally:
            for task in scope.probes:
                task.cancel()
            await asyncio.gather(*scope.probes, return_exceptions=True)
            await context.route("**/*", cycle_login._parked)
            await page.goto("about:blank", wait_until="load", timeout=5000)
            if page.is_closed() or page.url != "about:blank" or len(context.pages) != 1 or scope.expired:
                raise LoginRequired()
            await page.set_content(cycle_login._IDLE, timeout=3000)
    except Error:
        raise LoginRequired() from None


async def execute(page, origin, case, progress, *, allow_writes, frame, stopping):
    start = monotonic()
    origin, steps = runner._validate_case(origin, case, allow_writes)
    if stopping():
        raise InterruptedError("cycle stopped")
    if _login_route(httpx.URL(origin + steps[0].path)):
        raise LoginRequired()
    async with active_tab(page, origin, allow_writes, stopping) as scope:
        evidence = await runner._run_steps(page, scope, origin, steps, progress, frame, case=case)
    return runner._result(case, evidence, start)
