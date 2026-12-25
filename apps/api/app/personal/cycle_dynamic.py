"""Case-local browser observations. Never persist page text, replies, files or DOM handles."""
from __future__ import annotations

import asyncio
from base64 import b64decode
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
import re
from time import monotonic

from . import cycle_chat_controls as chat, cycle_experience, cycle_files, cycle_intent, cycle_reply_surface
from . import cycle_targets as targets, cycle_ui_runner as runner, cycle_ui_titles

_TITLES = {"capture", "expect_title", "expect_changed", "expect_unchanged", "expect_length", "title_contains",
           "expect_topic"}
_AT_REPLY = {"expect_changed", "expect_topic"}
ACTIONS = _TITLES | {"send", "expect_reply", "press", "drag", "upload", "download", "expect_download"}
# Grant one bounded observation period for a slow first token or active
# stream. Never click again or extend an idle, unanswered interaction.
_STREAM_GRACE_SECONDS = 15.
_MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
_TITLE = ('[data-testid="conversation-title"],[data-testid="chat-title"],[data-nasus-title],'
          '[data-conversation-title],[data-chat-title],#conversation-title,#chat-title,.conversation-title,.chat-title,'
          '[data-testid=active-chat-title],[data-testid=active-conversation-title],[data-testid=session-title],'
          '[data-role=chat-title],[data-role=conversation-title],[data-session-title],.session-title,#session-title')
_PLACEHOLDER = re.compile(r"^(?:(?:正在)?(?:生成|思考|回答|加载|回复|输入|处理中|连接)(?:中)?(?:回复|答案)?|"
                          r"(?:thinking|loading|typing|generating|processing)(?: response)?)?[\s.。…·]*$", re.I)
_TITLE_LOADING = re.compile(r"^(?:正在)?(?:生成|总结|加载)(?:会话|对话)?标题(?:中)?[\s.。…·]*$")
MASK = (_TITLE + ',' + chat.MESSAGES + ',' + cycle_ui_titles.MASK +
        ',[role=log],[aria-live],h1,[role=heading],#title,[data-testid=title],'
        ':is(main,[role=main]):has([contenteditable][role=textbox]),'
        '[aria-label$="标题"],[aria-label$="title" i],'
        'aside,nav,[role=navigation],[data-testid=conversation-list]')
_UPLOAD = re.compile(r"^(?:(?:点击)?上传(?:文件|附件)?|文件上传|(?:添加)?附件|选择文件|"
                     r"upload(?: file| attachment)?|choose file)$", re.I)
_TITLE_LABEL = re.compile(r"^(?:(?:当前)?(?:会话|对话|聊天|页面)?标题|(?:conversation |chat )?title)$", re.I)
_CHAT_TITLE = re.compile(r"^(?:(?:当前)?(?:会话|对话|聊天)标题|(?:conversation |chat )title)$", re.I)
_CURRENT_AGENT = '[data-current-agent],[data-selected-agent],[data-active-agent],[data-testid=current-agent]'
_BUSY = '[aria-busy=true],[data-streaming=true],[data-status=streaming],[data-generating=true]'
_STOP = re.compile(r'^(?:停止(?:生成|回答|输出)|stop (?:generating|responding))$', re.I)
_UPLOADED = re.compile(r"上传(?:已)?(?:成功|完成)|(?:成功|完成)上传|uploaded|upload (?:successful|complete)", re.I)


def _contains_title(step, case):
    # Existing plans encode both display and containment as expect_text. Require
    # an explicit containment clause for this exact source step, label and value.
    if not (case and step.action == "expect_text" and _CHAT_TITLE.fullmatch(step.selector)):
        return False
    expected = case["content"]["steps"][step.source_step - 1]["expected"]
    for part in cycle_intent._parts(expected):
        label, sep, value = part.partition("包含")
        label = re.sub(r"(?:应该|应当|应)$", "", label.strip()).strip()
        if cycle_intent._QUOTE.fullmatch(label):
            label = label[1:-1]
        value = value.strip()
        if cycle_intent._QUOTE.fullmatch(value):
            value = value[1:-1]
        if sep and label == step.selector and value == step.value:
            return True
    return False


