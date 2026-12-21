"""Find the user's business controls without modifying the reviewed test oracle."""
from __future__ import annotations

import asyncio
from queue import SimpleQueue
from threading import BoundedSemaphore, Thread
from time import monotonic

from . import cycle_navigation, cycle_perception as view, cycle_ui_runner as runner

# Extra navigation is allowed only before the first reviewed business operation.
# The browser lifetime, network rules, login handoff and frame store are shared
# with ordinary cases. No arbitrary selector or URL is accepted from a model.
ROUTE_SECONDS = 45
OBSERVE_GRACE = 0.55
MAX_REBINDS = 2
MAX_SCROLLS = 3
VISION_SECONDS = 12
_VISION_SLOTS = BoundedSemaphore(3)


async def _assist(log, brief, choices, scope):
    """A slow optional model must not hold a browser open or publish late events."""
    from . import cycle_vision
    if not _VISION_SLOTS.acquire(blocking=False):
        log.send("vision", "布局复核繁忙，继续本机选路。")
        return None
    messages = SimpleQueue()

    def worker():
        ref = None
        try:
            ref = cycle_vision.choose(log.ws, log.cycle, brief, choices,
                                      lambda msg: messages.put((False, msg)))
        except Exception:
            messages.put((False, "布局复核中断，结果未知，未自动重发。"))
        finally:
            messages.put((True, ref))
            _VISION_SLOTS.release()

    try:
        Thread(target=worker, name="nasus-layout", daemon=True).start()
    except RuntimeError:
        _VISION_SLOTS.release()
        log.send("vision", "无法启动布局复核，继续本机选路。")
        return None
    end = monotonic() + VISION_SECONDS
    while monotonic() < end:
        scope.check()
        while not messages.empty():
            done, value = messages.get()
            if done:
                return value
            log.send("vision", value)
        await asyncio.sleep(.05)
    log.send("vision", "布局复核超时，可能已计费，不重发。继续本机选路。")
    return None


