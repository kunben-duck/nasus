"""Isolated Chromium execution of a reviewed, declarative browser case."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from io import BytesIO
import ssl
from time import monotonic

import httpx
from PIL import Image, ImageDraw

from . import browser_runtime, cycle_runner, cycle_ui
from .storage import Conflict

ASSERT_SECONDS = 5.0
ACTION_SECONDS = 8.0
REPLY_SECONDS = 30.0
TITLE_SECONDS = 15.0
LIVE_INTERVAL = 0.35
_MAX_RESOURCE = 8 * 1024 * 1024
_READ = {"GET", "HEAD", "OPTIONS"}
_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
_OPTIONAL = {"image", "font"}
_RESOURCES = _OPTIONAL | {"script", "stylesheet", "xhr", "fetch", "eventsource", "media", "manifest", "texttrack"}
_SCOPE_ERROR = "页面请求超出授权的测试环境，已阻止访问。"
_MAX_DIAGNOSTICS = 32
_DISCOVERY_SECONDS = 1.2
# A dependency grant is not a grant to share the login tab's identity. In
# particular, never copy application-specific headers or a Referer URL.
_DEPENDENCY_HEADERS = {"accept", "accept-language", "content-type", "origin",
                       "access-control-request-method", "access-control-request-headers"}
_SIMPLE_TYPES = {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}
_CORS_ERROR = "额外服务未通过跨源访问检查，请核对服务的 CORS 配置。"
_MASK = "input,textarea,select,[contenteditable],[data-nasus-mask],iframe"
# Inspect the exact element to be acted on, including controls wrapped by a label.
# Neither selectors nor values are interpolated into script.
_SENSITIVE = r"""element => {
  const field = element.control || element.closest('label')?.control || element;
  return field.matches('input[type=password],input[type=file],input[type=hidden]') ||
    /password|passcode|credential|secret|token|one-time-code|cc-number|cc-csc|密码|验证码/i.test(
      [field.id, field.name, field.autocomplete, field.placeholder].join(' '));
}"""


class _Unavailable(Exception):
    """Only fixed, non-sensitive descriptions are suitable for a test report."""


class _AssertionMismatch(AssertionError):
    """A bounded assertion with a fixed reason, never a Playwright message or page URL."""


class _AnchorMismatch(_AssertionMismatch):
    """The rendered anchor did not match the expected location."""


class _Traffic:
    """Forward each permitted request exactly once to its pinned test server.

    Chromium never follows a server redirect unobserved. Playwright does not
    re-dispatch a route handler on all redirects, so never fulfill a redirect.
    """
    observe_reads = frozenset()
    explored_path = ""

    def __init__(self, origin, writes, stopping):
        self.url = httpx.URL(origin)
        self.methods = _READ | _WRITE if writes else _READ
        self.page = None
        self.origins = frozenset()
        self.transports = AsyncExitStack()
        self._servers = {}
        self._connecting = asyncio.Lock()
        self.network = []
        self.step = 1
        self.phase = "open"
        self.sent_write = False
        self.pending = 0
        self.write_count = 0
        self.stopping = stopping
        self.problem = ""
        self.closing = False
        self.anchor = None
        self.dynamic = None
        self.environment = None

    async def start(self, stack):
        stack.push_async_callback(self.transports.aclose)
        await self._server(self.url)

    async def _server(self, url):
        # Separate pools even when distinct hosts resolve to the same IP. The
        # destination, HTTP Host and TLS SNI must stay bound to one grant.
        key = url.scheme, url.raw_host, url.port
        if key in self._servers:
            return self._servers[key]
        async with self._connecting:
            if key not in self._servers:
                secure = url.scheme == "https"
                ip = await asyncio.to_thread(cycle_runner._resolve, url.raw_host.decode("ascii"),
                                             url.port or (443 if secure else 80), monotonic() + ACTION_SECONDS)
                if self.problem or self.inactive():
                    raise _Unavailable("浏览器任务已中止。")
                verify = True
                if secure:
                    import truststore
                    verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                transport = await self.transports.enter_async_context(httpx.AsyncHTTPTransport(
                    verify=verify, trust_env=False, retries=0))
                self._servers[key] = ip, transport
            return self._servers[key]

    def permitted(self, url):
        """Page navigation, actions, captures and downloads stay on the entry origin."""
        return (not url.userinfo and (url.scheme, url.raw_host, url.port)
                == (self.url.scheme, self.url.raw_host, self.url.port))

    def _resource(self, req, url):
        """Check scope before resolution. Never retain paths, request bodies or credentials."""
        if self.permitted(url):
            return True
        from . import browser_scope
        origin = browser_scope.candidate(url)
        kind = req.resource_type
        method = req.method
        grantable = bool(origin and kind in _RESOURCES and method in self.methods)
        if grantable:
            # A grant can never legalize an unsafe path. Do not offer a
            # futile authorization prompt for a request that would still fail.
            try:
                cycle_runner.validate_path(url.raw_path.decode("ascii"))
            except ValueError:
                grantable = False
        if grantable and origin in self.origins:
            return True
        optional = kind in _OPTIONAL and method in {"GET", "HEAD"}
        item = dict(origin=origin, resource_type=kind if kind in _RESOURCES or kind == "document" else "other",
                    method=method if method in _READ or method in _WRITE else "OTHER", phase=self.phase,
                    severity="warning" if optional else "blocked", step=self.step, grantable=grantable)
        if item not in self.network:
            if len(self.network) == _MAX_DIAGNOSTICS and not optional:
                for old in reversed(self.network):
                    if old["severity"] == "warning":
                        self.network.remove(old)
                        break
            if len(self.network) < _MAX_DIAGNOSTICS:
                self.network.append(item)
        if optional:
            return False
        raise _Unavailable(_SCOPE_ERROR)

    def diagnostics(self):
        if not self.network:
            return {}
        # Only an interrupted initial load before interaction can be replayed
        # without risking a duplicate click, message, setup mutation or upload.
        safe = self.problem == _SCOPE_ERROR and self.phase == "open" and self.step == 1 and not self.sent_write
        return dict(network=self.network, network_replay_safe=safe)

    def check(self):
        if self.stopping():
            raise InterruptedError("cycle stopped")
        if self.problem:
            raise _Unavailable(self.problem)

    def inactive(self):
        return self.closing or self.stopping()

    async def check_page(self, page):
        """Dedicated login windows additionally validate the current page."""

    async def deny_socket(self, route):
        self.problem = "浏览器用例不支持 WebSocket，已阻止连接。"
        await route.close()

    def request_seconds(self, req):
        # Bound model-backed requests separately from ordinary navigation. A
        # longer assertion wait alone cannot save a request aborted by routing.
        if self.dynamic and self.dynamic.chat_started and req.resource_type in {"xhr", "fetch", "eventsource"}:
            return REPLY_SECONDS
        return ACTION_SECONDS

    async def handle(self, route):
        from playwright.async_api import Error
        write = route.request.method not in _READ
        self.write_count += int(write)
        kind = route.request.resource_type
        observed = write or kind in self.observe_reads or (self.phase == "open" and kind in {"xhr", "fetch"})
        self.pending += int(observed)
        try:
            if self.inactive():
                await route.abort()
                return
            if self.problem:
                # Chromium may already have dispatched several dependencies.
                # Gather their origins together, but never send another request.
                if self.problem == _SCOPE_ERROR:
                    with suppress(_Unavailable, ValueError, httpx.InvalidURL):
                        self._resource(route.request, httpx.URL(route.request.url))
                await route.abort()
                return
            if self.page and route.request.frame.page != self.page:
                self.problem = "不允许执行其他窗口的请求。"
                await route.abort()
                return
            await self._forward(route)
        except Error:
            # The browser can cancel route delivery when a page is replaced.
            if write:
                self.problem = self.problem or "未确认页面写入结果，请检查测试数据。"
        finally:
            self.pending -= int(observed)

    async def settle(self, snapshot):
        # An optimistic update can appear before the server has accepted the
        # change. Never finish the step while its mutation is still in flight.
        end = monotonic() + ACTION_SECONDS
        while self.pending:
            self.check()
            if monotonic() >= end:
                raise _Unavailable("页面仍有请求未完成，请核实结果后再操作。")
            await asyncio.sleep(LIVE_INTERVAL)
            if self.pending:
                await snapshot("live")
        self.check()

    def validate(self, req, url):
        if not self.permitted(url):
            return self._resource(req, url)
        if req.method not in self.methods:
            raise _Unavailable("页面尝试发送未授权的请求，已阻止写入。")
        cycle_runner.validate_path(url.raw_path.decode("ascii"))
        return True

    @staticmethod
    async def _preflight(request, ip, transport):
        """Routing can consume Chromium's OPTIONS. Check non-simple requests before sending them."""
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        content_header = bool(media and media not in _SIMPLE_TYPES)
        non_simple = request.method not in {"GET", "POST", "HEAD", "OPTIONS"}
        if not non_simple and not content_header:
            return
        origin = request.headers["origin"]
        headers = {"Origin": origin, "Access-Control-Request-Method": request.method, "Accept-Encoding": "identity"}
        if content_header:
            headers["Access-Control-Request-Headers"] = "content-type"
        options = httpx.Request("OPTIONS", request.url, headers=headers, extensions=request.extensions.copy())
        options.url = request.url.copy_with(host=ip)
        response = await transport.handle_async_request(options)
        try:
            methods = {m.strip() for m in response.headers.get("access-control-allow-methods", "").split(",")}
            allowed = {k.strip().lower() for k in response.headers.get("access-control-allow-headers", "").split(",")}
            if (not 200 <= response.status_code < 300
                    or response.headers.get("access-control-allow-origin") not in {origin, "*"}
                    or non_simple and not methods.intersection({request.method, "*"})
                    or content_header and not allowed.intersection({"content-type", "*"})):
                raise _Unavailable(_CORS_ERROR)
        finally:
            await response.aclose()

    async def _forward(self, route):
        req = route.request
        try:
            url = httpx.URL(req.url)
            if not self.validate(req, url):
                await route.abort()
                return
            # No browser profile, saved identities, cookies or ambient HTTP credentials.
            dependency = not self.permitted(url)
            if not dependency:
                headers = {k: v for k, v in req.headers.items() if k not in {
                    "host", "cookie", "authorization", "proxy-authorization", "connection",
                    "content-length", "transfer-encoding", "accept-encoding"}}
            else:
                headers = {k: v for k, v in req.headers.items() if k in _DEPENDENCY_HEADERS}
                if req.resource_type in {"xhr", "fetch", "eventsource"} or "origin" in headers:
                    if headers.get("origin") != str(self.url):
                        raise _Unavailable(_CORS_ERROR)
            headers["accept-encoding"] = "identity"
            request = httpx.Request(req.method, url, headers=headers, content=req.post_data_buffer,
                                    extensions={"sni_hostname": url.raw_host.decode("ascii")})
            async with asyncio.timeout(self.request_seconds(req)):
                ip, transport = await self._server(url)
                if dependency and "origin" in headers and not (self.problem or self.inactive()):
                    await self._preflight(request, ip, transport)
                if self.problem or self.inactive():
                    await route.abort()
                    return
                request.url = url.copy_with(host=ip)
                self.sent_write |= req.method not in _READ
                response = await transport.handle_async_request(request)
                try:
                    status = response.status_code
                    if dependency and status in (401, 403, 419, 440):
                        raise _Unavailable("额外来源要求身份验证。未转发登录凭据，请使用同源业务入口。")
                    if 300 <= status < 400:
                        raise _Unavailable("测试页面发生重定向，请直接配置最终页面路径。")
                    # route.fulfill may inject permissive CORS headers. Require
                    # the upstream response to allow the real app origin first.
                    if (dependency and "origin" in headers
                            and response.headers.get("access-control-allow-origin") not in {headers["origin"], "*"}):
                        raise _Unavailable(_CORS_ERROR)
                    if (req.resource_type == "document" and not 200 <= status < 300
                            or req.resource_type in ("xhr", "fetch", "script") and cycle_runner._indeterminate(status)):
                        raise _Unavailable(f"测试环境返回 HTTP {status}，无法确认页面结果。")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > _MAX_RESOURCE:
                            raise _Unavailable("页面单项资源超过 8 MiB，已停止加载。")
                        body.extend(chunk)
                    reply = {k: v for k, v in response.headers.items() if k not in {
                        "content-encoding", "content-length", "transfer-encoding", "connection",
                        "set-cookie", "set-cookie2", "alt-svc", "refresh"}}
                finally:
                    await response.aclose()
            if self.problem or self.inactive():
                await route.abort()
            else:
                await route.fulfill(status=status, headers=reply, body=bytes(body))
            return
        except _Unavailable as error:
            self.problem = self.problem or str(error)
        except (TimeoutError, OSError, ValueError, httpx.HTTPError, httpx.InvalidURL, cycle_runner._Unverified):
            self.problem = self.problem or "浏览器请求无法完成，请检查测试环境、网络和请求路径。"
        await route.abort()

    def popup(self, page):
        self.problem = "页面尝试打开新窗口，请使用单页测试流程。"


