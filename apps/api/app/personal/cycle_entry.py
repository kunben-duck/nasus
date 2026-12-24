"""Find one safe new-conversation control without trusting arbitrary page instructions."""
from __future__ import annotations

import asyncio
import re
from time import monotonic

from . import cycle_environment, cycle_ui_runner as runner

_NEW = re.compile(
    r"^(?:[+＋]\s*)?(?:(?:新建|开启|创建|发起|开始|新开)(?:一个)?新?(?:会话|对话|聊天)|"
    r"新(?:会话|对话|聊天)|(?:new|(?:create|start)(?: a new)?) (?:conversation|chat))"
    r"(?:\s*[(（\[]?(?:(?:ctrl|cmd|command|alt|shift)\s*\+\s*|[⌘⇧]){1,3}[a-z0-9][)）\]]?)?$", re.I)
_ID = re.compile(r"^(?:(?:btn|button)[-_]?)?(?:new|create|start)[-_]?(?:chat|conversation)"
                 r"(?:[-_]?(?:btn|button))?$", re.I)
_EXPAND = re.compile(r"^(?:(?:展开|打开|显示)(?:侧边栏|侧栏|会话列表|对话列表|导航栏|侧边菜单)|"
                     r"(?:show|open|expand) (?:sidebar|side bar|conversation list|chat history))$", re.I)
_LOGIN = 'input[type=password],input[autocomplete=current-password],input[autocomplete=one-time-code]'
_LOGIN_HEADING = re.compile(r"^(?:(?:请先|账号|帐号|用户|统一认证|扫码)?登录|sign in|log in)$", re.I)
_BUSY = 'body[aria-busy=true],main[aria-busy=true],[role=main][aria-busy=true],[data-testid=app-loading]'


def _sources(page, *, sidebar=False):
    name = _EXPAND if sidebar else _NEW
    roles = page.get_by_role("button", name=name).or_(page.get_by_role("menuitem", name=name))
    sources = {"role": roles if sidebar else roles.or_(page.get_by_role("link", name=name)),
               "label": page.get_by_label(name).or_(page.get_by_title(name))}
    if not sidebar:
        sources["testid"] = page.get_by_test_id(_ID)
    sources["custom"] = page.locator("div,span,li").filter(has_text=name)
    return {key: locator.filter(visible=True) for key, locator in sources.items()}


# A title on an icon and the enclosing button can name the same action. Match
# the actual control, discard conflicting labels and never return page text.
_MATCH = r"""({groups, pattern, sidebar, messages}) => {
    const name = new RegExp(pattern, 'i');
    const native = 'button,a[href],input[type=button],[role=button],[role=menuitem],[role=link]';
    const candidates = new Map();
    for (const [strategy, nodes] of Object.entries(groups)) for (const node of nodes) {
        const el = node.closest(native) || node;
        if (!el.isConnected || !el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
            el.closest(messages) || el.closest('[data-nasus-mask],[hidden],[inert],[aria-hidden=true],label,' +
            '[contenteditable],[role=log],[aria-current=true],[aria-current=page],.conversation-item,.chat-history-item,' +
            '[data-testid=conversation-item],[data-testid=chat-item],' +
            ':is([data-chat-id],[data-conversation-id]):not(main,body,[role=main])') ||
            el.querySelector('button,a[href],input,textarea,select,[contenteditable],[role=button]')) continue;
        if (!el.matches(native)) {
            if (!el.matches('div,span,li,i') || !(el.onclick || el.tabIndex >= 0 ||
                (el.parentElement && getComputedStyle(el).cursor === 'pointer' &&
                 getComputedStyle(el.parentElement).cursor !== 'pointer'))) continue;
        }
        if (sidebar && (el.closest('a[href]') || el.getAttribute('aria-expanded') === 'true')) continue;
        const link = el.closest('a[href]');
        if (link && /\/(?:chats?|conversations?|c)\/(?!new\/?(?:[?#]|$))[^/?#]+/i.test(link.href)) continue;
        const labelled = (el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => document.getElementById(id)?.textContent || '').join(' ');
        const hints = [el.innerText, el.getAttribute('aria-label'), el.getAttribute('title'), labelled,
                       el.matches('input[type=button]') ? el.value : ''];
        if (hints.some(s => s && !name.test(s.trim().replace(/\s+/g, ' ')) &&
                       !/^[\s+＋✚➕☰\uE000-\uF8FF]*$/.test(s))) continue;
        if (!candidates.has(el)) candidates.set(el, strategy);
    }
    const [control, strategy] = candidates.entries().next().value || [];
    return {control, strategy, count: candidates.size};
}"""


