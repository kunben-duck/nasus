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
    """Forward each permitted request exactly once to the pinned test server.

    Chromium never follows a server redirect unobserved. Playwright does not
    re-dispatch a route handler on all redirects, so never fulfill a redirect.
    """
    observe_reads = frozenset()
    explored_path = ""

    def __init__(self, origin, writes, stopping):
        self.url = httpx.URL(origin)
        self.methods = _READ | {"POST", "PUT", "PATCH", "DELETE"} if writes else _READ
        self.pending = 0
        self.write_count = 0
        self.stopping = stopping
        self.problem = ""
        self.closing = False
        self.anchor = None
        self.dynamic = None
        self.environment = None

    async def start(self, stack):
        secure = self.url.scheme == "https"
        host = self.url.raw_host.decode("ascii")
        self.ip = cycle_runner._resolve(host, self.url.port or (443 if secure else 80),
                                        monotonic() + ACTION_SECONDS)
        verify = True
        if secure:
            import truststore
            verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.transport = await stack.enter_async_context(httpx.AsyncHTTPTransport(
            verify=verify, trust_env=False, retries=0))

    def permitted(self, url):
        return (not url.userinfo and (url.scheme, url.raw_host, url.port)
                == (self.url.scheme, self.url.raw_host, self.url.port))

    def check(self):
        if self.stopping():
            raise InterruptedError("cycle stopped")
        if self.problem:
            raise _Unavailable(self.problem)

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
        observed = write or route.request.resource_type in self.observe_reads
        self.pending += int(observed)
        try:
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
            raise _Unavailable("页面请求超出授权的测试环境，已阻止访问。")
        if req.method not in self.methods:
            raise _Unavailable("页面尝试发送未授权的请求，已阻止写入。")
        cycle_runner.validate_path(url.raw_path.decode("ascii"))

    async def _forward(self, route):
        req = route.request
        try:
            if self.problem or self.closing or self.stopping():
                await route.abort()
                return
            url = httpx.URL(req.url)
            self.validate(req, url)
            # No browser profile, saved identities, cookies or ambient HTTP credentials.
            headers = {k: v for k, v in req.headers.items() if k not in {
                "host", "cookie", "authorization", "proxy-authorization", "connection",
                "content-length", "transfer-encoding", "accept-encoding"}}
            headers["accept-encoding"] = "identity"
            request = httpx.Request(req.method, url, headers=headers, content=req.post_data_buffer,
                                    extensions={"sni_hostname": url.raw_host.decode("ascii")})
            request.url = url.copy_with(host=self.ip)
            async with asyncio.timeout(self.request_seconds(req)):
                response = await self.transport.handle_async_request(request)
                try:
                    status = response.status_code
                    if 300 <= status < 400:
                        raise _Unavailable("测试页面发生重定向，请直接配置最终页面路径。")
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
            await route.fulfill(status=status, headers=reply, body=bytes(body))
            return
        except _Unavailable as error:
            self.problem = self.problem or str(error)
        except (TimeoutError, OSError, ValueError, httpx.HTTPError, httpx.InvalidURL):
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
        return await _run_steps(page, scope, origin, steps, progress, frame, case=case)


async def _run_steps(page, scope, origin, steps, progress, frame, *, case=None):
    """One plan, one set of evidence rules for both browser modes."""
    from . import cycle_business, cycle_dynamic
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
    evidence = []
    for index, step in enumerate(steps, 1):
        begin = monotonic()
        if scope.stopping():
            raise InterruptedError("cycle stopped")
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
                actual = await _prepare(page, scope, steps, case, snapshot)
            image = await _capture(page, target, scope)
            if scope.pending:
                await scope.settle(snapshot)
                image = await _capture(page, target, scope)
            scope.check()
        except _Unavailable as exc:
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
        evidence = asyncio.run(_run(origin, steps, allow_writes, progress, frame, stopping, browser_path,
                                    case))
    except (ImportError, _Unavailable) as error:
        message = str(error) if isinstance(error, _Unavailable) else "请在个人版环境中安装 Playwright 浏览器依赖。"
        evidence = [_evidence(steps[0], 1, "unverified", message, start)]
        frame(_meta(steps[0], 1, "after", "unverified", message), None)
        progress(evidence[0].copy())
        return {**_result(case, evidence, start), "runtime_unavailable": True}
    return _result(case, evidence, start)