@dataclass
class State:
    experience: cycle_experience.Experience = field(default_factory=cycle_experience.Experience, repr=False)
    before: dict[str, str] = field(default_factory=dict, repr=False)
    absent_titles: set[str] = field(default_factory=set, repr=False)
    reply: str = field(default="", repr=False)
    turns: int = 0
    download: tuple[str, int] | None = None
    status: str = ""
    mask_target: bool = False
    require_receipt: bool = False
    success_messages: tuple[str, ...] = ()
    pending_files: list[bytes] = field(default_factory=list, repr=False)
    rejected: bool = False
    source: int = -1
    action: str = ""
    agent_trigger: str = ""
    agent_name: str = ""
    agent_button: object = field(default=None, repr=False)
    chat_started: bool = False
    immediate_topic: bool = False
    document: object = field(default=None, repr=False)
    query: str = field(default="", repr=False)
    title_at_reply: str | None = field(default=None, repr=False)
    observe_title: bool = False
    title_probe: cycle_ui_titles.Probe | None = field(default=None, repr=False)

    notify: Callable[[str], None] | None = field(default=None, repr=False)
    notices: set[str] = field(default_factory=set, repr=False)

    def recover(self, message):
        self.status = message
        if self.notify and message not in self.notices:
            self.notices.add(message)
            self.notify(message)

    def begin(self, step, steps, case):
        self.notices.clear()
        if step.action == "open":
            self.immediate_topic = any(s.action == "expect_topic" for s in steps)
        if self.source != step.source_step:
            self.source = step.source_step
            self.pending_files.clear()
            self.rejected = self.require_receipt = False
            self.success_messages = ()
        self.action = "title_contains" if _contains_title(step, case) else step.action
        self.mask_target = self.action in _TITLES
        if step.action == "click" and any(s.action == "send" for s in steps):
            if chat.AGENT.fullmatch(step.selector):
                self.agent_trigger = step.selector
                self.agent_name = ""
                self.agent_button = None
            elif (self.agent_trigger and not self.agent_name) or chat.DIRECT_MODE.fullmatch(step.selector):
                self.agent_name = step.selector
        if step.action == "send":
            # Exact-title or keyword-only plans may not have a capture step.
            self.observe_title = any(s.action in {"expect_title", "expect_text", "expect_length"}
                                     and _CHAT_TITLE.fullmatch(s.selector) for s in steps)
        if step.action == "upload":
            same = [s for s in steps if s.source_step == step.source_step]
            # A title can remain unchanged or below the limit even if no
            # submission took place. Require positive evidence in this case.
            self.require_receipt = any(s.action in {"expect_unchanged", "expect_length"} for s in same)
            self.success_messages = tuple(s.value for s in same if s.action == "expect_text"
                                          and _UPLOADED.search(s.value))
        self.status = {"upload": "正在识别文件控件并生成内存测试文件。",
                       "send": f"正在识别第 {self.turns + 1} 轮消息输入框与发送按钮。",
                       "download": "正在核对导出入口与下载来源。",
                       "capture": "正在核对场景前提与操作前状态。"}.get(step.action, "")
        if self.immediate_topic and self.action in _AT_REPLY:
            self.status = "正在核对首次收到稳定回复时的会话标题。"
        elif self.chat_started and self.action in _TITLES and self.action != "capture":
            self.status = "正在等待会话标题稳定并核对预期。"

    def wait_seconds(self):
        if self.action == "send":
            return runner.REPLY_SECONDS + _STREAM_GRACE_SECONDS
        if self.immediate_topic and self.action in _AT_REPLY:
            return 0
        if self.chat_started and self.action in _TITLES - {"capture", "expect_unchanged"}:
            return runner.TITLE_SECONDS
        return runner.ASSERT_SECONDS

    def _upload_result(self, body, ok):
        for data in self.pending_files:
            if data in body:
                if not ok:
                    self.rejected = True
                self.pending_files.remove(data)
                break

    @asynccontextmanager
    async def observe_uploads(self, page):
        """Passively correlate a response with the generated file, without routing or resending.

        Chromium may omit File bytes from Playwright's post_data_buffer for
        both raw files and FormData. Read only pending upload candidates.
        """
        from playwright.async_api import Error
        cdp = None
        uploads = {}
        tasks = set()

        def observe(response):
            req = response.request
            if self.pending_files and req.method in {"POST", "PUT", "PATCH"}:
                self._upload_result(req.post_data_buffer or b"", response.ok)

        def requested(event):
            req = event["request"]
            if (self.pending_files and req["method"] in {"POST", "PUT", "PATCH"}
                    and any(k.lower() == "content-type" and cycle_files.upload_media_type(v)
                            for k, v in req["headers"].items())):
                uploads[event["requestId"]] = self.source

        async def receipt(key, source, status):
            with suppress(Error, TimeoutError, ValueError):
                async with asyncio.timeout(1):
                    payload = await cdp.send("Network.getRequestPostData", {"requestId": key})
                if self.source == source and self.pending_files:
                    body = payload.get("postData", "")
                    raw = b64decode(body, validate=True) if payload.get("base64Encoded") else body.encode()
                    self._upload_result(raw, 200 <= status < 300)

        def responded(event):
            key = event["requestId"]
            if uploads.pop(key, None) == self.source and self.pending_files:
                task = asyncio.create_task(receipt(key, self.source, event["response"]["status"]))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

        try:
            # Keep the original event-only proof on browsers without CDP.
            # A missing payload can never satisfy a required receipt.
            with suppress(Error):
                cdp = await page.context.new_cdp_session(page)
                await cdp.send("Network.enable")
                cdp.on("Network.requestWillBeSent", requested)
                cdp.on("Network.responseReceived", responded)
            page.on("response", observe)
            yield
        finally:
            page.remove_listener("response", observe)
            self.pending_files.clear()
            if cdp:
                with suppress(Error):
                    await cdp.detach()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def check_upload(self, scope):
        end = monotonic() + min(runner.ASSERT_SECONDS, targets.RESOLVE_SECONDS)
        while self.require_receipt and self.pending_files and not self.rejected:
            scope.check()
            self.status = "正在核对本次测试文件的上传响应。"
            if monotonic() >= end:
                raise runner._Unavailable("仅确认文件已选择，未收到可核对的上传响应，未重复提交。")
            await asyncio.sleep(0.1)
        if self.rejected:
            raise runner._Unavailable("上传请求返回失败，无法确认本次上传。")


