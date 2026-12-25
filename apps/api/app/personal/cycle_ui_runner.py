"""Isolated Chromium execution of a reviewed, declarative browser case."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from io import BytesIO
import json
from time import monotonic
from urllib.parse import quote_plus

import httpx
from PIL import Image, ImageDraw

from . import browser_runtime, cycle_runner, cycle_ui
from .storage import Conflict

ASSERT_SECONDS = 5.0
ACTION_SECONDS = 8.0
REPLY_SECONDS = 30.0
TITLE_SECONDS = 15.0
LIVE_INTERVAL = 0.35
_OBSERVATION_SECONDS = 0.8
_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
_MASK = "input,textarea,select,[contenteditable],[data-nasus-mask],iframe"
# Inspect the exact element to be acted on, including controls wrapped by a label.
# Neither selectors nor values are interpolated into script.
_SENSITIVE = r"""element => {
  const field = element.control || element.closest('label')?.control || element;
  return !!field.closest('[data-nasus-mask]') || field.matches('input[type=password],input[type=file],input[type=hidden]') ||
    /password|passcode|credential|secret|token|one-time-code|\botp\b|api[ _-]?key|cc-number|cc-csc|密码|验证码/i.test(
      [field.id, field.name, field.autocomplete, field.placeholder, field.title, field.getAttribute('aria-label'),
       ...Array.from(field.labels || [], label => label.innerText)].join(' '));
}"""


class _Unavailable(Exception):
    """Only fixed, non-sensitive descriptions are suitable for a test report."""


class _AssertionMismatch(AssertionError):
    """A bounded assertion with a fixed reason, never a Playwright message or page URL."""


class _AnchorMismatch(_AssertionMismatch):
    """The rendered anchor did not match the expected location."""


class _Traffic:
    """Observe the active tab. No routing, replay or grants for page requests.

    Only Agent actions are scoped. A page may make its own writes even when
    the Agent is read-only. Never wait for global network idle on a live app.
    """
    explored_path = ""
    navigator = None

    def __init__(self, origin, writes, stopping):
        self.url = httpx.URL(origin)
        self.allow_writes = writes
        self.stopping = stopping
        self.page = self.anchor = self.dynamic = self.environment = None
        self.problem = self.composing = ""
        self.write_count = 0
        self.step = 1
        self.phase = "open"
        self._pending = set()
        # Live replay masks and the opt-in visual observer temporarily style
        # the same page. Never sample one while the other is being painted.
        self.capture_lock = asyncio.Lock()
        self._deadline = 0.
        self._observed_step = None
        self.sending = ""
        self.reply_requests = set()

    def permitted(self, url):
        return (not url.userinfo and (url.scheme, url.raw_host, url.port)
                == (self.url.scheme, self.url.raw_host, self.url.port))

    def on_target(self, value):
        try:
            return self.permitted(httpx.URL(value))
        except (httpx.InvalidURL, ValueError):
            return False

    def check(self):
        if self.stopping():
            raise InterruptedError("cycle stopped")
        if self.problem:
            raise _Unavailable(self.problem)

    def navigation(self, frame):
        if frame == self.page.main_frame and not self.on_target(frame.url):
            self.problem = "测试已离开授权页面，未继续操作或记录画面。"

    async def check_page(self, page):
        if page.url != "about:blank" and not self.on_target(page.url):
            self.navigation(page.main_frame)
        self.check()

    def popup(self, page):
        if page != self.page:
            self.problem = "页面打开了新窗口，未在其他窗口执行操作。"

    def requested(self, request):
        # Correlate a native form or JSON send without retaining any body.
        # The same question during composition means auto-submit is possible.
        text = self.composing or self.sending
        if text and request.method in _WRITE:
            body = request.post_data_buffer or b""
            if any(candidate.encode() in body for candidate in (
                    text, quote_plus(text), json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1])):
                if self.composing:
                    self.write_count += 1
                elif request.resource_type in {"fetch", "xhr"}:
                    self.reply_requests.add(request)
        if self.watch(request):
            # At most one short observation window per step. Continuous
            # polling must not prevent the Agent from inspecting the UI.
            if self._observed_step != (self.step, self.phase):
                self._observed_step = self.step, self.phase
                self._deadline = monotonic() + _OBSERVATION_SECONDS
            self._pending.add(request)

    def watch(self, request):
        return (self.phase != "open" and request.method in _WRITE
                and request.resource_type in {"fetch", "xhr"})

    def finished(self, request):
        self._pending.discard(request)
        self.reply_requests.discard(request)

    def response(self, response):
        req = response.request
        if req.resource_type == "document" and req.frame == self.page.main_frame and response.status >= 400:
            self.problem = f"业务页面返回 HTTP {response.status}，无法确认页面结果。"

    @property
    def pending(self):
        # Ignore long polls and streams. UI evidence and assertion timeouts
        # determine completion, never the lifetime of a background connection.
        return bool(self._pending) and monotonic() < self._deadline

    async def settle(self):
        end = monotonic() + _OBSERVATION_SECONDS
        while self.pending and monotonic() < end:
            self.check()
            await asyncio.sleep(.05)
        self.check()

    @asynccontextmanager
    async def observe(self, page):
        self.page = page
        listeners = [(page.context, "page", self.popup), (page, "framenavigated", self.navigation),
                     (page, "request", self.requested), (page, "response", self.response),
                     (page, "requestfinished", self.finished), (page, "requestfailed", self.finished)]
        for emitter, name, callback in listeners:
            emitter.on(name, callback)
        try:
            yield
        finally:
            for emitter, name, callback in listeners:
                emitter.remove_listener(name, callback)
            self._pending.clear()
            self.reply_requests.clear()
            self.composing = self.sending = ""


async def _launch(playwright, manual="", *, stack=None):
    try:
        opened = await browser_runtime.launch(playwright, manual=manual, stack=stack, headless=True)
    except browser_runtime.Failure as exc:
        # A headless process may exit during concurrent startup. No page has
        # opened yet. Never retry navigation, a login window or a user action.
        if (exc.stage, exc.code) != ("launch", "closed"):
            raise
        await asyncio.sleep(.4)
        opened = await browser_runtime.launch(playwright, manual=manual, stack=stack, headless=True)
    return opened.page if stack is not None else opened.browser


async def _capture(page, target, scope):
    """Mark the target on the masked screenshot without changing page state."""
    from playwright.async_api import Error
    await scope.check_page(page)
    if not scope.on_target(page.url):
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
        async with scope.capture_lock:
            await scope.check_page(page)
            epoch = getattr(scope, "auth_epoch", None)
            image = await page.screenshot(type="jpeg", quality=74, timeout=1200, caret="hide",
                                          mask=masks, mask_color="#64748b")
        await scope.check_page(page)
        if epoch != getattr(scope, "auth_epoch", None):
            # A transient sign-in page could have occupied this frame.
            return None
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


async def _perform(page, origin, step, target, *, writes):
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
    from . import cycle_targets
    element = await target.element_handle()
    await cycle_targets.check_origin(element, origin)
    if await element.evaluate(_SENSITIVE):
        raise _Unavailable("无法操作敏感字段或文件控件，请使用普通测试数据。")
    if action == "expect_text":
        await expect(target).to_contain_text(step.value, use_inner_text=True, timeout=ASSERT_SECONDS * 1000)
    elif action == "expect_value":
        if not await element.evaluate("field => field.matches('input,textarea,select')"):
            raise _Unavailable("目标控件不支持值断言，请核对选择器。")
        await expect(target).to_have_value(step.value, timeout=ASSERT_SECONDS * 1000)
    elif action == "click":
        return await cycle_targets.click(element, writes=writes)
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
        nonlocal target
        writes = scope.allow_writes
        selected = None
        if automatic and scope.navigator:
            from . import cycle_ui_agent
            if kind := cycle_ui_agent.goal(step, scope.dynamic):
                selected = await scope.navigator.pick(page, scope, kind, step.selector)
                if (kind == "click" and scope.environment and scope.environment.first_turn
                        and cycle_environment._MENU.fullmatch(step.selector)):
                    if not await selected.evaluate("""el => {
                        const panel = document.getElementById(el.getAttribute('aria-controls') || '');
                        return el.matches('button,[role=button]') && !el.closest('form,a,label')
                            && el.getAttribute('aria-expanded') !== 'true'
                            && (el.getAttribute('aria-haspopup') === 'menu' ||
                                (el.getAttribute('aria-expanded') === 'false' && panel && !panel.getClientRects().length));
                    }"""):
                        raise _Unavailable("未确认目标可以安全展开菜单，未在首问前执行其他操作。")
        elif automatic and scope.dynamic and step.action == "click":
            intent = cycle_dynamic.click_action(scope.dynamic, step.selector)
            if intent != "click":
                # The menu can be replaced during preview. Only retry observation.
                target = await cycle_dynamic.resolve(page, intent, step.selector, scope.dynamic)
        if scope.environment:
            await cycle_environment.verify(page, scope)
        if automatic and scope.dynamic and assertion:
            await scope.dynamic.check_upload(scope)
        if dynamic:
            scope.anchor = None
            return await cycle_dynamic.perform(page, scope, step, selected=selected)
        if scope.anchor and step.action == "expect_text":
            return await cycle_targets.anchor_assertion(page, scope.anchor, step, target, automatic=automatic)
        if automatic and scope.explored_path and step.action == "click":
            result = await cycle_targets.perform(page, origin, step.model_dump(), target, writes=writes,
                                                 explored_path=scope.explored_path, selected=selected)
        elif automatic:
            result = await cycle_targets.perform(page, origin, step.model_dump(), target, writes=writes,
                                                 dialogue=scope.dynamic, selected=selected)
        else:
            result = await _perform(page, origin, step, target, writes=writes)
        if not assertion:
            scope.anchor = result if step.action == "click" else None
        elif scope.anchor:
            await cycle_targets.anchor_assertion(page, scope.anchor, step, target, automatic=automatic)

    job = asyncio.create_task(action())
    try:
        extra = scope.dynamic.wait_seconds() if dynamic else 0
        if scope.navigator and dynamic and cycle_dynamic.dynamic_title(scope, step):
            extra += scope.navigator.budget
        if scope.navigator and not assertion:
            from . import cycle_ui_agent
            if cycle_ui_agent.goal(step, scope.dynamic):
                extra += (2 if step.action == "send" else 1) * scope.navigator.budget
        async with asyncio.timeout(ACTION_SECONDS + extra + 1):
            while not job.done():
                await asyncio.wait([job], timeout=LIVE_INTERVAL)
                scope.check()
                if not job.done():
                    await live()
            message = await job
        await scope.check_page(page)
        if scope.environment:
            await cycle_environment.verify(page, scope)
        if not scope.on_target(page.url):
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
    if cycle_business.requires_write([step]) and not scope.allow_writes:
        raise _Unavailable("此操作需要写入授权，未操作页面。")
    if scope.navigator:
        from . import cycle_ui_agent
        if cycle_dynamic.capture_absence(scope, step) or cycle_dynamic.dynamic_title(scope, step):
            return None
        if cycle_ui_agent.goal(step, scope.dynamic):
            # The target is selected from a fresh observation after preview.
            return None
    action = scope.dynamic.action if scope.dynamic else step.action
    if scope.dynamic and action == "click":
        action = cycle_dynamic.click_action(scope.dynamic, step.selector)
    if action in cycle_dynamic.ACTIONS or action in {"agent_choice", "agent_trigger"}:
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

    async with AsyncExitStack() as stack:
        try:
            pw = await browser_runtime.driver(stack)
            page = await _launch(pw, browser_path, stack=stack)
            page.set_default_timeout(ACTION_SECONDS * 1000)
        except browser_runtime.Failure as exc:
            raise _Unavailable(str(exc)) from None
        async with scope.observe(page):
            yield page, scope


async def _run(origin, steps, allow_writes, progress, frame, stopping, browser_path, case):
    async with isolated_page(origin, allow_writes, stopping, browser_path) as (page, scope):
        scope.explored_path = case.get("explored_path", "")
        return await _run_steps(page, scope, origin, steps, progress, frame, case=case)


async def _run_steps(page, scope, origin, steps, progress, frame, *, case=None):
    """One plan, one set of evidence rules for both browser modes."""
    from . import cycle_business, cycle_dynamic
    scope.dynamic = cycle_dynamic.State() if cycle_business.dynamic(steps) else None
    scope.navigator = (case or {}).get("_navigator")
    if scope.navigator:
        from .cycle_ui_goals import BusinessGoal
        scope.business_goal = BusinessGoal.from_steps(steps, case)
        scope.navigator.notify(f"业务目标 · {scope.business_goal.purpose} · "
                               f"{len(steps)} 步，{len(scope.business_goal.checks)} 项核验。")
    if scope.dynamic and case and case.get("_ui_experience") is not None:
        scope.dynamic.experience = case["_ui_experience"]
        scope.dynamic.notify = case.get("_ui_event")
    if not any(step.action == "upload" for step in steps):
        return await _execute_steps(page, scope, origin, steps, progress, frame, case)
    async with scope.dynamic.observe_uploads(page):
        return await _execute_steps(page, scope, origin, steps, progress, frame, case)


async def _prepare(page, scope, steps, case, snapshot):
    """Show preparation within the opening step. Never replay a setup mutation."""
    from playwright.async_api import Error
    from . import cycle_environment

    scope.environment = cycle_environment.Environment(case, steps, scope.allow_writes)
    env = scope.environment
    emit = env.emit

    def notify(text):
        scope.dynamic.status = text
        emit(text)

    env.emit = notify
    task = asyncio.create_task(env.prepare(page, scope, steps))
    try:
        extra = REPLY_SECONDS + TITLE_SECONDS if env.mode == "existing" else 0
        if scope.navigator and env.mode != "continue":
            extra += (3 if env.mode == "existing" else 2) * scope.navigator.budget
        async with asyncio.timeout(3 * ACTION_SECONDS + extra):
            while not task.done():
                await asyncio.wait([task], timeout=LIVE_INTERVAL)
                scope.check()
                if not task.done():
                    await snapshot("live")
            await task
        if env.first_turn:
            return "已核对独立空白页，首次发送后再核验会话标识。"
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
            announce("入口加载 · 浏览器加载页面，核对 Agent 操作目标。" if index == 1 else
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
                await scope.settle()
                await scope.check_page(page)
                scope.phase = "prepare"
                if announce:
                    announce("会话准备 · 入口已打开，开始核对会话。")
                actual = await _prepare(page, scope, steps, case, snapshot)
            if index == 1 and status == "passed" and scope.navigator and not scope.navigator.trace:
                from . import cycle_ui_agent
                if not any(cycle_ui_agent.goal(s, None) for s in steps[1:]):
                    # A read-only inspection with no intermediate control action.
                    await scope.navigator.pick(page, scope, "inspect")
            await scope.settle()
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
    return evidence


def _validate_case(origin, case, allow_writes):
    try:
        origin = cycle_runner.validate_origin(origin)
        if not case["case_id"] or not isinstance(allow_writes, bool):
            raise ValueError
        if case.get("auto_ui"):
            from . import cycle_business
            steps = cycle_ui.check_coverage(case["steps"], case["content"], case["entry_path"])
            source = case["content"]["steps"]
            if source and cycle_business.requires_fresh(source[0].get("action", "")):
                if not isinstance(case.get("environment"), dict) or case["environment"].get("mode") != "fresh":
                    raise ValueError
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
        evidence = asyncio.run(_run(origin, steps, allow_writes, progress, frame, stopping, browser_path, case))
    except (ImportError, _Unavailable) as error:
        message = str(error) if isinstance(error, _Unavailable) else "请在个人版环境中安装 Playwright 浏览器依赖。"
        evidence = [_evidence(steps[0], 1, "unverified", message, start)]
        frame(_meta(steps[0], 1, "after", "unverified", message), None)
        progress(evidence[0].copy())
        return {**_result(case, evidence, start), "runtime_unavailable": True}
    return _result(case, evidence, start)
