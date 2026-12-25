"""Run-local business conversations. Never persist page IDs, routes, titles or replies."""
from __future__ import annotations

import asyncio
import re
from threading import Lock
from time import monotonic

import httpx

from . import cycle_chat_controls, cycle_dynamic, cycle_reply_surface, cycle_targets, cycle_ui_runner as runner

SEED = "nasus 测试会话"
_DEFAULT = re.compile(r"^(?:新(?:建的?)?(?:会话|对话|聊天)|未命名(?:会话|对话)?|new (?:conversation|chat))?$", re.I)
_MESSAGES = cycle_chat_controls.MESSAGES
# A history preview can have exactly the same markup as a live message.
# Keep _MESSAGES broad for masking and excluding unsafe click targets.
_HISTORY_AREAS = ("aside,nav,[role=navigation],[data-testid=conversation-list],[data-testid=chat-list],"
                  "[data-testid=conversation-item],[data-testid=chat-item],.conversation-list,"
                  ".conversation-item,.chat-history-item,.chat-sidebar,[data-testid=chat-sidebar]")
_SURFACE_EXCLUDE = _HISTORY_AREAS + ",[data-nasus-mask],[inert],[hidden],[aria-hidden=true]"
_SURFACE_MESSAGES = f":is({_MESSAGES}):not(:is({_SURFACE_EXCLUDE}),:is({_SURFACE_EXCLUDE}) *)"
_ACTIVE = ("[data-active-conversation-id],[data-active-chat-id],"
           ":is(main,[role=main],body,[aria-current=true],[aria-current=page]):is([data-conversation-id],[data-chat-id])")
_HISTORY = (":is(aside,nav,[role=navigation],[data-testid=conversation-list]) "
            ":is(button,a[href],[role=button],[role=link]):is([data-conversation-id],[data-chat-id])")
_ID = """el => el.getAttribute('data-active-conversation-id') || el.getAttribute('data-active-chat-id')
    || el.getAttribute('data-conversation-id') || el.getAttribute('data-chat-id') || ''"""
_MISSING = "没有可核验的本轮前置会话，未在当前页面继续操作。请重新验证前置场景。"
_CHANGED = "活动会话已改变或无法核对，已停止后续操作，请核对本轮测试数据。"


class Instances:
    """Shared only by workers in this run, including workers on distinct event loops."""
    def __init__(self):
        self._lock = Lock()
        self._assigned = {}
        self._used = set()

    def bind(self, origin, instance, marker, *, submitted=False):
        with self._lock:
            if (origin, instance) in self._assigned or (origin, marker) in self._used:
                if submitted:
                    raise runner._Unavailable("首问已发送，但会话与本轮其他实例重复，未重复发送。")
                raise runner._Unavailable("新会话与本轮已分配的实例重复，未在该会话中准备数据。")
            self._assigned[origin, instance] = marker
            self._used.add((origin, marker))

    def retain(self, labels):
        """Keep only confirmed business markers for a scoped continuation in this process."""
        resumed = Instances()
        with self._lock:
            for (origin, instance), marker in self._assigned.items():
                if instance in labels:
                    resumed.bind(origin, instance, marker)
            # Even a failed setup may have consumed its new conversation.
            resumed._used.update(self._used)
        return resumed

    def lookup(self, origin, instance):
        with self._lock:
            marker = self._assigned.get((origin, instance))
        if not marker:
            raise runner._Unavailable(_MISSING)
        return marker


def placeholder(value):
    return bool(_DEFAULT.fullmatch(value.strip()))


# A route can identify a conversation by itself only when it says so.
_ROUTE_ID = r"""url => {
    const path = /^#!?\//.test(url.hash) ? url.hash.split('?')[0] : url.pathname;
    return path.match(/\/(?:chats?|conversations?|c)\/([A-Za-z0-9_-]{1,128})\/?$/i)?.[1] || '';
}"""
# An opaque leaf is useful as a veto for a known link. It cannot identify
# an active conversation, even at the authorized entry. FirstTurn alone
# may bind a newly appended leaf after verifying the user's first reply.
_OPAQUE = r"""url => {
    const leaf = url.pathname.match(/\/([a-z0-9][a-z0-9_-]{11,63})\/?$/i)?.[1] || '';
    return /[0-9]/.test(leaf) && /[a-z]/i.test(leaf) &&
        (/^[a-f0-9]{12,32}$/i.test(leaf) || /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(leaf)
         || (leaf.length >= 16 && /[a-z]/.test(leaf) && /[A-Z]/.test(leaf))) ? leaf : '';
}"""
_EXCLUDED_ID = "url => (" + _ROUTE_ID + ")(url) || (" + _OPAQUE + ")(url)"


