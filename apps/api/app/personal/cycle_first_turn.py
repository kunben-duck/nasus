"""Positive evidence for a new chat whose business ID is assigned on first send.

A provisional page cannot satisfy a dependency or authorize another operation.
Keep its document and pre-existing IDs only for this browser invocation.
"""
from __future__ import annotations

import asyncio
from time import monotonic

from . import cycle_dynamic, cycle_environment as sessions, cycle_ui_runner as runner


# A generic home URL, a blank text area or a placeholder alone proves nothing.
# Read application vocabulary only from the chat surface, never history rows.
_STATE = r"""(includeActive) => {
    const visible = el => !el.closest('""" + sessions._SURFACE_EXCLUDE + r"""')
        && el.checkVisibility({opacityProperty:true,visibilityProperty:true}) && el.getClientRects().length;
    const any = css => Array.from(document.querySelectorAll(css)).some(visible);
    if (document.readyState === 'loading' ||
        any('input[type=password],input[autocomplete=one-time-code],[aria-busy=true],[data-streaming=true],'+
            '[data-generating=true],[data-status=streaming],[role=progressbar]')) return '';
    const states = Array.from(document.querySelectorAll('[data-chat-state],[data-conversation-state]'))
        .filter(visible).flatMap(el => [el.dataset.chatState,el.dataset.conversationState].filter(Boolean));
    if (states.some(value => !/^(new|empty|fresh)$/i.test(value)))
        return includeActive && states.every(value => /^active$/i.test(value)) ? 'active' : '';
    if (states.length || any('[data-testid="new-chat-page"],[data-testid="new-conversation-page"],'+
        '[data-testid="empty-chat"],[data-testid="empty-conversation"],[data-new-conversation=true]')) return 'explicit';
    const path = /^#!?\//.test(location.hash) ? location.hash.split('?')[0] : location.pathname;
    if (/\/(?:chats?\/new|conversations?\/new|new-chat|new-conversation)\/?$/i.test(path)) return 'route';
    if (any('.chat-welcome,.conversation-welcome,[data-testid=chat-welcome],[data-testid=conversation-welcome],'+
            '.chat-empty,.conversation-empty,[data-testid=chat-empty-state]')) return 'welcome';
    if (any('chat-window modular-zero-state') &&
        any('chat-window rich-textarea [role=textbox][contenteditable=true]')) return 'welcome';
    return 'unknown';
}"""
_LOST = "首问前空白会话已变化，未继续填写或发送消息。"
_UNBOUND = "首问已发送，未确认对应的新会话标识，未重复发送。"


async def history(page):
    # Observe even non-clickable rows. The stricter resume selector stays unchanged.
    areas = f":is({sessions._HISTORY_AREAS})"
    items = page.locator(f":is({areas},{areas} *):is([data-chat-id],[data-conversation-id],a[href])")
    keys = await items.evaluate_all(r"""nodes => nodes.flatMap(el => {
        const ids = [el.dataset.chatId, el.dataset.conversationId];
        if (el.matches('a[href]') && el.origin === location.origin) {
            ids.push((""" + sessions._ROUTE_ID + """)(el));
        }
        return ids.filter(Boolean);
    })""")
    return set(keys)


async def _editor(page, composing):
    target = await cycle_dynamic._candidate(page, "send", "")
    if await target.count() != 1:
        return False
    return await target.evaluate("""(el, message) => {
        const sensitive = """ + runner._SENSITIVE + """;
        if (sensitive(el) || el.closest('""" + sessions._SURFACE_EXCLUDE + """') || el.matches(':disabled,[readonly]') ||
            el.closest('[inert],[aria-disabled=true],[aria-hidden=true],[aria-readonly=true]')) return false;
        const value = el.matches('input,textarea') ? el.value : el.innerText;
        // Rich text editors render an empty paragraph with a sentinel
        // line break. A whitespace draft or embedded attachment is not blank.
        const empty = el.isContentEditable && !el.textContent &&
            !el.querySelector(':not(p,br)') && el.querySelectorAll('br').length === 1;
        return value === '' || empty || (!!message && value === message);
    }""", composing)


async def editor_handle(page):
    target = await cycle_dynamic._candidate(page, "send", "")
    if await target.count() == 1:
        return await target.element_handle(timeout=500)
    return None


async def same_editor(page, editor):
    if not editor:
        return False
    target = await cycle_dynamic._candidate(page, "send", "")
    return await target.count() == 1 and await target.evaluate(
        "(el, saved) => el === saved && el.isConnected", editor, timeout=500)


