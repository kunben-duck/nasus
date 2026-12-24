"""Run-local business conversations. Never persist page IDs, routes, titles or replies."""
from __future__ import annotations

import asyncio
import re
from threading import Lock
from time import monotonic

import httpx

from . import cycle_dynamic, cycle_targets, cycle_ui_runner as runner

SEED = "nasus 测试会话"
_NEW = re.compile(r"^(?:[+＋]\s*)?(?:(?:新建|开启|创建|发起|开始)(?:一个)?新?(?:会话|对话|聊天)|"
                  r"新(?:会话|对话|聊天)|new (?:conversation|chat))$", re.I)
_DEFAULT = re.compile(r"^(?:新(?:建的?)?(?:会话|对话|聊天)|未命名(?:会话|对话)?|new (?:conversation|chat))?$", re.I)
_MESSAGES = (cycle_dynamic._REPLIES + ",[data-message-author-role],[data-message-role=user],"
             "[data-role=user],[data-author=user],.user-message")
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

    def bind(self, origin, instance, marker):
        with self._lock:
            if (origin, instance) in self._assigned or (origin, marker) in self._used:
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


async def _active(page):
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
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", marker) or marker.lower() in {"new", "draft", "null", "undefined"}:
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
        if not env.marker or await _active(page) != env.marker:
            raise runner._Unavailable(_CHANGED)


async def verify_before_send(page, scope):
    env, state = scope.environment, scope.dynamic
    if env.mode == "fresh" and not state.turns:
        baseline = env.initial_title
        if baseline is None and state.agent_name:
            baseline = state.before.get("会话标题", state.before.get("对话标题"))
        if baseline is not None and await _title(page) != baseline:
            raise runner._Unavailable("首问前的会话标题与约定的初始标题不符，未发送消息。")
        if (state.agent_name or state.immediate_topic) and await page.locator(_MESSAGES).filter(visible=True).count():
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

    async def _create(self, page, scope):
        from playwright.async_api import TimeoutError as BrowserTimeout

        self.emit("正在识别唯一的新建会话入口，核对当前会话状态。")
        entry = page.get_by_role("button", name=_NEW).or_(page.get_by_role("link", name=_NEW)).filter(visible=True)
        try:
            await entry.first.wait_for(timeout=cycle_targets.RESOLVE_SECONDS * 1000)
        except BrowserTimeout:
            raise runner._Unavailable("未识别到新建会话入口，不使用当前会话代替。") from None
        handle = await cycle_targets._control(entry)
        prior = set(await page.locator(_HISTORY).evaluate_all("nodes => nodes.map(" + _ID + ")"))
        prior.add(await _active(page))
        self.emit("仅点击一次新建会话，核对新实例、消息区和标题。")
        await _click(page, scope, handle)
        end = monotonic() + runner.ASSERT_SECONDS
        seen, since, title = "", monotonic(), None
        while monotonic() < end:
            await _check_page(page, scope)
            marker = await _active(page)
            # The old heading can collapse while the new chat is being created.
            # Inspect the title only after the new instance has settled.
            clean = (marker and marker not in prior and not scope.pending
                     and not await page.locator(_MESSAGES).filter(visible=True).count())
            if clean:
                title = await _title(page)
                clean = title == self.initial_title if self.initial_title is not None else placeholder(title or "")
            if not clean or seen != marker:
                seen, since = marker if clean else "", monotonic()
            elif monotonic() - since >= 0.3:
                self.instances.bind(scope.url, self.instance, marker)
                self.marker = marker
                self.emit("已核对独立的新会话标记，未沿用已有消息。")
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
        target = await cycle_dynamic.resolve(page, "send", selector)
        control = await cycle_targets._control(target)
        await verify(page, scope)
        await cycle_dynamic._send(page, control, scope, SEED)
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
