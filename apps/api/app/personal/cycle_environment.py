"""Run-local business conversations. Never persist page IDs, routes, titles or replies."""
from __future__ import annotations

import asyncio
import re
from threading import Lock
from time import monotonic

import httpx

from . import cycle_chat_controls, cycle_dynamic, cycle_targets, cycle_ui_runner as runner

SEED = "nasus 测试会话"
_DEFAULT = re.compile(r"^(?:新(?:建的?)?(?:会话|对话|聊天)|未命名(?:会话|对话)?|new (?:conversation|chat))?$", re.I)
_MESSAGES = (cycle_dynamic._REPLIES + ",[data-message-author-role],[data-message-role=user],"
             "[data-role=user],[data-author=user],.user-message")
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


async def _active(page, *, strict=False):
    # Only read application-declared conversation IDs, never URL parameters,
    # storage, cookies or arbitrary item text. Several markers must agree.
    markers = set(await page.locator(_ACTIVE).filter(visible=True).evaluate_all(
        "nodes => nodes.map(" + _ID + ")"))
    if len(markers) > 1:
        raise runner._Unavailable("页面存在多个活动会话标记，未选择其中任意一项。")
    marker = next(iter(markers), "")
    if not marker:
        # Some clients use a canonical /chat/<id> route instead of a DOM marker.
        marker = await page.evaluate(r"""() => {
            const path = /^#!?\//.test(location.hash) ? location.hash.split('?')[0] : location.pathname;
            return path.match(/\/(?:chats?|conversations?|c)\/([A-Za-z0-9_-]{1,128})\/?$/i)?.[1] || '';
        }""")
    if not marker or marker.lower() in {"new", "draft", "null", "undefined"}:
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
        if not env.marker or await _active(page) != env.marker:
            raise runner._Unavailable(_CHANGED)


async def verify_before_send(page, scope):
    env, state = scope.environment, scope.dynamic
    if env.mode == "fresh" and not state.turns:
        baseline = env.initial_title
        if baseline is None:
            baseline = state.before.get("会话标题", state.before.get("对话标题"))
        if baseline is not None and await _title(page) != baseline:
            raise runner._Unavailable("首问前的会话标题与约定的初始标题不符，未发送消息。")
        if await page.locator(_SURFACE_MESSAGES).filter(visible=True).count():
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


def _first_question(steps):
    """Only a first send and its explicit Agent selection can use an unbound page."""
    if (not steps or steps[0].action != "open" or sum(step.action == "send" for step in steps) != 1
            or any(s.action == "upload" for s in steps)):
        return False
    clicks = []
    for step in steps[1:]:
        if step.action == "send":
            return (not clicks or clicks == ["知识问答"] or
                    len(clicks) == 2 and bool(cycle_chat_controls.AGENT.fullmatch(clicks[0])) and bool(clicks[1]))
        if step.action == "click":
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
        self.initial_title = env.get("initial_title")
        if any(s.action == "expect_topic" for s in steps) and (self.mode != "fresh" or self.initial_title != ""):
            raise runner._Unavailable("首问主题核验须使用空标题的独立新会话，未操作页面。")
        if self.initial_title is not None and (self.mode != "fresh" or not isinstance(self.initial_title, str)
                                               or not placeholder(self.initial_title)):
            raise runner._Unavailable("初始标题与新会话准备计划不一致，未操作页面。")
        self.marker = ""

        # Only a fresh dialogue may enter a provisional state. Uploads and
        # dependencies require a business ID before touching the page.
        self.first_turn = None
        self.can_defer = self.mode == "fresh" and _first_question(steps)

    def bind(self, scope, marker):
        self.instances.bind(scope.url, self.instance, marker, submitted=self.first_turn is not None)
        self.marker = marker
        self.emit("已核对首问后的独立会话标识。" if self.first_turn else "已核对独立的新会话标记，未沿用已有消息。")

    async def _create(self, page, scope):
        from . import cycle_entry, cycle_first_turn

        probe = cycle_first_turn.FirstTurn(self) if self.can_defer else None
        experience = scope.dynamic.experience
        self.emit("正在判断会话是否为空白首问页，探查可用的新建入口。")

        async def blank():
            return await probe.pin(page, scope)

        if scope.navigator:
            handle = await scope.navigator.pick(page, scope, "new", probe=probe)
            if handle is None:
                return
            strategy = ""
        else:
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
        if scope.navigator:
            from .cycle_ui_transition import Transition
            recovery = await Transition.start(page, scope, probe)
            try:
                await scope.navigator.activate_new(page, scope, handle)
                if recovery and await recovery.recover(page, scope):
                    return
            finally:
                if recovery:
                    await recovery.document.dispose()
        else:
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
            clean = (marker and marker not in prior and not scope.pending
                     and not await page.locator(_SURFACE_MESSAGES).filter(visible=True).count())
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
        raise runner._Unavailable("未确认独立的新会话，请核对活动会话标记或会话路由，未重复点击。")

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
