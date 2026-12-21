"""Isolated Chromium execution of a reviewed, declarative browser case."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack, suppress
from io import BytesIO
import os
from pathlib import Path
import ssl
from time import monotonic

import httpx
from PIL import Image, ImageDraw

from . import cycle_runner, cycle_ui
from .storage import Conflict

ASSERT_SECONDS = 5.0
ACTION_SECONDS = 8.0
LIVE_INTERVAL = 0.35
_MAX_RESOURCE = 8 * 1024 * 1024
_READ = {"GET", "HEAD", "OPTIONS"}
_MASK = "input,textarea,select,[contenteditable],[role=combobox],[role=listbox],[role=option],[data-nasus-mask],iframe"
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


class _Traffic:
    """Forward each permitted request exactly once to the pinned test server.

    Chromium never follows a server redirect unobserved. Playwright does not
    re-dispatch a route handler on all redirects, so never fulfill a redirect.
    """
    observe_reads = frozenset()

    def __init__(self, origin, writes, stopping):
        self.url = httpx.URL(origin)
        self.methods = _READ | {"POST", "PUT", "PATCH", "DELETE"} if writes else _READ
        self.pending = 0
        self.stopping = stopping
        self.problem = ""
        self.closing = False
        self.explore = self.finding_route = self.in_place = False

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
        if self.explore and page.url != "about:blank":
            from . import cycle_login_ui
            if await cycle_login_ui.is_login(page, str(self.url).rstrip("/")):
                self.problem = "当前页面可能需要认证。请使用统一认证登录并确认业务入口。"
                self.check()

    async def deny_socket(self, route):
        self.problem = "浏览器用例不支持 WebSocket，已阻止连接。"
        await route.close()

    async def handle(self, route):
        from playwright.async_api import Error
        write = route.request.method not in _READ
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
        if self.in_place and req.resource_type == "document":
            raise _Unavailable("展开局部区域时尝试离开当前页面，已阻止跳转。")
        if self.finding_route and req.method not in _READ:
            raise _Unavailable("探索入口时页面尝试写入，已阻止请求并停止选路。")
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
            async with asyncio.timeout(ACTION_SECONDS):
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


async def _launch(playwright):
    from playwright.async_api import Error
    override = os.environ.get("NASUS_PERSONAL_CHROMIUM")
    if override and not (Path(override).is_absolute() and Path(override).is_file()):
        raise _Unavailable("NASUS_PERSONAL_CHROMIUM 需要指向可用的浏览器可执行文件。")
    options = [{"executable_path": override}] if override else [{}, {"channel": "chrome"}, {"channel": "msedge"}]
    for choice in options:
        try:
            return await playwright.chromium.launch(
                **choice, headless=True, timeout=8000,
                args=["--no-proxy-server", "--disable-background-networking", "--dns-prefetch-disable",
                      "--host-resolver-rules=MAP * ~NOTFOUND", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"])
        except Error:
            continue
    raise _Unavailable("无法启动 Chromium。请安装 Chrome、Edge 或运行 python -m playwright install chromium。")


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
        image = await page.screenshot(type="jpeg", quality=74, timeout=1200, caret="hide",
                                      mask=[page.locator(_MASK)], mask_color="#64748b")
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
        await element.click()
    elif action == "fill":
        await element.fill(step.value)
    elif action == "select":
        await element.select_option(value=step.value)
    elif action in ("check", "uncheck"):
        await element.set_checked(action == "check")
    else:
        raise _Unavailable("浏览器操作不受支持。")


async def _drive(page, origin, step, target, scope, live, *, combobox=False):
    """Sample during waits as well as at boundaries. Do not re-issue the action."""
    from playwright.async_api import Error
    scope.check()
    await scope.check_page(page)
    automatic = isinstance(step, cycle_ui.Intent)
    unclear = ("无法确认唯一的页面目标，请核对用例描述和页面状态。" if automatic else
               "无法确认唯一的断言目标，请核对选择器。")
    if combobox and automatic and step.action == "select":
        from . import cycle_perception
        action = cycle_perception.choose_option(page, target, step.value, scope)
    elif automatic:
        from . import cycle_targets
        action = cycle_targets.perform(page, origin, step.model_dump(), target)
    else:
        action = _perform(page, origin, step, target)
    job = asyncio.create_task(action)
    try:
        async with asyncio.timeout(ACTION_SECONDS + 1):
            while not job.done():
                await asyncio.wait([job], timeout=LIVE_INTERVAL)
                scope.check()
                if not job.done():
                    await live()
            await job
        if not scope.permitted(httpx.URL(page.url)):
            raise _Unavailable("测试已离开授权页面，未继续执行。")
        return "passed", "检查通过。" if step.action.startswith("expect_") else "操作已完成。"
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
    from . import cycle_targets
    scope.check()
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


async def _run(origin, steps, allow_writes, progress, frame, stopping, explorer=None):
    from playwright.async_api import async_playwright, Error
    scope = _Traffic(origin, allow_writes, stopping)
    async with AsyncExitStack() as stack:
        try:
            await scope.start(stack)
            pw = await stack.enter_async_context(async_playwright())
            browser = await _launch(pw)
            stack.push_async_callback(browser.close)
            context = await browser.new_context(viewport={"width": 1280, "height": 800},
                                                accept_downloads=False, service_workers="block")
            stack.push_async_callback(context.close)
            await context.route("**/*", scope.handle)
            await context.route_web_socket("**/*", scope.deny_socket)
            page = await context.new_page()
            page.set_default_timeout(ACTION_SECONDS * 1000)
            context.on("page", scope.popup)
        except (Error, OSError, cycle_runner._Unverified) as exc:
            raise _Unavailable("浏览器或测试环境不可用，请检查本机安装和网络。") from exc
        return await _run_steps(page, scope, origin, steps, progress, frame, explorer)


async def _run_steps(page, scope, origin, steps, progress, frame, explorer=None):
    """One plan, one set of evidence rules for both browser modes."""
    evidence = []
    if explorer:
        scope.explore = scope.finding_route = True
        scope.observe_reads = frozenset({"document", "xhr", "fetch"})
    for index, step in enumerate(steps, 1):
        begin = monotonic()
        if scope.stopping():
            raise InterruptedError("cycle stopped")
        target = None

        async def snapshot(phase):
            frame(_meta(step, index, phase), await _capture(page, target, scope))

        try:
            await scope.check_page(page)
            if explorer:
                target = await explorer.locate(page, scope, origin, step, index, frame, snapshot)
            elif isinstance(step, cycle_ui.Intent):
                target = await _discover(page, step, scope, snapshot)
            elif step.selector:
                target = page.locator("css=" + step.selector)
            await snapshot("before")
            if explorer:
                target = await explorer.bind(page, scope, origin, step, target)
            operation = step.model_copy(update={"action": "select"}) if explorer and explorer.adjusted else step
            custom = bool(explorer and explorer.bound and explorer.bound.role == "combobox")
            status, actual = await _drive(page, origin, operation, target, scope, lambda: snapshot("live"),
                                          combobox=custom)
            if explorer and explorer.adjusted:
                actual = "按业务条件选择下拉项。" + actual
            image = await _capture(page, target, scope)
            if scope.pending:
                await scope.settle(snapshot)
                image = await _capture(page, target, scope)
            scope.check()
        except _Unavailable as exc:
            status, actual = "unverified", str(exc)
            image = None if scope.problem else await _capture(page, target, scope)
        if explorer:
            status, actual = explorer.outcome(step, status, actual)
        frame(_meta(step, index, "after", status, actual), image)
        evidence.append(_evidence(step, index, status, actual, begin))
        if explorer and explorer.adjusted:
            evidence[-1]["actual_action"] = "select"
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
            from . import cycle_workflow
            steps = cycle_ui.check_coverage(case["steps"], case["content"], case["entry_path"])
            cycle_workflow.verify_frozen(case, allow_writes)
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
            frame: Callable[[dict, bytes | None], None], stopping: Callable[[], bool]) -> dict:
    start = monotonic()
    origin, steps = _validate_case(origin, case, allow_writes)
    if stopping():
        raise InterruptedError("cycle stopped")
    try:
        evidence = asyncio.run(_run(origin, steps, allow_writes, progress, frame, stopping, case.get("_explorer")))
    except (ImportError, _Unavailable) as error:
        message = str(error) if isinstance(error, _Unavailable) else "请在个人版环境中安装 Playwright 浏览器依赖。"
        evidence = [_evidence(steps[0], 1, "unverified", message, start)]
        frame(_meta(steps[0], 1, "after", "unverified", message), None)
        progress(evidence[0].copy())
    return _result(case, evidence, start)