async def _launch(playwright, manual="", *, stack=None, configure=None):
    opened = await browser_runtime.launch(
        playwright, manual=manual, stack=stack, configure=configure, headless=True,
        args=["--no-proxy-server", "--disable-background-networking", "--dns-prefetch-disable",
              "--host-resolver-rules=MAP * ~NOTFOUND", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
    return opened.page if stack is not None else opened.browser


async def _capture(page, target, scope):
    """Mark the target on the masked screenshot without changing page state."""
    from playwright.async_api import Error
    await scope.check_page(page)
    if not scope.permitted(httpx.URL(page.url)):
        return None
    try:
        box = None
        if target:
            with suppress(Error):
                box = await target.bounding_box(timeout=150)
        masks = [page.locator(_MASK)]
        if scope.dynamic:
            from . import cycle_dynamic
            masks.append(page.locator(cycle_dynamic.MASK))
            if target and scope.dynamic.mask_target:
                masks.append(target)
        image = await page.screenshot(type="jpeg", quality=74, timeout=1200, caret="hide",
                                      mask=masks, mask_color="#64748b")
        await scope.check_page(page)
        if box and box["width"] and box["height"]:
            with Image.open(BytesIO(image)) as shot, BytesIO() as buf:
                x, y = box["x"], box["y"]
                ImageDraw.Draw(shot).rectangle((x-4, y-4, x+box["width"]+4, y+box["height"]+4),
                                               outline="#0786fb", width=3)
                shot.save(buf, format="JPEG", quality=80)
                image = buf.getvalue()
        return image if len(image) <= 1024 * 1024 else None
    except (Error, OSError, ValueError, OverflowError):
        # A navigation can interrupt a shot. Never retry an action to obtain it.
        return None


async def _perform(page, origin, step, target):
    from playwright.async_api import TimeoutError as BrowserTimeout, expect
    action = step.action
    if action == "open":
        await page.goto(origin + step.path, wait_until="domcontentloaded")
        return
    if action == "expect_url":
        end = monotonic() + ASSERT_SECONDS
        path = httpx.URL(origin + step.path).raw_path
        while httpx.URL(page.url).raw_path.split(b"?", 1)[0] != path:
            if monotonic() >= end:
                raise AssertionError
            await asyncio.sleep(0.1)
        return
    if action == "expect_visible":
        # A strict-mode error (several matches, invalid CSS) is not a failed
        # assertion. Locator.wait_for keeps it distinct from a visibility timeout.
        try:
            await target.wait_for(state="visible", timeout=ASSERT_SECONDS * 1000)
        except BrowserTimeout:
            raise AssertionError from None
        return
    # Missing/ambiguous targets are execution problems, not evidence of a
    # product defect. Only an explicit browser assertion may open a bug.
    await target.wait_for(state="visible")
    element = await target.element_handle()
    if await element.evaluate(_SENSITIVE):
        raise _Unavailable("无法操作敏感字段或文件控件，请使用普通测试数据。")
    if action == "expect_text":
        await expect(target).to_contain_text(step.value, use_inner_text=True, timeout=ASSERT_SECONDS * 1000)
    elif action == "expect_value":
        if not await element.evaluate("field => field.matches('input,textarea,select')"):
            raise _Unavailable("目标控件不支持值断言，请核对选择器。")
        await expect(target).to_have_value(step.value, timeout=ASSERT_SECONDS * 1000)
    elif action == "click":
        from . import cycle_targets
        return await cycle_targets.click(element)
    elif action == "fill":
        await element.fill(step.value)
    elif action == "select":
        await element.select_option(value=step.value)
    elif action in ("check", "uncheck"):
        await element.set_checked(action == "check")
    else:
        raise _Unavailable("浏览器操作不受支持。")


async def _drive(page, origin, step, target, scope, live):
    """Sample during waits as well as at boundaries. Do not re-issue the action."""
    from playwright.async_api import Error
    from . import cycle_dynamic, cycle_environment, cycle_targets
    scope.check()
    await scope.check_page(page)
    automatic = isinstance(step, cycle_ui.Intent)
    dynamic = automatic and scope.dynamic and scope.dynamic.action in cycle_dynamic.ACTIONS
    unclear = ("无法确认唯一的页面目标，请核对用例描述和页面状态。" if automatic else
               "无法确认唯一的断言目标，请核对选择器。")
    assertion = step.action.startswith("expect_")

    async def action():
        if scope.environment:
            await cycle_environment.verify(page, scope)
        if automatic and scope.dynamic and assertion:
            await scope.dynamic.check_upload(scope)
        if dynamic:
            scope.anchor = None
            return await cycle_dynamic.perform(page, scope, step)
        if scope.anchor and step.action == "expect_text":
            return await cycle_targets.anchor_assertion(page, scope.anchor, step, target, automatic=automatic)
        if automatic and scope.explored_path and step.action == "click":
            result = await cycle_targets.perform(page, origin, step.model_dump(), target, explored_path=scope.explored_path)
        elif automatic:
            result = await cycle_targets.perform(page, origin, step.model_dump(), target, dialogue=scope.dynamic)
        else:
            result = await _perform(page, origin, step, target)
        if not assertion:
            scope.anchor = result if step.action == "click" else None
        elif scope.anchor:
            await cycle_targets.anchor_assertion(page, scope.anchor, step, target, automatic=automatic)

    job = asyncio.create_task(action())
    try:
        extra = scope.dynamic.wait_seconds() if dynamic else 0
        async with asyncio.timeout(ACTION_SECONDS + extra + 1):
            while not job.done():
                await asyncio.wait([job], timeout=LIVE_INTERVAL)
                scope.check()
                if not job.done():
                    await live()
            message = await job
        if scope.environment:
            await cycle_environment.verify(page, scope)
        if not scope.permitted(httpx.URL(page.url)):
            raise _Unavailable("测试已离开授权页面，未继续执行。")
        if dynamic:
            return "passed", message
        if assertion and scope.anchor:
            if step.action == "expect_text":
                return "passed", "路径与锚点一致，目标区域内的预期文本已进入视口。"
            return "passed", "已核对页面路径和锚点，目标区域已进入视口，检查通过。"
        return "passed", "检查通过。" if assertion else "操作已完成。"
    except _AssertionMismatch as exc:
        return "failed", str(exc)
    except AssertionError:
        if not step.action.startswith("expect_"):
            return "unverified", unclear
        if step.action in ("expect_text", "expect_value"):
            try:
                if await target.count() != 1:
                    raise _Unavailable(unclear)
            except Error:
                raise _Unavailable("断言目标已失效。") from None
        return "failed", "页面结果与预期不符。"
    except (Error, TimeoutError, httpx.InvalidURL):
        if dynamic:
            return "unverified", "页面已变化或操作超时，结果未确认，未重复执行。"
        if automatic:
            return "unverified", "页面加载或操作未完成，请核对用例描述和当前画面。"
        return "unverified", "页面加载、控件定位或操作未完成，请核对页面与选择器。"
    finally:
        if not job.done():
            job.cancel()
        await asyncio.gather(job, return_exceptions=True)


def _evidence(step, index, status, actual, begin):
    source = {"source_step": step.source_step} if isinstance(step, cycle_ui.Intent) else {}
    return dict(index=index, method="UI", path=cycle_ui.logical_path(step.model_dump()), **source,
                action=step.action, expected=cycle_ui.LABELS[step.action], actual=actual,
                status=status, duration_ms=round((monotonic()-begin) * 1000))


def _meta(step, index, phase, result="info", assertion=""):
    return dict(step=index, phase=phase, result=result, assertion=assertion,
                action=cycle_ui.LABELS[step.action] + " · " + cycle_ui.logical_path(step.model_dump()))


async def _discover(page, step, scope, snapshot):
    from playwright.async_api import Error
    from . import cycle_business, cycle_dynamic, cycle_targets
    scope.check()
    if cycle_business.requires_write([step]) and "POST" not in scope.methods:
        raise _Unavailable("此操作需要写入授权，未操作页面。")
    action = scope.dynamic.action if scope.dynamic else step.action
    if scope.dynamic and action == "click" and scope.dynamic.agent_name == step.selector:
        action = "agent_choice"
    if action in cycle_dynamic.ACTIONS or action == "agent_choice":
        task = asyncio.create_task(cycle_dynamic.resolve(page, action, step.selector, scope.dynamic))
    else:
        task = asyncio.create_task(cycle_targets.resolve(page, step.model_dump()))
    try:
        async with asyncio.timeout(ACTION_SECONDS):
            while not task.done():
                await asyncio.wait([task], timeout=LIVE_INTERVAL)
                scope.check()
                if not task.done():
                    await snapshot("live")
            return await task
    except (TimeoutError, Error):
        raise _Unavailable("暂时无法识别页面上的唯一目标。") from None
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def isolated_page(origin, allow_writes, stopping, browser_path):
    scope = _Traffic(origin, allow_writes, stopping)

    async def configure(context):
        await context.route("**/*", scope.handle)
        await context.route_web_socket("**/*", scope.deny_socket)

    async with AsyncExitStack() as stack:
        try:
            await scope.start(stack)
            pw = await browser_runtime.driver(stack)
            page = await _launch(pw, browser_path, stack=stack, configure=configure)
            scope.page = page
            page.set_default_timeout(ACTION_SECONDS * 1000)
            page.context.on("page", scope.popup)
        except browser_runtime.Failure as exc:
            raise _Unavailable(str(exc)) from None
        except (OSError, cycle_runner._Unverified) as exc:
            raise _Unavailable("浏览器或测试环境不可用，请检查本机安装和网络。") from exc
        yield page, scope


async def _run(origin, steps, allow_writes, progress, frame, stopping, browser_path, case):
    async with isolated_page(origin, allow_writes, stopping, browser_path) as (page, scope):
        scope.explored_path = case.get("explored_path", "")
        evidence = await _run_steps(page, scope, origin, steps, progress, frame, case=case)
        return evidence, scope.diagnostics()


async def _run_steps(page, scope, origin, steps, progress, frame, *, case=None):
    """One plan, one set of evidence rules for both browser modes."""
    from . import cycle_business, cycle_dynamic
    scope.origins = frozenset((case or {}).get("_browser_origins", ()))
    scope.dynamic = cycle_dynamic.State() if cycle_business.dynamic(steps) else None
    if not any(step.action == "upload" for step in steps):
        return await _execute_steps(page, scope, origin, steps, progress, frame, case)
    observed = scope.dynamic.observe_upload
    page.on("response", observed)
    try:
        return await _execute_steps(page, scope, origin, steps, progress, frame, case)
    finally:
        page.remove_listener("response", observed)
        scope.dynamic.pending_files.clear()


async def _prepare(page, scope, steps, case, snapshot):
    """Show preparation within the opening step. Never replay a setup mutation."""
    from playwright.async_api import Error
    from . import cycle_environment

    scope.environment = cycle_environment.Environment(case, steps, "POST" in scope.methods)
    env = scope.environment
    emit = env.emit

    def notify(text):
        scope.dynamic.status = text
        emit(text)

    env.emit = notify
    task = asyncio.create_task(env.prepare(page, scope, steps))
    try:
        extra = REPLY_SECONDS + TITLE_SECONDS if env.mode == "existing" else 0
        async with asyncio.timeout(3 * ACTION_SECONDS + extra):
            while not task.done():
                await asyncio.wait([task], timeout=LIVE_INTERVAL)
                scope.check()
                if not task.done():
                    await snapshot("live")
            await task
        return "已核实本轮前置会话。" if env.mode == "continue" else "已准备并核验独立会话。"
    except (TimeoutError, Error, httpx.InvalidURL):
        raise _Unavailable("准备会话时页面变化或操作超时，未重复创建或发送消息。") from None
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _execute_steps(page, scope, origin, steps, progress, frame, case=None):
    from playwright.async_api import Error, TimeoutError as BrowserTimeout

    evidence = []
    announce = (case or {}).get("_prepare_event")
    for index, step in enumerate(steps, 1):
        begin = monotonic()
        if scope.stopping():
            raise InterruptedError("cycle stopped")
        scope.step = index
        scope.phase = "open" if index == 1 else "action"
        if announce and index in (1, 2):
            announce("入口加载 · 打开业务页面并检查请求来源。" if index == 1 else
                     "业务操作 · 已核对会话，开始执行测试步骤。")
        target = None
        if scope.dynamic:
            scope.dynamic.begin(step, steps, case)

        async def snapshot(phase):
            status = scope.dynamic.status if scope.dynamic else ""
            frame(_meta(step, index, phase, assertion=status), await _capture(page, target, scope))

        try:
            await scope.check_page(page)
            if isinstance(step, cycle_ui.Intent):
                target = await _discover(page, step, scope, snapshot)
            elif step.selector:
                target = page.locator("css=" + step.selector)
            await snapshot("before")
            if scope.explored_path and step.action == "click" and page.url != origin + steps[0].path:
                raise _Unavailable("探索入口已变化，未在其他页面执行点击。")
            status, actual = await _drive(page, origin, step, target, scope, lambda: snapshot("live"))
            if index == 1 and status == "passed" and case and "environment" in case:
                # Give initial subrequests a chance to arrive before a setup
                # click. A page that keeps loading need not reach network idle.
                try:
                    await page.wait_for_load_state("load", timeout=LIVE_INTERVAL * 1000)
                except BrowserTimeout:
                    pass
                except Error:
                    raise _Unavailable("页面加载中断，未开始准备会话。") from None
                await scope.settle(lambda: snapshot("live"))
                scope.phase = "prepare"
                if announce:
                    announce("会话准备 · 入口已打开，开始核对会话。")
                actual = await _prepare(page, scope, steps, case, snapshot)
            image = await _capture(page, target, scope)
            if scope.pending:
                await scope.settle(snapshot)
                image = await _capture(page, target, scope)
            scope.check()
        except _Unavailable as exc:
            if scope.problem == _SCOPE_ERROR:
                # An abort can finish the action before other requests from the
                # same render arrive. Drain that burst under the deny-only
                # handler. Never require network idle for normal execution.
                with suppress(Error):
                    await page.wait_for_load_state("networkidle", timeout=_DISCOVERY_SECONDS * 1000)
            status, actual = "unverified", str(exc)
            image = None if scope.problem else await _capture(page, target, scope)
        frame(_meta(step, index, "after", status, actual), image)
        evidence.append(_evidence(step, index, status, actual, begin))
        progress(evidence[-1].copy())
        if status != "passed":
            break
    scope.closing = True
    return evidence


def _validate_case(origin, case, allow_writes):
    try:
        origin = cycle_runner.validate_origin(origin)
        if not case["case_id"] or not isinstance(allow_writes, bool):
            raise ValueError
        if case.get("auto_ui"):
            steps = cycle_ui.check_coverage(case["steps"], case["content"], case["entry_path"])
        else:
            steps = cycle_ui.validate_plan(case["steps"])
    except (TypeError, KeyError, ValueError):
        raise Conflict("浏览器测试计划无效，请核对环境和步骤。") from None
    return origin, steps


def _result(case, evidence, start):
    last = evidence[-1]
    summary = f"{len(evidence)} 步全部通过" if last["status"] == "passed" else f"第 {last['index']} 步 · {last['actual']}"
    return dict(case_id=case["case_id"], status=last["status"], summary=summary, steps=evidence,
                duration_ms=round((monotonic()-start) * 1000))


def execute(origin: str, case: dict, progress: Callable[[dict], None], *, allow_writes: bool,
            frame: Callable[[dict, bytes | None], None], stopping: Callable[[], bool],
            browser_path: str = "") -> dict:
    start = monotonic()
    origin, steps = _validate_case(origin, case, allow_writes)
    if stopping():
        raise InterruptedError("cycle stopped")
    try:
        evidence, diagnostics = asyncio.run(_run(origin, steps, allow_writes, progress, frame, stopping,
                                                 browser_path, case))
    except (ImportError, _Unavailable) as error:
        message = str(error) if isinstance(error, _Unavailable) else "请在个人版环境中安装 Playwright 浏览器依赖。"
        evidence = [_evidence(steps[0], 1, "unverified", message, start)]
        frame(_meta(steps[0], 1, "after", "unverified", message), None)
        progress(evidence[0].copy())
        return {**_result(case, evidence, start), "runtime_unavailable": True}
    return {**_result(case, evidence, start), **diagnostics}