async def has_messages(page):
    """Keep old explicit-role vetoes and include generic conversation layouts."""
    return (bool(await page.locator(_SURFACE_MESSAGES).filter(visible=True).count())
            or await cycle_reply_surface.has_messages(page))


async def _active(page, *, strict=False):
    # Only read application-declared conversation IDs, never URL parameters,
    # storage, cookies or arbitrary item text. Several markers must agree.
    markers = set(await page.locator(_ACTIVE).filter(visible=True).evaluate_all(
        "nodes => nodes.map(" + _ID + ")"))
    if len(markers) > 1:
        raise runner._Unavailable("页面存在多个活动会话标记，未选择其中任意一项。")
    marker = next(iter(markers), "")
    reserved = {"new", "draft", "null", "undefined"}
    if marker.lower() in reserved:
        marker = ""
    if strict or not marker:
        route = await page.evaluate("() => (" + _ROUTE_ID + ")(location)")
        if route and route.lower() not in reserved:
            if marker and marker != route:
                raise runner._Unavailable("会话标识与当前页面路由冲突，已停止操作，未重复发送。")
            marker = route
    if not marker:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", marker):
        if strict:
            raise runner._Unavailable("页面已有无法核对的会话标识，未将其当作空白会话。")
        return ""
    return marker


async def _title(page):
    target = await cycle_dynamic._title(page, "会话标题", True)
    if await cycle_targets._count(target):
        return await cycle_dynamic._value(target)
    return None


async def _check_page(page, scope):
    await scope.check_page(page)
    scope.check()
    if not scope.permitted(httpx.URL(page.url)):
        raise runner._Unavailable("准备环境时离开了已授权入口，未继续执行。")


async def verify(page, scope):
    if env := scope.environment:
        await _check_page(page, scope)
        if env.first_turn:
            return await env.first_turn.verify(page, scope)
        if getattr(env, "bound_route", None):
            # An inferred identity is valid only in its original document.
            route, document = env.bound_route
            if not env.marker or page.url != route or not await document.evaluate("d => d === document"):
                raise runner._Unavailable(_CHANGED)
            current = await _active(page, strict=True)
            if current and current != env.marker:
                raise runner._Unavailable(_CHANGED)
            return
        if not env.marker or await _active(page, strict=bool(getattr(scope, "navigator", None))) != env.marker:
            raise runner._Unavailable(_CHANGED)


async def verify_before_send(page, scope):
    env, state = scope.environment, scope.dynamic
    if env.mode == "fresh" and not state.turns:
        if getattr(scope, "navigator", None) and not env.first_turn:
            from . import cycle_ui_scene
            if (await cycle_ui_scene.read(page)).prior_content:
                raise runner._Unavailable("会话记录区已出现内容，无法确认首问前提，未发送消息。")
        baseline = env.initial_title
        if baseline is None:
            baseline = state.before.get("会话标题", state.before.get("对话标题"))
        if state.absent_titles and await _title(page) is not None:
            raise runner._Unavailable("记录首问前状态后标题提前出现，未将其当作首问生成的标题。")
        if baseline is not None and await _title(page) != baseline:
            raise runner._Unavailable("首问前的会话标题与约定的初始标题不符，未发送消息。")
        if await has_messages(page):
            raise runner._Unavailable("会话已出现消息，无法确认首问前提，未发送消息。")
    await verify(page, scope)