class Explorer:
    def __init__(self, journey, case):
        self.log = journey
        self.goal = case.get("plan_source") == "goal"
        self.entry = case["entry_path"]
        self.brief = case.get("basis") or " ".join([case["point"], case["content"]["title"],
                                                     *(s["action"] for s in case["content"]["steps"])])
        self.navigator = cycle_navigation.Navigator(self.brief, memory=journey.memory)
        self.bound = None
        self.business_started = False
        self.route = []
        self.visual_checked = False
        self.adjusted = False
        self.remaining = ROUTE_SECONDS
        self.moves = 0
        self.scrolls = 0
        self.results = [s["value"] for s in case["steps"]
                        if self.goal and s["action"] == "expect_text" and not s["selector"]]
        self.already_visible = set()

    async def _choose(self, decision, scope):
        choices = decision.candidates
        if len(choices) > 1 and not self.visual_checked:
            self.visual_checked = True
            if self.log.reserve_visual():
                # The optional decision never grants a new operation. Re-check the
                # current scene after the call and discard stale recommendations.
                ref = await _assist(self.log, self.brief, choices, scope)
                if ref:
                    return next((c for c in choices if c.ref == ref), decision.control)
        return decision.control

    async def _observe(self, page, scope, origin):
        scope.check()
        await scope.check_page(page)
        scene = await view.observe(page, origin)
        scope.check()
        return scene

    async def _scroll(self, page, scope, step, frame):
        """A long dashboard may have another row of visible entry points below the fold."""
        if self.scrolls >= MAX_SCROLLS or self.business_started:
            return False
        self.log.check()
        scope.check()
        moved = await page.evaluate("""() => {
          const before = window.scrollY;
          window.scrollBy({top: Math.floor(innerHeight * 0.8), behavior: 'instant'});
          return window.scrollY > before;
        }""")
        if not moved:
            return False
        self.scrolls += 1
        self.log.send("recover", "当前视口未找到目标，向下查看下一屏可见控件。")

        async def snapshot(phase="live"):
            meta = runner._meta(step, self.log.step, phase)
            meta["action"] = "向下查看可见控件"
            frame(meta, await runner._capture(page, None, scope))

        await scope.settle(snapshot)
        await snapshot()
        return True

    def _match(self, scene, step):
        selected = view.match(scene, step)
        if self.goal and step["action"] == "fill":
            alternative = view.match(scene, dict(step, action="select"))
            if alternative and selected:
                raise runner._Unavailable("输入框与下拉框同时匹配该业务条件，无法确认唯一目标。")
            selected = selected or alternative
        return selected

    async def _wait_for_target(self, page, scope, origin, data):
        # Let menus and client-rendered forms settle before deciding this is a
        # dead end. After starting business actions only wait for that target.
        end = monotonic() + (2.8 if self.business_started else OBSERVE_GRACE)
        while True:
            scene = await self._observe(page, scope, origin)
            try:
                control = self._match(scene, data)
            except runner._Unavailable:
                if monotonic() >= end:
                    raise
                await asyncio.sleep(.12)
                continue
            if control or monotonic() >= end:
                return scene, control
            await asyncio.sleep(.12)

    async def _move(self, page, origin, scope, step, frame, scene, decision, selected):
        reset = decision.kind == "reset"
        label = "返回被测入口" if reset else "探索入口 · " + selected.name
        target = None

        async def shot(phase="live"):
            meta = runner._meta(step, self.log.step, "live")
            meta["action"] = label
            frame(meta, await runner._capture(page, target, scope))

        if not reset:
            try:
                target = await view.resolve(page, origin, selected)
            except runner._Unavailable:
                return False
        await shot()
        current = await self._observe(page, scope, origin)
        if current.fingerprint != scene.fingerprint:
            return False
        self.log.check()
        if reset:
            self.navigator.reset()
            self.log.send("recover", decision.reason)
            move = step.model_copy(update=dict(action="open", path=self.entry, selector="", value=""))
        else:
            try:
                target = await view.resolve(page, origin, selected)
            except runner._Unavailable:
                return False
            self.navigator.taken(scene, selected)
            self.log.send("navigate", "尝试可见入口 · " + selected.name, label=selected.name)
            move = step.model_copy(update=dict(action="click", path="", selector=selected.name, value=""))
        # Only menu clicks and reopening the original entry are possible here.
        # Once dispatched, a timeout never causes a second click.
        self.moves += 1
        status, _ = await runner._drive(page, origin, move, target, scope, shot)
        scope.check()
        if status != "passed":
            raise runner._Unavailable("未确认入口操作的结果，已停止探索。")
        target = None
        await scope.settle(shot)
        await shot()
        return True

    async def _search(self, page, scope, origin, step, frame):
        data = step.model_dump()
        changes = 0
        while True:
            scene, selected = await self._wait_for_target(page, scope, origin, data)
            count = len(scene.controls)
            self.log.send("observe", f"当前页面有 {count} 个可用候选，正在核对目标。", count=count)
            if selected:
                self.bound = selected
                try:
                    return await view.resolve(page, origin, selected)
                except runner._Unavailable:
                    if changes >= MAX_REBINDS:
                        raise
            elif self.business_started:
                raise runner._Unavailable("未找到下一项业务控件，已保留先前的操作，不自动重放。")
            else:
                decision = self.navigator.plan(scene, data)
                if decision.kind != "navigate" and await self._scroll(page, scope, step, frame):
                    continue
                if decision.kind == "stop" or self.moves >= 12:
                    raise runner._Unavailable(decision.reason if decision.kind == "stop" else "已达到探索步数上限。")
                self.log.send("plan", decision.reason, count=len(decision.candidates))
                selected = await self._choose(decision, scope)
                if await self._move(page, origin, scope, step, frame, scene, decision, selected):
                    continue
            changes += 1
            if changes > MAX_REBINDS:
                raise runner._Unavailable("页面持续变化，无法核对下一步。")
            self.log.send("recover", "页面在操作前已更新，丢弃旧候选后重新查找。")
            await asyncio.sleep(.15)

    async def locate(self, page, scope, origin, step, index, frame, snapshot):
        from playwright.async_api import Error
        self.log.focus(step, index)
        self.bound = None
        self.adjusted = False
        if step.action == "open":
            self.log.send("plan", "打开已授权的业务入口。" if index == 1 else "按已核对步骤打开同源页面。")
            return None
        if step.action.startswith("expect_"):
            # Never change pages, retry the business operation, or seek another
            # element merely to turn a failed expectation into a pass.
            return await runner._discover(page, step, scope, snapshot)
        start = monotonic()
        try:
            async with asyncio.timeout(max(.1, self.remaining) if not self.business_started else runner.ACTION_SECONDS):
                return await self._search(page, scope, origin, step, frame)
        except (TimeoutError, Error):
            raise runner._Unavailable("探索或控件定位超时，未重发操作。") from None
        finally:
            self.remaining -= monotonic() - start

    async def bind(self, page, scope, origin, step, target):
        """Rebind after the screenshot, while no business operation has been sent."""
        if step.action.startswith("expect_"):
            return target
        self.log.check()
        if step.action == "open":
            return target
        data = step.model_dump()
        for attempt in range(MAX_REBINDS + 1):
            try:
                current = await self._observe(page, scope, origin)
                matched = self._match(current, data)
                if matched is None:
                    raise runner._Unavailable("页面更新后未找到原业务控件。")
                target = await view.resolve(page, origin, matched)
                break
            except runner._Unavailable:
                if attempt == MAX_REBINDS or scope.problem:
                    raise
                self.log.send("recover", "控件在操作前发生变化，重新核对当前可见目标。")
                await asyncio.sleep(.2)
        if self.bound.name != matched.name:
            self.log.send("recover", "原控件已更新，按相同业务含义重新定位。")
        if self.results and step.action == "click":
            from . import cycle_targets
            from playwright.async_api import Error
            try:
                # Keep only a boolean per approved expected value. A static
                # status already on the landing page cannot prove a new query.
                for value in self.results:
                    if await page.locator("body").evaluate(cycle_targets._RENDERED_TEXT, value, timeout=800):
                        self.already_visible.add(value)
            except Error:
                raise runner._Unavailable("操作前页面正在更新，无法核对原有结果。") from None
        self.adjusted = step.action == "fill" and matched.role == "select"
        note = "按相同条件选择下拉选项" if self.adjusted else "已确认唯一控件"
        self.log.send("match", note + " · " + matched.name, label=matched.name)
        if not self.business_started:
            self.route = self.navigator.path
            self.business_started = True
        # Restore the configured write policy only for actual reviewed actions.
        scope.finding_route = False
        return target

    def outcome(self, step, status, actual):
        if (status == "passed" and step.action == "expect_text" and not step.selector
                and step.value in self.already_visible):
            status, actual = "unverified", "操作前页面已包含相同结果，无法证明本次操作生效。"
        if status == "unverified":
            self.log.send("stop", actual)
        elif step.action.startswith("expect_"):
            self.log.send("verify", "按用例原预期验证通过。" if status == "passed" else "实际结果与原预期不符。")
        return status, actual

    def finish(self, db, result):
        self.log.finish(db, result, self.route)