async def _one(page, sources, *, sidebar=False):
    groups = {}
    for strategy, locator in sources.items():
        hits = await locator.element_handles()
        if hits:
            groups[strategy] = hits
    if not groups:
        return None, ""
    result = await page.evaluate_handle(_MATCH, dict(groups=groups, sidebar=sidebar,
                                                     pattern=(_EXPAND if sidebar else _NEW).pattern,
                                                     messages=cycle_environment._MESSAGES))
    try:
        count, strategy = await result.evaluate("r => [r.count, r.strategy]")
        if count > 1:
            kind = "侧栏展开" if sidebar else "新建会话"
            raise runner._Unavailable(f"页面存在多个{kind}入口，未选择其中任意一项。")
        if not count:
            return None, ""
        handle = (await result.get_property("control")).as_element()
        if await handle.evaluate(runner._SENSITIVE):
            raise runner._Unavailable("会话入口关联敏感字段，未点击。")
        return handle, strategy
    finally:
        await result.dispose()
        for hits in groups.values():
            for hit in hits:
                await hit.dispose()


async def activate(page, scope, handle, *, sidebar=False):
    """Recover a replaced node in the same document before the only click."""
    await cycle_environment._check_page(page, scope)
    if not scope.allow_writes:
        raise runner._Unavailable("未确认写入授权，未准备会话。")
    if not await cycle_environment._active(page) and await page.locator(
            'textarea,input[type=text],input:not([type]),[contenteditable]').filter(visible=True).evaluate_all(
                "nodes => nodes.some(el => (el.value ?? el.innerText).length)"):
        raise runner._Unavailable("当前页面存在未发送的草稿，未展开侧栏或切换会话。")
    current, _ = await _one(page, _sources(page, sidebar=sidebar), sidebar=sidebar)
    if current is None or not await current.evaluate("""(el, pinned) =>
            pinned.ownerDocument === document && (el === pinned || !pinned.isConnected)""", handle):
        raise runner._Unavailable("会话入口在操作前已经改变，未点击新的目标。")
    await cycle_environment._click(page, scope, current)


async def discover(page, scope, emit, experience, *, blank=None):
    """Observe until ready. Only an explicitly named sidebar may be expanded once."""
    sources = _sources(page)
    preferred = experience.preferred("new") if experience else ""
    if preferred in sources:
        # A hint only orders discovery. All other strategies still veto ambiguity.
        sources = {preferred: sources[preferred], **sources}
    sidebar = _sources(page, sidebar=True)
    login = page.locator(_LOGIN).or_(page.get_by_role("heading", name=_LOGIN_HEADING)).filter(visible=True)
    expanded = loading = disabled = waiting = False
    start = monotonic()
    while monotonic() - start < runner.ACTION_SECONDS:
        await cycle_environment._check_page(page, scope)
        if await login.count():
            raise runner._Unavailable("页面正在等待登录或验证，请在统一认证中确认登录后继续。")
        loading = bool(await page.locator(_BUSY).filter(visible=True).count())
        if not loading:
            if blank and await blank():
                if preferred == "blank":
                    emit("已按项目经验重新核对独立空白会话。")
                return None, "blank"
            control, strategy = await _one(page, sources)
            disabled = control is not None
            if control and await control.is_enabled():
                if strategy == preferred:
                    emit("已按项目经验重新核对唯一的新建会话入口。")
                elif preferred:
                    emit("先前的项目定位方式已变化，已重新识别唯一的新建会话入口。")
                elif strategy != "role":
                    emit("已通过控件标签或页面结构定位唯一的新建会话入口。")
                return control, strategy
            if not control and not expanded and monotonic() - start >= .35:
                toggle, _ = await _one(page, sidebar, sidebar=True)
                if toggle and await toggle.is_enabled():
                    emit("当前未显示新建入口，展开侧栏后重新识别。")
                    await activate(page, scope, toggle, sidebar=True)
                    expanded = True
        if not waiting and monotonic() - start >= 1:
            emit("正在等待会话界面就绪，仅重新观察页面，不刷新或重建会话。")
            waiting = True
        await asyncio.sleep(.15)
    if loading:
        raise runner._Unavailable("会话页面仍在加载，未新建会话或发送消息。")
    if disabled:
        raise runner._Unavailable("新建会话入口尚未启用，未点击或发送消息。")
    prefix = "已展开侧栏，" if expanded else ""
    raise runner._Unavailable(prefix + "未识别到新建会话入口，也无法确认独立空白会话，未发送消息。")