async def _click(page, scope, handle):
    await _check_page(page, scope)
    await cycle_targets.check_origin(handle, scope.url)
    if not await handle.evaluate("""el => {
        if (el.closest('[data-nasus-mask],[download]') || el.matches(':disabled,[aria-disabled=true]') ||
            (el.form && el.type !== 'button')) return false;
        const link = el.closest('a[href]');
        return !link || (link.origin === location.origin && (!link.target || link.target === '_self'));
    }"""):
        raise runner._Unavailable("会话入口不是可安全操作的同页控件，未点击。")
    await cycle_targets.click(handle, writes=scope.allow_writes)


_MENU = re.compile(r"^(?:更多|其他|工具|会话|对话|助手|功能|Agent)?菜单$", re.I)


def _first_question(steps, *, menus=False):
    """Only a first send and its explicit Agent selection can use an unbound page."""
    if (not steps or steps[0].action != "open" or sum(step.action == "send" for step in steps) != 1
            or any(s.action == "upload" for s in steps)):
        return False
    clicks = []
    for step in steps[1:]:
        if step.action == "send":
            return (not clicks or len(clicks) == 1 and bool(cycle_chat_controls.DIRECT_MODE.fullmatch(clicks[0])) or
                    len(clicks) == 2 and bool(cycle_chat_controls.AGENT.fullmatch(clicks[0])) and bool(clicks[1]))
        if step.action == "click":
            # Menu expansion is constrained again against the live element before activation.
            if menus and not clicks and _MENU.fullmatch(step.selector):
                continue
            clicks.append(step.selector)
        elif step.action != "capture" or step.selector not in {"会话标题", "对话标题"}:
            return False
    return False


