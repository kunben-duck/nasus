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


# Recovery is passive. Only the site's own scripts and browser may navigate.
RECOVERY_SECONDS = 5.0
_STABLE_SECONDS = .32
_SESSION = re.compile(r"(?:^|/)(?:sessions?|check[-_]?login|current[-_]?user|whoami|userinfo|profile|auth|me)(?:/|$)", re.I)


async def _business_chat(page, waiting=None):
    """Independent evidence for a *weak* signal only. Never inspect field values."""
    from . import cycle_chat_controls as chat

    editor = await chat.composer(page, None, "")
    if await editor.count() != 1:
        return False
    send = await chat.clickable(page, None, "submit", "")
    count = await send.count()
    if count > 1:
        return False
    if not count:
        # Send can be hidden until typing begins. Require a unique rich
        # editor with an independent start-page or active-message signal.
        from . import cycle_first_turn, cycle_reply_surface
        if not await editor.evaluate(cycle_first_turn._RICH, False, timeout=450):
            return False
        if (not await page.evaluate(cycle_first_turn._CURRENT_CHAT)
                and not await cycle_reply_surface.has_messages(page, explicit=True)
                and not (waiting and await waiting(editor))):
            return False
    return await editor.evaluate("""el => {
        const sensitive = """ + runner._SENSITIVE + """;
        return el.isConnected && !sensitive(el) && !el.closest(
            'nav,aside,dialog,[role=dialog],[inert],[aria-busy=true],[aria-disabled=true],[aria-hidden=true]') &&
            !el.matches(':disabled,[readonly],[aria-readonly=true]');
    }""", timeout=450)


async def _surface(page, origin, *, need_chat=False, waiting=None):
    """Return a closed vocabulary, never a URL, a DOM node, or a page string."""
    from playwright.async_api import Error
    if page.is_closed():
        return "window_closed"
    try:
        raw = page.url
        url = httpx.URL(raw)
        if cycle_login.entry(raw)[0] != origin:
            return "off_origin"
        if _login_route(url):
            return "login_route"
        async with asyncio.timeout(2):
            if await page.locator(_LOGIN_FORM).filter(visible=True).count():
                return "login_form"
            prompts = page.get_by_text(_LOGIN_PROMPT).filter(visible=True)
            label = bool(await prompts.count())
            if label:
                # A navigation button, unlike a modal, heading or expiry
                # message, is not conclusive on an otherwise usable chat.
                weak = await prompts.evaluate_all(r"""nodes => nodes.length > 0 && nodes.every(node =>
                    !node.closest('dialog,form,[role=dialog],[role=alert],[aria-modal=true],h1,h2,[role=heading]') &&
                    node.closest('button,a[href],[role=button],[role=link]') &&
                    /^(?:登录|登陸|登陆|sign in|log ?in)$/i.test(node.innerText.trim()))""")
                if not weak:
                    return "login_prompt"
            if (label or need_chat) and not await _business_chat(page, None if need_chat else waiting):
                return "login_prompt" if label else "request_denied"
            if page.url != raw:
                return "probe_failed"
            return "login_label" if label else ""
    except Conflict:
        # Includes transient callbacks with authentication parameters.
        return "login_route"
    except (TimeoutError, Error, ValueError, httpx.InvalidURL):
        return "window_closed" if page.is_closed() else "probe_failed"


async def is_login(page, origin):
    """A single conservative check for manual confirmation and image redaction."""
    return await _surface(page, origin) not in ("", "login_label")