async def _rendered_empty(locator):
    return await locator.count() == 1 and await locator.evaluate("""el =>
        el.matches('h1,h2,[role=heading],div,span') && !el.textContent.trim() &&
        el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible'""")


async def _title(page, name, capture, state=None):
    label = targets._name(name)
    match = page.get_by_label(label).or_(page.get_by_test_id(name)).or_(page.get_by_title(label))
    if not _TITLE_LABEL.fullmatch(name):
        return match.filter(visible=True)
    # A historical item's heading cannot establish the active conversation title.
    from . import cycle_environment
    excluded = f':is({cycle_environment._SURFACE_EXCLUDE})'
    active = page.locator(f':not({excluded},{excluded} *)')
    # An explicitly current row with a conversation ID is an active surface.
    current = ':is([aria-current=true],[aria-current=page]):is([data-chat-id],[data-conversation-id])'
    active = active.or_(page.locator(f'{current},{current} *'))
    if _CHAT_TITLE.fullmatch(name):
        excluded = f':is({cycle_environment._MESSAGES},{cycle_ui_titles.EXCLUDE})'
        active = active.and_(page.locator(f':not({excluded},{excluded} *)'))
    labelled = match.or_(page.get_by_label(_CHAT_TITLE)).and_(active)
    marked = page.locator(_TITLE).and_(active)
    target = await chat.choose(state, "title", labelled, marked)
    if await target.count():
        return target
    # An empty h1 may collapse to zero height. Require a rendered placeholder,
    # never infer an empty title just because a locator failed.
    if capture and await _rendered_empty(labelled.or_(marked)):
        return labelled.or_(marked)
    if name.casefold() in {"标题", "title", "页面标题"}:
        return page.locator("h1,[role=heading][aria-level='1'],#title,[data-testid=title]").filter(visible=True)
    return target


def click_action(state, name):
    if name and state.agent_name == name:
        return "agent_choice"
    if name and state.agent_trigger == name:
        return "agent_trigger"
    return "click"


async def _candidate(page, action, name, state=None):
    if action in _TITLES:
        return await _title(page, name, action == "capture", state)
    if action in {"agent_choice", "agent_trigger", "submit"}:
        return await chat.clickable(page, state, action, name)
    if action == "upload":
        files = page.locator('input[type=file]:not([webkitdirectory])')
        if not name:
            visible = files.filter(visible=True)
            if await visible.count():
                return visible
        label = targets._name(name) if name else _UPLOAD
        # A hidden file field is eligible only via its unique explicit label.
        labelled = page.get_by_label(label).or_(page.get_by_title(label))
        if name:
            labelled = labelled.or_(page.get_by_test_id(name))
        if await files.and_(labelled).count():
            return files.and_(labelled)
        # Component libraries often create the input lazily in a button's
        # click handler. Accept only a chooser emitted by that explicit click.
        return page.get_by_role("button", name=label).filter(visible=True)
    if action == "send":
        return await chat.composer(page, state, name)
    if action == "download":
        return targets._controls(page, "click", name)
    if action == "press":
        return targets._controls(page, "press", name)
    if action in {"drag", "drop"}:
        label = targets._name(name)
        return (page.get_by_text(name, exact=True).or_(page.get_by_label(label))
                .or_(page.get_by_test_id(name)).filter(visible=True))
    raise runner._Unavailable("未识别到可执行的页面操作。")


async def resolve(page, action, name, state=None):
    if action in {"expect_reply", "expect_download"}:
        return None
    if state and state.immediate_topic and action in _AT_REPLY:
        # Never wait for a late title or sample a replacement as proof.
        return None
    adaptive = action in {"agent_choice", "agent_trigger", "send", "submit"} or action in _TITLES
    limit = targets.RESOLVE_SECONDS * (2 if adaptive else 1)
    end = monotonic() + min(limit, runner.ACTION_SECONDS * .85)
    while True:
        locator = await _candidate(page, action, name, state)
        if await targets._count(locator):
            if action not in {"agent_choice", "agent_trigger", "send", "submit"} or await locator.is_enabled():
                return locator
        if state:
            state.status = "正在重新识别当前页面的控件和可见标签，尚未执行操作。"
        if monotonic() >= end:
            detail = {"upload": "未找到可见文件控件或与标签关联的文件控件。",
                      "agent_trigger": "未找到可操作的 Agent 选择入口，未发送消息。",
                      "agent_choice": "未找到唯一可见的 Agent 选项，未发送消息。",
                      "download": "未识别到指定的导出按钮或链接。",
                      "send": "未识别到可用的消息输入框。",
                      "submit": "未识别到发送按钮，未尝试其他提交方式。",
                      "drag": "未识别到待拖动的元素。", "drop": "未识别到拖动终点。",
                      "press": "未识别到按键目标。"}
            raise runner._Unavailable(detail.get(action, "未识别到唯一可见的标题或状态，无法建立对照。"))
        await asyncio.sleep(0.1)