class FirstTurn:
    """Observe, pin the fresh document, then require a unique server-side identity."""

    def __init__(self, env):
        self.env = env
        self.prior = set()
        self.document = None
        self.before = None
        self.observed = ""
        self.transition = False
        self.decision = None
        self.route = self.editor = None
        self.stale = ""
        self.allow_missing = False
        self.flexible = False
        self.title_absent = False

    async def _blank(self, page, scope):
        signal = await page.evaluate(_STATE)
        if not signal or scope.pending or await page.locator(sessions._SURFACE_MESSAGES).filter(visible=True).count():
            return None
        marker = await sessions._active(page, strict=True)
        scene = None
        if getattr(scope, "navigator", None):
            from . import cycle_ui_scene
            scene = await cycle_ui_scene.read(page)
            if scene.prior_content:
                return None
        if signal == "unknown" and not self.transition:
            # A bare page or prompt text alone cannot establish a fresh chat.
            # A panel explicitly linked to the empty editor and containing a
            # group of starter questions can identify a dedicated start page.
            if marker or not scene or scene.intro != "linked_starters":
                return None
            signal = "starters"
        if marker and marker != self.stale and (self.flexible or marker in self.prior or signal != "explicit"):
            return None
        title = await sessions._title(page)
        if title is None:
            if not self.allow_missing or self.env.initial_title is not None:
                return None
        elif not sessions.placeholder(title):
            return None
        if self.env.initial_title is not None and title != self.env.initial_title:
            return None
        if not await _editor(page, scope.composing):
            return None
        # A welcome panel can disappear while choosing an Agent or typing.
        # Only a transition already checked by the controller may use this equivalence.
        if self.flexible and signal in {"unknown", "welcome", "explicit", "route"}:
            signal = "confirmed"
        return (signal, marker, title)

    async def pin(self, page, scope, *, unmarked=False):
        await sessions._check_page(page, scope)
        before = await self._blank(page, scope)
        if before is None or (unmarked and (before[0] != "unknown" or before[1])):
            return False
        self.prior.update(await history(page))
        doc = await page.evaluate_handle("document")
        await asyncio.sleep(.35)
        await sessions._check_page(page, scope)
        if not await doc.evaluate("d => d === document") or before != await self._blank(page, scope):
            await doc.dispose()
            return False
        if before[1] and before[1] != self.stale and before[1] in self.prior:
            await doc.dispose()
            return False
        self.document, self.before = doc, before
        self.title_absent = before[2] is None
        if before[1] and before[1] != self.stale:
            self.env.absent_on_entry = self.title_absent
            self.env.bind(scope, before[1])
        else:
            self.env.first_turn = self
            self.env.emit("已确认独立空白页和唯一空输入框，发送一次首问后核验新会话标识。")
        return True

    async def verify(self, page, scope):
        if not await self.document.evaluate("d => d === document") or scope.dynamic.turns:
            raise runner._Unavailable(_LOST)
        # A mode change can briefly hide the composer or send a native POST.
        # Wait only for the page, never repeat the click, fill or submission.
        end = monotonic() + runner.ASSERT_SECONDS
        waiting = False
        while True:
            await sessions._check_page(page, scope)
            marker = await sessions._active(page, strict=True)
            if (marker and marker != self.stale) or await page.locator(
                    sessions._SURFACE_MESSAGES).filter(visible=True).count():
                raise runner._Unavailable(_LOST)
            if self.route and self.route != page.url:
                raise runner._Unavailable(_LOST)
            blank = await self._blank(page, scope)
            if self.stale and not marker and blank and self.before[2] == blank[2]:
                # A disappearing old badge is progress. It must not return during composition.
                self.stale = ""
                self.before = blank
            if self.before == blank:
                if self.route and not await same_editor(page, self.editor):
                    raise runner._Unavailable(_LOST)
                self.prior.update(await history(page))
                return
            if monotonic() >= end:
                raise runner._Unavailable(_LOST)
            if not waiting:
                self.env.emit("会话页面正在更新，仅重查当前空白页和输入框，不重复操作。")
                waiting = True
            await asyncio.sleep(.12)

    async def observe(self, page, scope):
        await sessions._check_page(page, scope)
        if not await self.document.evaluate("d => d === document"):
            raise runner._Unavailable(_UNBOUND)
        marker = await sessions._active(page, strict=True)
        if self.stale and marker == self.stale and not self.observed:
            # This exact old badge was present before the click and was never
            # accepted as identity. Wait for the new one, never reuse it.
            return ""
        if marker in self.prior or (self.observed and marker != self.observed):
            raise runner._Unavailable("首问已发送，但会话标识属于历史记录或已发生变化，未重复发送。")
        self.observed = marker
        return marker

    async def confirm(self, page, scope):
        end = monotonic() + runner.ASSERT_SECONDS
        extended = False
        while True:
            marker = await self.observe(page, scope)
            if marker:
                await asyncio.sleep(.25)
                if marker == await self.observe(page, scope):
                    self.env.bind(scope, marker)
                    if self.decision is not None:
                        self.decision["evidence"].remove("pending_id")
                        self.decision["evidence"].append("bound_id")
                    self.env.first_turn = None
                    return
            if monotonic() >= end:
                if extended or not getattr(scope, "navigator", None):
                    break
                from .cycle_ui_transition import extend_identity_check
                try:
                    extra = await extend_identity_check(page, scope)
                except runner._Unavailable as exc:
                    raise runner._Unavailable(f"{_UNBOUND}{exc}") from None
                extended = True
                end = monotonic() + extra
                # The ID may have arrived while the model was deciding.
                continue
            await asyncio.sleep(.1)
        raise runner._Unavailable(_UNBOUND)
