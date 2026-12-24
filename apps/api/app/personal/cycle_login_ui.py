"""Run a reviewed case in the dedicated tab the local user has just approved."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import re
from time import monotonic
from urllib.parse import unquote

import httpx

from . import cycle_login, cycle_runner, cycle_ui_runner as runner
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
    # Wait even for read-only API calls. A delayed 401 must take precedence over
    # an optimistic status message or a timed-out assertion.
    observe_reads = frozenset({"document", "xhr", "fetch"})

    def __init__(self, page, origin, writes, stopping):
        super().__init__(origin, writes, stopping)
        self.page = page
        self.origin = origin
        self.expired = False

    def check(self):
        if self.expired or self.page.is_closed():
            raise LoginRequired()
        super().check()

    def inactive(self):
        # A login challenge can arrive while an extra service resolves or
        # answers its preflight. Do not proceed to the business request.
        return self.expired or self.page.is_closed() or super().inactive()

    async def check_page(self, page):
        self.check()
        if page.url != "about:blank" and await is_login(page, self.origin):
            self.expired = True
        self.check()

    def socket(self, _socket):
        # The session owner installs a permanent deny handler at confirmation.
        self.problem = "浏览器用例不支持 WebSocket，已阻止连接。"

    async def _forward(self, route):
        from playwright.async_api import Error

        req = route.request
        try:
            url = httpx.URL(req.url)
            if req.resource_type in self.observe_reads and _login_route(url):
                raise LoginRequired()
            if not self.permitted(url):
                if req.resource_type == "document" and req.frame == self.page.main_frame:
                    raise LoginRequired()
                # The browser context owns credentials for this entry only.
                # Extra origins use separate, anonymous, pinned connections.
                return await super()._forward(route)
            self.validate(req, url)

            # Playwright uses this tab's own context. Disallow all automatic
            # retries and redirects; do not extract any session material.
            self.sent_write |= req.method not in runner._READ
            response = await route.fetch(max_redirects=0, max_retries=0, timeout=self.request_seconds(req) * 1000)
            try:
                status = response.status
                if status in (401, 403, 419, 440) or 300 <= status < 400 and req.resource_type in self.observe_reads:
                    raise LoginRequired()
                if (300 <= status < 400 or req.resource_type == "document" and not 200 <= status < 300
                        or req.resource_type in ("xhr", "fetch", "script") and cycle_runner._indeterminate(status)):
                    raise runner._Unavailable(f"测试环境返回 HTTP {status}，无法确认页面结果。")
                body = await response.body()
                if len(body) > runner._MAX_RESOURCE:
                    raise runner._Unavailable("页面单项资源超过 8 MiB，已停止加载。")
                # A gateway can replace a JSON result with a 200 sign-in form.
                # Do not render it or misinterpret it as a business assertion.
                if (req.resource_type in ("xhr", "fetch") and body[:128].lstrip().startswith(b"<")
                        and _CHALLENGE.search(body, 0, 65536)):
                    raise LoginRequired()
                if self.problem or self.inactive():
                    await route.abort()
                else:
                    await route.fulfill(response=response)
            finally:
                with suppress(Error):
                    await response.dispose()
            return
        except LoginRequired:
            self.expired = True
        except runner._Unavailable as exc:
            self.problem = self.problem or str(exc)
        except (Error, ValueError, httpx.InvalidURL):
            self.problem = self.problem or "浏览器请求无法完成，请核对环境、网络及操作结果。"
        await route.abort()


async def execute(page, origin, case, progress, *, allow_writes, frame, stopping):
    """The owner serializes cases in a single, dedicated, previously confirmed tab."""
    from playwright.async_api import Error

    start = monotonic()
    origin, steps = runner._validate_case(origin, case, allow_writes)
    if stopping():
        raise InterruptedError("cycle stopped")
    if page.is_closed() or page.url != "about:blank":
        raise LoginRequired()
    try:
        hostname = httpx.URL(origin)
        await asyncio.to_thread(cycle_runner._resolve, hostname.raw_host.decode("ascii"),
                                hostname.port or (443 if hostname.scheme == "https" else 80),
                                monotonic() + runner.ACTION_SECONDS)
    except (TimeoutError, OSError, cycle_runner._Unverified):
        reason = "测试环境域名不可用，请检查本机网络及被测系统地址。"
        first = runner._evidence(steps[0], 1, "unverified", reason, start)
        frame(runner._meta(steps[0], 1, "after", "unverified", reason), None)
        progress(first.copy())
        return runner._result(case, [first], start)
    context = page.context
    scope = _Traffic(page, origin, allow_writes, stopping)
    handler = scope.handle
    try:
        page.set_default_timeout(runner.ACTION_SECONDS * 1000)
        await context.route("**/*", handler)
        context.on("page", scope.popup)
        page.on("websocket", scope.socket)
        try:
            evidence = await runner._run_steps(page, scope, origin, steps, progress, frame, case=case)
        finally:
            scope.closing = True
            await scope.transports.aclose()
            context.remove_listener("page", scope.popup)
            page.remove_listener("websocket", scope.socket)
            # Always return to the parked page, with the owner's deny route
            # still in force. Discard page contents, retaining this tab only.
            with suppress(Error):
                await page.goto("about:blank", wait_until="load")
            await context.unroute("**/*", handler)
    except Error:
        raise LoginRequired() from None
    if page.is_closed() or page.url != "about:blank" or scope.expired:
        raise LoginRequired()
    return {**runner._result(case, evidence, start), **scope.diagnostics()}