async def _value(locator):
    control = await targets._control(locator)
    text = await control.evaluate("""el => {
        if (el.closest('[data-nasus-mask]') || el.matches('input[type=hidden]')) return null;
        return (el.matches('input,textarea') ? el.value : el.innerText) ?? null;
    }""")
    if text is None or len(text) > 8192:
        raise runner._Unavailable("目标无法安全读取，未进行动态比较。")
    return text


async def _same_document(state):
    if not state.document or not await state.document.evaluate("doc => doc === document"):
        raise runner._Unavailable("无法核对首问前后的同一页面，未刷新或重开会话。")


async def _compare_snapshot(page, state, step):
    from . import cycle_environment

    await _same_document(state)
    title = state.title_at_reply
    if (title is None or step.selector not in {"会话标题", "对话标题"} or state.before.get(step.selector) != ""
            or state.turns != 1 or not state.reply):
        raise runner._Unavailable("缺少首次收到稳定回复时的会话标题证据。")
    if (cycle_environment.placeholder(title) or _PLACEHOLDER.fullmatch(title.strip())
            or _TITLE_LOADING.fullmatch(title.strip())):
        raise runner._AssertionMismatch("首次收到稳定回复时，标题仍为空或占位内容，未立即更新。")
    # Re-reading can invalidate a snapshot, but cannot replace it with a later success.
    if await cycle_environment._title(page) != title:
        raise runner._Unavailable("首次回复后的会话标题已变化或无法核对，不采用后来的标题。")
    if step.action == "expect_changed":
        return "首次收到稳定回复时，空标题已更新。"
    from .dialogue_titles import topic_match
    if not topic_match(state.query, title):
        raise runner._Unavailable("本机无法确认标题与首次提问的主题一致，保留为未验证。")
    return "首次回复时的标题与首次提问主题一致。"


def capture_absence(scope, step):
    env = scope.environment
    return (step.action == "capture" and step.selector in {"会话标题", "对话标题"}
            and env and (getattr(env, "absent_on_entry", False) or env.first_turn and env.first_turn.title_absent)
            and not scope.dynamic.turns
            and not scope.dynamic.immediate_topic and env.initial_title is None)


def dynamic_title(scope, step):
    """Use only a bound first reply with an observed pre-submit baseline."""
    env, state = scope.environment, scope.dynamic
    return bool(scope.navigator and env and env.mode == "fresh" and env.marker and state and state.title_probe
                and state.turns == 1 and state.reply and not state.immediate_topic
                and state.action in {"expect_changed", "expect_title", "title_contains", "expect_length"}
                and _CHAT_TITLE.fullmatch(step.selector))