class _Traffic(runner._Traffic):
    """Combine passive authentication signals at the next safe observation boundary."""

    def __init__(self, page, origin, writes, stopping, *, entry="", notice=None, notify=None):
        super().__init__(origin, writes, stopping)
        self.page, self.origin, self.entry = page, origin, entry
        self.notice, self.notify = notice, notify
        self.confirmed_start = ""
        self.probes = set()
        self._guard = asyncio.Lock()
        self._fatal = None
        self._weak = self._challenge_code = ""
        self._status = None
        self._navigated = False
        self._write_seen = False
        self._reply_until = 0.
        self._announced = set()
        self.auth_epoch = 0
        self.observations = []

    def context(self):
        # After preparation begins a create, edit or send may have reached
        # the application even in the absence of an observable request.
        return dict(phase=self.phase, step=self.step, status=self._status,
                    write_uncertain=self._write_seen or bool(self.allow_writes and self.phase != "open"))

    def report(self, code):
        if code in self._announced:
            return
        self._announced.add(code)
        item = cycle_login.diagnostic(code, **self.context())
        item.pop("write_uncertain", None)
        if self.notice:
            self.notice(item)
        if code != "sso_checking":
            self.observations.append(item)
        if self.notify:
            suffix = "（HTTP " + str(item["status"]) + "）" if item.get("status") else ""
            self.notify(item["message"] + suffix)

    def deny(self, code, status=None):
        self.auth_epoch += 1
        if not self._fatal:
            self._fatal = LoginRequired(code, **{**self.context(), "status": status})

    def check(self):
        if self.page.is_closed():
            raise LoginRequired("window_closed", **self.context())
        if self._fatal:
            raise self._fatal
        super().check()

    def navigation(self, frame):
        if frame != self.page.main_frame:
            return
        self._navigated = True
        self.auth_epoch += 1
        if not self.on_target(frame.url):
            self._challenge_code = "off_origin"
        elif _login_route(httpx.URL(frame.url)):
            self._challenge_code = "login_route"

    def watch(self, request):
        return request.resource_type in {"xhr", "fetch"} and self.on_target(request.url)

    def requested(self, request):
        if request.method in runner._WRITE and self.phase != "open":
            self._write_seen = True
        super().requested(request)

    def response(self, response):
        req = response.request
        if not self.on_target(req.url):
            return
        document = req.resource_type == "document" and req.frame == self.page.main_frame
        if not document and req not in self._pending:
            return
        status = response.status
        if status in (401, 419, 440) or (document and status == 403):
            if document:
                self.deny("document_denied", status)
            elif (self.phase == "open" and status == 401 and req.method in ("GET", "HEAD")
                  and not _login_route(httpx.URL(req.url)) and not _SESSION.search(unquote(httpx.URL(req.url).path))):
                # A single optional bootstrap dependency may lack permission.
                # Do not ignore it without a stable, independent business UI.
                self._weak, self._status = "request_denied", status
                self.auth_epoch += 1
            else:
                self.deny("operation_denied" if self.phase != "open" or
                          req.method in runner._WRITE else "request_denied", status)
            return
        super().response(response)
        if 300 <= status < 400:
            location = response.headers.get("location", "")
            with suppress(ValueError, httpx.InvalidURL):
                if location and _login_route(httpx.URL(location)):
                    if document:
                        self._challenge_code = "login_route"
                        self.auth_epoch += 1
                    else:
                        self.deny("request_login", status)
        elif not document and response.ok:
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
                    self.deny("request_login", response.status)

    @property
    def pending(self):
        return super().pending or (bool(self.probes) and monotonic() < self._deadline)

    async def _waiting_on_reply(self, editor):
        # A site can remove the new-conversation indicator and Send while
        # generating the first response. Keep observing only that submission,
        # with the same editor and document. This cannot authorize a click.
        from . import cycle_first_turn

        probe = self.environment and self.environment.first_turn
        if (not self.sending or self.phase != "action" or not self.dynamic or self.dynamic.action != "send"
                or not self.dynamic.chat_started or self.dynamic.turns != 1
                or not probe or not probe.landing or not probe.editor):
            return False
        if not self._reply_until:
            self._reply_until = monotonic() + min(15., runner.REPLY_SECONDS)
        if (monotonic() >= self._reply_until or not await probe.document.evaluate("d => d === document")
                or not await editor.evaluate("(el, pinned) => el === pinned", probe.editor, timeout=450)):
            return False
        if self.page.url == probe.landing:
            return not probe.child
        child = await self.page.evaluate(cycle_first_turn._CHILD, probe.landing)
        return bool(child and child not in probe.prior and (not probe.child or child == probe.child))

    async def check_page(self, page):
        # Live preview and the running step may both notice the redirect.
        # One observation window, no clicks, refreshes, model calls or retries.
        async with self._guard:
            self.check()
            if page.url == "about:blank" and not self._navigated:
                return
            deadline = monotonic() + RECOVERY_SECONDS
            stable, last = None, None
            while True:
                self.check()
                epoch = self.auth_epoch
                result = await _surface(page, self.origin, need_chat=bool(self._weak), waiting=self._waiting_on_reply)
                self.check()
                if result == "window_closed":
                    raise LoginRequired(result, **self.context())
                if result not in ("", "login_label", "request_denied"):
                    if result != self._challenge_code:
                        self.auth_epoch += 1
                    self._challenge_code = result
                if not self._challenge_code and not self._weak and epoch == self.auth_epoch:
                    if result == "login_label":
                        self.report("login_label")
                    return
                # Never adopt a different document after a potentially
                # irreversible action. Same-document transient overlays can clear.
                if self._challenge_code in {"off_origin", "login_route"} and self.phase != "open":
                    self.deny(self._challenge_code)
                    self.check()
                self.report("sso_checking")
                valid = result in ("", "login_label") and epoch == self.auth_epoch
                code = self._challenge_code or self._weak or "probe_failed"
                if valid and self.phase == "open" and self.entry and page.url != self.entry:
                    # Deep links can resolve to the already confirmed new-chat
                    # landing page. No general same-origin redirect exemption.
                    from . import cycle_environment, cycle_first_turn
                    from playwright.async_api import Error
                    confirmed = False
                    if page.url == self.confirmed_start:
                        with suppress(Error):
                            signal = await page.evaluate(cycle_first_turn._STATE)
                            confirmed = (signal in {"welcome", "explicit", "route"}
                                         and await cycle_first_turn._editor(page, "")
                                         and not await cycle_environment.has_messages(page)
                                         and page.url == self.confirmed_start)
                    if not confirmed:
                        code, valid = "sso_return_mismatch", False
                if valid:
                    # Navigation may commit before authentication UI mounts.
                    # Require a rendered, stable business surface before resuming.
                    key = (epoch, page.url)
                    from playwright.async_api import Error
                    valid = False
                    with suppress(Error):
                        valid = await page.evaluate("""() => document.readyState !== 'loading' &&
                            !!document.body && document.body.getClientRects().length > 0 &&
                            !document.querySelector('body[aria-busy=true],main[aria-busy=true]') &&
                            (!!document.body.innerText.trim() || !!document.querySelector('input,textarea,button,[contenteditable]'))""")
                        if valid and key == last and monotonic() - stable >= _STABLE_SECONDS and epoch == self.auth_epoch:
                            self.check()
                            if self._weak:
                                self.report("background_denial")
                            if self._challenge_code:
                                self.report("sso_recovered")
                            self._weak = self._challenge_code = ""
                            self._status = None
                            return
                        if valid and key != last:
                            last, stable = key, monotonic()
                if not valid:
                    stable = last = None
                if monotonic() >= deadline:
                    self.deny(code, self._status)
                    self.check()
                await asyncio.sleep(.12)