class Environment:
    def __init__(self, case, steps, writes):
        self.instances = case.get("_instances")
        self.emit = case.get("_prepare_event", lambda _text: None)
        env = case["environment"]
        if (not writes or not case.get("auto_ui") or not isinstance(self.instances, Instances)
                or not isinstance(env, dict) or env.get("mode") not in ("fresh", "existing", "continue")
                or not isinstance(env.get("instance"), str) or not env["instance"]
                or not any(step.action in {"upload", "send"} for step in steps)):
            raise runner._Unavailable("未确认本轮自主准备会话、写入授权或执行范围，未操作页面。")
        self.mode, self.instance = env["mode"], env["instance"]
        self.entry_path = case.get("entry_path", "")
        self.initial_title = env.get("initial_title")
        if any(s.action == "expect_topic" for s in steps) and (self.mode != "fresh" or self.initial_title != ""):
            raise runner._Unavailable("首问主题核验须使用空标题的独立新会话，未操作页面。")
        if self.initial_title is not None and (self.mode != "fresh" or not isinstance(self.initial_title, str)
                                               or not placeholder(self.initial_title)):
            raise runner._Unavailable("初始标题与新会话准备计划不一致，未操作页面。")
        self.marker = ""
        self.bound_route = None

        # Only a fresh dialogue may enter a provisional state. Uploads and
        # dependencies require a business ID before touching the page.
        self.first_turn = None
        self.absent_on_entry = False
        self.can_defer = self.mode == "fresh" and _first_question(steps, menus=bool(case.get("_navigator")))

    def bind(self, scope, marker):
        self.instances.bind(scope.url, self.instance, marker, submitted=self.first_turn is not None)
        self.marker = marker
        self.emit("已核对首问后的独立会话标识。" if self.first_turn else "已核对独立的新会话标记，未沿用已有消息。")

    async def _create(self, page, scope):
        from . import cycle_entry, cycle_first_turn

        probe = cycle_first_turn.FirstTurn(self) if self.can_defer else None
        if probe and self.entry_path:
            # Even if the site immediately canonicalized a deep link to its
            # blank home, the original conversation can never be a fresh ID.
            previous = await page.evaluate("path => (" + _EXCLUDED_ID + ")(new URL(path, location.origin))",
                                           self.entry_path)
            if previous:
                probe.prior.add(previous)
        experience = scope.dynamic.experience
        self.emit("正在判断会话是否为空白首问页，探查可用的新建入口。")

        async def blank():
            return await probe.pin(page, scope)

        if scope.navigator:
            # The controller owns the complete goal, including confirmation after
            # the click. Never drop into the legacy polling path mid-decision.
            await scope.navigator.prepare_session(page, scope, self, probe)
            return
        handle, strategy = await cycle_entry.discover(
            page, scope, self.emit, experience, blank=blank if probe else None)
        if handle is None:
            experience.remember("new", strategy)
            return
        prior = await cycle_first_turn.history(page)
        previous = await _active(page)
        if previous:
            prior.add(previous)
        if probe:
            probe.prior.update(prior)
            probe.transition = bool(previous)
        self.emit("仅点击一次新建会话，核对新实例、消息区和标题。")
        await cycle_entry.activate(page, scope, handle)
        end = monotonic() + runner.ASSERT_SECONDS
        seen, since, title = "", monotonic(), None
        while monotonic() < end:
            await _check_page(page, scope)
            marker = await _active(page)
            if not marker and probe and await probe.pin(page, scope):
                experience.remember("new", strategy)
                return
            # The old heading can collapse while the new chat is being created.
            # Inspect the title only after the new instance has settled.
            clean = marker and marker not in prior and not scope.pending and not await has_messages(page)
            if clean:
                title = await _title(page)
                clean = title == self.initial_title if self.initial_title is not None else placeholder(title or "")
            if not clean or seen != marker:
                seen, since = marker if clean else "", monotonic()
            elif monotonic() - since >= 0.3:
                self.bind(scope, marker)
                experience.remember("new", strategy)
                return
            await asyncio.sleep(0.1)
        if self.initial_title is not None and title != self.initial_title:
            raise runner._Unavailable("新会话标题与约定的初始标题不符，未发送消息。")
        reason = ("页面仍显示原有或历史会话标识" if marker and marker in prior else
                  "未确认新的稳定会话标识和空白状态")
        raise runner._Unavailable(f"{reason}，未重复点击。本周期未授权模型驱动 UI 执行，普通重试沿用原授权。")

    async def _resume(self, page, scope):
        self.marker = self.instances.lookup(scope.url, self.instance)
        self.emit("正在核对本轮前置场景创建的会话实例。")
        if await _active(page) != self.marker:
            candidates = [el for el in await page.locator(_HISTORY).filter(visible=True).element_handles()
                          if await el.evaluate(_ID) == self.marker]
            if len(candidates) != 1 or await candidates[0].evaluate(_ID) != self.marker:
                raise runner._Unavailable(_MISSING)
            await _click(page, scope, candidates[0])
        end = monotonic() + runner.ASSERT_SECONDS
        while monotonic() < end:
            await _check_page(page, scope)
            if await _active(page) == self.marker and not scope.pending:
                await asyncio.sleep(0.25)
                await verify(page, scope)
                self.emit("已核对前置场景的会话实例，继续本场景，不重复准备数据。")
                return
            await asyncio.sleep(0.1)
        raise runner._Unavailable(_MISSING)

    async def _seed(self, page, scope, steps):
        self.emit("正在独立会话中发送一次已授权的测试消息，建立已有会话前提。")
        selector = next((s.selector for s in steps if s.action == "send"), "")
        if scope.navigator:
            control = await scope.navigator.pick(page, scope, "composer", selector)
        else:
            target = await cycle_dynamic.resolve(page, "send", selector)
            control = await cycle_targets._control(target)
        await verify(page, scope)
        await cycle_dynamic._send(page, control, scope, SEED, selector)
        # Preparation is never evidence that an actual case turn has passed.
        scope.dynamic.turns = 0
        scope.dynamic.reply = ""
        end = monotonic() + runner.TITLE_SECONDS
        while monotonic() < end:
            await verify(page, scope)
            title = await _title(page)
            if title and not placeholder(title) and not scope.pending:
                await asyncio.sleep(0.3)
                if await _title(page) == title:
                    self.emit("已观察到准备消息的独立回复及非默认标题，基准值仅用于本场景。")
                    return
            await asyncio.sleep(0.1)
        raise runner._Unavailable("已发送准备消息，未确认已有会话的稳定标题，不重复发送。")

    async def prepare(self, page, scope, steps):
        if self.mode == "continue":
            await self._resume(page, scope)
        else:
            await self._create(page, scope)
            if self.mode == "existing":
                await self._seed(page, scope, steps)
        await verify(page, scope)