async def _compare(page, scope, step):
    from . import cycle_environment
    state = scope.dynamic
    name, action = step.selector, state.action
    if state.immediate_topic and action in _AT_REPLY:
        return await _compare_snapshot(page, state, step)
    if capture_absence(scope, step):
        await cycle_environment.verify(page, scope)
        if await cycle_environment._title(page) is not None:
            raise runner._Unavailable("首问前页面已出现标题，未沿用标题缺失的观察。")
        await cycle_ui_titles.baseline(page, scope)
        state.absent_titles.add(name)
        return "已核对新会话首问前未展示标题，收到回复后须实际观察到新标题。"
    before = state.before.get(name)
    appeared = action == "expect_changed" and name in state.absent_titles
    if action in {"expect_changed", "expect_unchanged"} and before is None and not appeared:
        raise runner._Unavailable("缺少本场景操作前的对照值。")
    end = monotonic() + state.wait_seconds()
    previous, since = None, monotonic()
    adaptive = dynamic_title(scope, step)
    while True:
        scope.check()
        if adaptive:
            elapsed = state.title_probe.elapsed
            current = await cycle_ui_titles.read(page, scope, name)
            end += state.title_probe.elapsed - elapsed
            if current is None:
                if monotonic() >= end:
                    raise runner._Unavailable("首问后未识别到与当前会话关联且有变化的标题，未重复发送。")
                await asyncio.sleep(.15)
                continue
        else:
            current = await _value(await resolve(page, action, name, state))
        pending = (state.chat_started and _CHAT_TITLE.fullmatch(name) and action != "capture"
                   and (_PLACEHOLDER.fullmatch(current.strip()) or _TITLE_LOADING.fullmatch(current.strip())))
        if current != previous or scope.pending or pending:
            previous, since = current, monotonic()
        if action != "expect_unchanged" and monotonic() - since < 0.25:
            if monotonic() >= end:
                raise runner._Unavailable("目标内容尚未稳定，无法判定状态。")
            await asyncio.sleep(0.1)
            continue
        if action == "capture":
            if state.immediate_topic:
                if name not in {"会话标题", "对话标题"} or current != "":
                    raise runner._Unavailable("首次提问前未确认会话标题为空，未发送消息。")
                state.document = await page.evaluate_handle("document")
            fresh = (scope.environment and scope.environment.mode == "fresh" and not state.turns
                     and _TITLE_LABEL.fullmatch(name) and cycle_environment.placeholder(current))
            if step.value == "empty":
                if current.strip() and not fresh:
                    raise runner._Unavailable("当前已有标题，不符合无标题的场景前提。")
            elif not current.strip() and not fresh:
                raise runner._Unavailable("未观察到非空的原始标题，无法验证已有会话。")
            if _CHAT_TITLE.fullmatch(name):
                await cycle_ui_titles.baseline(page, scope)
            state.absent_titles.discard(name)
            state.before[name] = current
            return "已核对初始状态，对照值仅用于本场景。"
        if action == "expect_unchanged":
            if current != before:
                raise runner._AssertionMismatch("目标内容已变化，与保持不变的预期不符。")
            if monotonic() >= end:
                return "观察期间目标内容与操作前一致。"
        elif (action == "expect_changed" and current.strip() and current != before
              and not (scope.environment and _TITLE_LABEL.fullmatch(name) and cycle_environment.placeholder(current))):
            return "首问后已出现新的非空会话标题。" if appeared else "目标内容与操作前不同。"
        elif action == "expect_title" and current == step.value:
            return "标题与预期完全一致。"
        elif action == "title_contains" and step.value in current:
            return "当前会话标题包含预期关键词。"
        elif action == "expect_length" and current.strip() and len(current) <= int(step.value):
            return "目标内容非空，字符数未超过上限。"
        if monotonic() >= end:
            reason = {"expect_changed": "未观察到新的非空内容。",
                      "expect_title": "标题与预期不一致。",
                      "title_contains": "当前会话标题未包含预期关键词。",
                      "expect_length": "目标内容为空或字符数超过上限。"}
            raise runner._AssertionMismatch(reason[action])
        await asyncio.sleep(0.12)


_NO_REPLY = re.compile(
    r"^(?:(?:(?:AI\s*)?助手|模型|assistant|ai)\s*(?:说|答|回答|回复|said)?\s*[:：]?|"
    r"(?:消息)?(?:已发送|发送中|等待回复|已送达)|(?:message )?(?:sent|sending|delivered)|"
    r"(?:抱歉[，, ]*|sorry[, ]*)?(?:出错了|出了点问题|发生错误|网络错误|请求失败|发送失败|生成失败|"
    r"服务不可用|连接失败|请稍后重试|无法生成回复|something went wrong|network error|"
    r"failed to (?:send|generate)|error)(?:$|[\s。.!！:：，,].*))$", re.I | re.S)
_SPEAKER = re.compile(r"^(?:(?:AI\s*)?助手|模型|assistant|用户|你说|you said|you)[ \t]*"
                      r"(?:说|回复|said)?[ \t]*(?:[:：]|\n)\s*", re.I)


async def _latest(page, *, state=None, before=None, message=""):
    # Preferences only classify the winning signal. They cannot select an
    # older answer over the newest or turn a partial stream into a pass.
    first = state.experience.preferred("reply") if state else ""
    count, text, strategy = await cycle_reply_surface.latest(
        page, before=before, message=message, busy=_BUSY, preferred=first)
    answer = _SPEAKER.sub("", re.sub(r"[\u200B-\u200D\uFEFF]", "", text)).strip()
    if (not answer or _NO_REPLY.fullmatch(answer) or _PLACEHOLDER.fullmatch(answer)
            or message and answer.split() == message.split()):
        return count, ""
    if state and strategy:
        state.experience.remember("reply", strategy)
    return count, answer