@asynccontextmanager
async def active_tab(page, origin, writes, stopping, *, entry="", notice=None, notify=None):
    """Only successful or ordinary business outcomes return to the idle guard.

    A login interruption hands the same tab back to the human at its current
    location, with all test observers detached. Never record the sign-in page.
    """
    from playwright.async_api import Error

    context = page.context
    if page.is_closed():
        raise LoginRequired("window_closed", write_uncertain=False)
    if len(context.pages) != 1:
        raise LoginRequired("extra_tabs", write_uncertain=False)
    if page.url != "about:blank":
        raise LoginRequired("tab_changed", write_uncertain=False)
    scope = _Traffic(page, origin, writes, stopping, entry=entry, notice=notice, notify=notify)
    handback = False
    try:
        page.set_default_timeout(runner.ACTION_SECONDS * 1000)
        await context.unroute("**/*", cycle_login._parked)
        async with scope.observe(page):
            yield scope
            await scope.check_page(page)
    except LoginRequired:
        handback = True
        raise
    except Error:
        handback = True
        code = "window_closed" if page.is_closed() else "navigation_failed"
        raise LoginRequired(code, **scope.context()) from None
    finally:
        for task in scope.probes:
            task.cancel()
        await asyncio.gather(*scope.probes, return_exceptions=True)
        if not handback:
            if len(context.pages) != 1 or page.is_closed():
                raise LoginRequired("window_closed" if page.is_closed() else "extra_tabs", **scope.context())
            try:
                await cycle_login._park(page)
            except (Error, LoginRequired):
                raise LoginRequired("park_failed", **scope.context()) from None


async def execute(page, origin, case, progress, *, allow_writes, frame, stopping, notice=None, confirmed_entry=""):
    start = monotonic()
    origin, steps = runner._validate_case(origin, case, allow_writes)
    if stopping():
        raise InterruptedError("cycle stopped")
    entry = origin + steps[0].path
    if _login_route(httpx.URL(entry)):
        raise LoginRequired("login_route", phase="open", step=1, write_uncertain=False)
    async with active_tab(page, origin, allow_writes, stopping, entry=entry,
                          notice=notice, notify=case.get("_ui_event")) as scope:
        if (case.get("environment") or {}).get("mode") == "fresh" and allow_writes and case.get("_navigator"):
            scope.confirmed_start = confirmed_entry
        evidence = await runner._run_steps(page, scope, origin, steps, progress, frame, case=case)
    result = runner._result(case, evidence, start)
    if scope.observations:
        result["login_observations"] = scope.observations
    return result