async def _agent_selected(page, state):
    """Use only visible, explicit selection signals. A click or a matching reply cannot prove the mode."""
    options = await _candidate(page, "agent_choice", state.agent_name)
    markers = page.locator(_CURRENT_AGENT).and_(page.locator(chat._SURFACE))
    if state.agent_trigger:
        markers = markers.or_(await _candidate(page, "agent_trigger", state.agent_trigger))
    signals = await options.or_(markers).filter(visible=True).evaluate_all(r"""(nodes, name) => {
        const result = [];
        for (const el of nodes) {
            if (el.closest('[data-nasus-mask],[aria-hidden=true],[hidden],[inert]')) continue;
            const current = el.dataset.currentAgent || el.dataset.selectedAgent || el.dataset.activeAgent;
            const text = el.innerText.trim();
            if (current) result.push(current === name);
            if (el.dataset.testid === 'current-agent') result.push(text === name);
            if (text !== name && el.getAttribute('aria-label') !== name) continue;
            if (text === name && /^(选择|切换)?\s*(agent|智能体)$/i.test(
                el.getAttribute('aria-label') || el.title || el.dataset.testid || '')) result.push(true);
            for (const key of ['aria-selected', 'aria-pressed', 'aria-checked', 'data-selected']) {
                const value = el.getAttribute(key);
                if (value === 'true' || value === 'false') result.push(value === 'true');
            }
            if (['active','checked','selected','on'].includes(el.dataset.state)) result.push(true);
            if (['inactive','unchecked','unselected','off'].includes(el.dataset.state)) result.push(false);
        }
        return result;
    }""", state.agent_name)
    # A menu may close and replace the trigger's text. Only the exact button
    # already clicked can serve as evidence without a dedicated selection marker.
    if state.agent_button and await state.agent_button.evaluate("""(el, name) =>
        el.isConnected && !el.closest('[data-nasus-mask],[aria-hidden=true],[hidden],[inert]') &&
        el.checkVisibility({opacityProperty:true,visibilityProperty:true}) && el.innerText.trim() === name
        """, state.agent_name):
        signals.append(True)
    return all(signals) if signals else None


async def _verify_agent(page, scope):
    state = scope.dynamic
    if not state.agent_name:
        return
    state.status = "正在核对当前 Agent 的选中状态。"
    end = monotonic() + targets.RESOLVE_SECONDS
    while True:
        scope.check()
        selected = await _agent_selected(page, state)
        if selected and not scope.pending:
            return
        if monotonic() >= end:
            if selected is False:
                raise runner._Unavailable("页面显示目标 Agent 未选中或选中状态冲突，未发送消息。")
            raise runner._Unavailable("无法核对目标 Agent 的选中状态，未发送消息。")
        await asyncio.sleep(0.1)


async def enter_to_send(control):
    return await control.evaluate(r"""el =>
        el.enterKeyHint === 'send' || el.getAttribute('aria-keyshortcuts') === 'Enter' ||
        /(?:enter|回车)\s*(?:键)?\s*(?:发送|提交|to send)/i.test(
          [el.placeholder, el.title, el.getAttribute('aria-description')].join(' '))
    """)


async def _compose(page, control, scope, message, selector):
    from . import cycle_environment
    state = scope.dynamic
    await _verify_agent(page, scope)
    if not await control.evaluate("""(el, multiline) =>
        el.isConnected && !el.closest('[data-nasus-mask],[inert],[aria-hidden=true]') &&
        (!multiline || el.matches('textarea') || el.isContentEditable)
    """, "\n" in message or "\r" in message):
        raise runner._Unavailable("消息控件受保护或不支持多行输入，未发送。")
    if scope.environment:
        await cycle_environment.verify_before_send(page, scope)
        if not state.turns and await control.evaluate("""el =>
            !!(el.matches('input,textarea') ? el.value : el.innerText.trim())"""):
            raise runner._Unavailable("会话输入框中仍有草稿，未覆盖输入或发送消息。")
    if scope.navigator:
        await scope.navigator.validate_composer(page, scope, control)
    await targets.check_origin(control, scope.url)
    await control.fill(message)
    await _verify_agent(page, scope)
    # The application may replace a controlled editor during input. Read
    # back the exact message in its replacement without replaying fill.
    if not await control.evaluate("el => el.isConnected"):
        state.recover("输入框已重绘，正在核对新控件中的原始问题，未重复填写。")
        control = await targets._control(await resolve(page, "send", selector, state))
        await targets.check_origin(control, scope.url)
    # Use only an explicit send button or a field advertising Enter-to-send.
    # Never try both routes when no reply appears.
    send_by_key = await enter_to_send(control)
    if scope.navigator:
        button = await scope.navigator.pick(page, scope, "submit", editor=control, enter=send_by_key)
    elif send_by_key and not await targets._count(await _candidate(page, "submit", "", state)):
        button = None
    else:
        button = await targets._control(await resolve(page, "submit", "", state))
    await _verify_agent(page, scope)
    current = await control.evaluate("""el =>
        el.isConnected && !el.closest('[data-nasus-mask]') &&
        (el.matches('input,textarea') ? el.value : el.innerText)""")
    if not isinstance(current, str) or current.replace("\r\n", "\n") != message.replace("\r\n", "\n"):
        raise runner._Unavailable("输入框中的换行、空格或消息内容与用例不一致，未发送。")
    prior = await _latest(page)
    await scope.check_page(page)
    scope.check()
    if scope.environment:
        await cycle_environment.verify_before_send(page, scope)
    if button:
        if not await button.evaluate("el => el.isConnected"):
            state.recover("发送按钮已重绘，正在复核当前唯一入口，未重复填写。")
            button = (await scope.navigator.pick(page, scope, "submit", editor=control) if scope.navigator else
                      await targets._control(await resolve(page, "submit", "", state)))
            await _verify_agent(page, scope)
            if scope.environment:
                await cycle_environment.verify_before_send(page, scope)
            if not await control.evaluate("""(el, value) => el.isConnected &&
                    (el.matches('input,textarea') ? el.value : el.innerText) === value""", current):
                raise runner._Unavailable("发送入口重绘后输入内容已变化，未重复填写或发送。")
        if scope.navigator:
            await scope.navigator.validate_submit(page, scope, button, control)
        else:
            await chat.verify_click(button, "submit", "")
    if state.immediate_topic:
        await _same_document(state)
        state.query = message
    elif not state.turns and (state.title_probe or state.observe_title):
        await cycle_ui_titles.baseline(page, scope)
        if state.title_probe:
            state.query = message
    await targets.check_origin(button or control, scope.url)
    await targets.activation(button or control, writes=True, action="click" if button else "enter")
    return button, prior, control


async def _send(page, control, scope, message, selector=""):
    if not scope.allow_writes:
        raise runner._Unavailable("发送消息需要写入授权，未操作页面。")
    state = scope.dynamic
    if state.immediate_topic:
        env = scope.environment
        if (not env or env.mode != "fresh" or env.initial_title != "" or state.turns
                or state.before.get("会话标题", state.before.get("对话标题")) != ""):
            raise runner._Unavailable("未确认独立新会话、空标题基准及写入授权，未发送消息。")
        await _same_document(state)
    state.reply = ""
    state.status = f"正在准备第 {state.turns + 1} 轮消息。"
    scope.composing = message
    before = scope.write_count
    try:
        button, prior, control = await _compose(page, control, scope, message, selector)
    finally:
        scope.composing = ""
    scope.check()
    if before != scope.write_count:
        raise runner._Unavailable("填写期间已出现包含本轮问题的写入请求，无法确认是否已提交，未重复发送。")
    state.chat_started = True
    scope.sending = message
    before_send = None
    try:
        before_send = await cycle_reply_surface.before_send(page)
        return await _await_reply(page, scope, state, button, control, prior, message, before_send)
    finally:
        scope.sending = ""
        scope.reply_requests.clear()
        if before_send:
            from playwright.async_api import Error
            with suppress(Error):
                await before_send.dispose()


async def _await_reply(page, scope, state, button, control, prior, message, before_send):
    from . import cycle_environment
    if button:
        await button.click()
    else:
        if not await enter_to_send(control):
            raise runner._Unavailable("输入框的回车发送提示已变化，未尝试其他提交方式。")
        await control.press("Enter")
    state.turns += 1
    state.status = f"第 {state.turns} 轮已发送，等待新的独立回复。"
    pending = scope.environment.first_turn if scope.environment else None
    end = monotonic() + runner.REPLY_SECONDS
    seen, since = None, monotonic()
    evidence = dict(state=state, before=before_send, message=message)
    extended = False
    while True:
        scope.check()
        if pending:
            await pending.observe(page, scope)
        # A streaming response can pause between tokens even when the
        # application exposes no busy indicator. Only a request carrying
        # this question should delay a stable reply, never a background poll.
        latest = await _latest(page, **evidence)
        busy = (scope.reply_requests or (not state.immediate_topic and
                await page.locator(_BUSY).filter(visible=True).count())
                or await page.get_by_role("button", name=_STOP).count())
        if monotonic() >= end:
            if extended or not (busy or latest != prior and latest[1] and latest[1] != message.strip()
                                and monotonic() - since < .7):
                break
            extended = True
            end += _STREAM_GRACE_SECONDS
            state.recover("回复仍在生成或尚未稳定，延长一次观察时间，不重复发送。")
        if latest != seen or busy:
            seen, since = latest, monotonic()
        elif (latest[0] >= prior[0] and latest != prior and latest[1] and latest[1] != message.strip()
              and monotonic() - since >= 0.7):
            if state.immediate_topic:
                state.title_at_reply = await cycle_environment._title(page)
                await _same_document(state)
            if pending:
                await pending.confirm(page, scope, new_reply=True)
            if state.immediate_topic or pending:
                await cycle_environment.verify(page, scope)
                if await _latest(page, **evidence) != latest:
                    raise runner._Unavailable("核对会话时首轮回复已变化，无法确认本次回复。")
            state.reply = latest[1]
            return ("已核对 Agent 选中状态。" if state.agent_name else "") + f"第 {state.turns} 轮已收到新的稳定回复。"
        await asyncio.sleep(0.1)
    raise runner._Unavailable(f"第 {state.turns} 轮未观察到独立且稳定的新回复，未重复发送。")


async def _upload(page, scope, target, name):
    from playwright.async_api import TimeoutError as BrowserTimeout
    from . import cycle_environment

    try:
        payload = await asyncio.to_thread(cycle_files.generate, name)
    except ValueError as error:
        raise runner._Unavailable(str(error)) from None
    state = scope.dynamic
    if state.success_messages:
        # A banner left by a prior upload cannot prove a new submission.
        state.require_receipt = False
        for message in state.success_messages:
            if await page.locator("body").evaluate(targets._RENDERED_TEXT, message):
                state.require_receipt = True
                break
    control = await target.element_handle(timeout=800)
    await targets.check_origin(control, scope.url)
    if not await control.evaluate("el => el.matches('input[type=file]')"):
        if await control.evaluate(runner._SENSITIVE):
            raise runner._Unavailable("文件入口关联敏感字段，未点击。")
        scope.dynamic.status = "正在等待指定上传按钮打开文件选择器。"
        try:
            async with page.expect_file_chooser(timeout=2500) as event:
                await targets.click(control, writes=scope.allow_writes)
            control = (await event.value).element
            await targets.check_origin(control, scope.url)
        except BrowserTimeout:
            raise runner._Unavailable("上传入口未打开文件选择器，未重复点击。") from None
    await scope.check_page(page)
    scope.check()
    allowed = await control.evaluate("""(el, file) => {
        if (!el.matches('input[type=file]:enabled:not([webkitdirectory])') ||
            el.closest('[data-nasus-mask]') || el.files.length ||
            /password|credential|secret|token|密码|验证码/i.test([el.id, el.name, el.autocomplete].join(' ')))
            return false;
        const types = el.accept.toLowerCase().split(',').map(s => s.trim()).filter(Boolean);
        return !types.length || types.some(t => t === '*/*' || t === file.type ||
            (t.startsWith('.') && file.name.toLowerCase().endsWith(t)) ||
            (t.endsWith('/*') && file.type.startsWith(t.slice(0,-1))));
    }""", {"name": name, "type": payload["mimeType"]})
    if not allowed:
        raise runner._Unavailable("文件控件不可用、已有文件或不接受此格式，未提交文件。")
    if state.require_receipt or state.success_messages:
        state.pending_files.append(payload["buffer"])
    if scope.environment:
        await cycle_environment.verify(page, scope)
    await control.set_input_files(payload)
    return "已向文件控件提供内存生成的测试文件，业务结果以页面断言为准。"


async def perform(page, scope, step, *, selected=None):
    state, action = scope.dynamic, scope.dynamic.action
    if action in _TITLES:
        return await _compare(page, scope, step)
    if action == "expect_reply":
        if not state.reply.strip():
            raise runner._Unavailable("尚未获得本轮独立回复。")
        if not step.value:
            return f"第 {state.turns} 轮已核对本次提问的助手回复非空。"
        if step.value not in state.reply:
            raise runner._AssertionMismatch("本轮新回复未包含预期内容。")
        return f"第 {state.turns} 轮回复已通过核对。"
    if action == "expect_download":
        if not state.download:
            raise runner._Unavailable("本场景尚无已验证来源的下载。")
        name, size = state.download
        if not size:
            raise runner._AssertionMismatch("下载文件为空。")
        if step.value and name != step.value:
            raise runner._AssertionMismatch("下载文件名与预期不一致。")
        return "已核对下载文件非空及预期文件名。" if step.value else "已核对下载文件非空。"

    # Re-resolve after the preview. Retrying discovery is harmless, repeating
    # an uncertain mutation is not. Use one pinned element for each operation.
    target = None if selected else await resolve(page, action, step.selector, state)
    await scope.check_page(page)
    scope.check()
    if action == "upload":
        return await _upload(page, scope, target, step.value)
    control = selected or await targets._control(target)
    await targets.check_origin(control, scope.url)
    if action == "send":
        return await _send(page, control, scope, step.value, step.selector)
    if action == "download":
        state.download = None
        await targets.activation(control, writes=scope.allow_writes, action="download")
        name, size = await cycle_files.download(page, control, scope)
        try:
            cycle_files.validate_name(name, download=True)
        except ValueError:
            raise runner._Unavailable("下载名称或文件格式不受支持。") from None
        if size > _MAX_DOWNLOAD_BYTES:
            raise runner._Unavailable("下载文件超过 8 MiB，未验证。")
        state.download = (name, size)
        return "已观察到同源下载，未保留下载文件。"
    if action == "press":
        if step.value not in {"Enter", "Tab", "Escape", "ArrowDown", "ArrowUp"}:
            raise runner._Unavailable("按键不在允许范围内。")
        if step.value == "Enter":
            await targets.activation(control, writes=scope.allow_writes, action="enter")
        await control.press(step.value)
        return "已在目标控件执行指定按键。"
    if action == "drag":
        destination = await resolve(page, "drop", step.value)
        await targets.check_origin(await targets._control(destination), scope.url)
        await target.drag_to(destination)
        return "已将目标拖至指定位置。"
    raise runner._Unavailable("未识别到可执行的页面操作。")
