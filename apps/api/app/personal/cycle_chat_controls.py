"""Read-only discovery of chat controls. Preferences never resolve an ambiguous match."""
from __future__ import annotations

import re

from . import cycle_targets as targets, cycle_ui_runner as runner

_SEND = re.compile(r"^(?:发送(?:消息|问题)?|send(?: message)?)(?:\s*[(（](?:回车|enter)[)）])?$", re.I)
AGENT = re.compile(r"^(?:选择|切换)?\s*(?:Agent|智能体)$", re.I)
# A direct Q&A mode must be explicitly named in the approved test plan.
# Only a checked selection can establish the mode before a question.
DIRECT_MODE = re.compile(r"^(?!.*(?:删除|重置|关闭|退出|清理|授权|支付|移除|导出|delete|clear|reset|remove|pay|quit))"
                         r"[\w-]{1,20}问答$", re.I)
_COMPOSER = re.compile(r"^(?:(?:请)?输入(?:你[的]?|您[的]?)?)?(?:问题|消息|提问|对话内容|聊天内容|"
                       r"(?:chat |type (?:a )?)?message|prompt|ask (?:me )?anything|"
                       r"输入提示(?:词)?|Enter a prompt)[…。.\s]*$", re.I)
_EDITS = ('textarea,input:not([type]),input[type=text],[contenteditable=true],'
          '[contenteditable=""],[contenteditable=plaintext-only]')
_OPTIONS = '[role=option],[role=menuitemradio],[role=radio],[role=menuitemcheckbox]'
# A label nested in an actionable element belongs to that element. Never
# treat its inline descendants as competing click targets.
_ACTION = 'button,input[type=submit],input[type=button],[role=button],a[href],[role=menuitem],[role=tab]'
_CUSTOM = f':is(div,li,span,i):not(:is({_ACTION},{_OPTIONS}) *)'
_BUTTON = f':is({_ACTION},{_CUSTOM})'
_SEND_MARK = ('[data-testid=send],[data-testid=send-button],[data-testid=send-message],'
              '[data-testid=send-message-button],[data-action=send],[data-action=send-message],'
              'button:has([data-icon=send]),button:has(svg[aria-label="发送"])')
_AGENT_MARK = ('[data-testid=agent-trigger],[data-testid=agent-select],[data-testid=agent-picker],'
               '[data-action=select-agent],[data-action=switch-agent]')
REPLY_ROLES = ('[data-message-author-role=assistant],[data-role=assistant],[data-author=assistant],'
               '[data-message-role=assistant],[data-message-author-role=ai],[data-role=ai],[data-author=ai],'
               '[data-message-role=ai],[aria-label=assistant i],[aria-label="回复"],[aria-label="助手回复"]')
REPLY_ELEMENTS = ('[data-nasus-reply],.message.assistant,[data-testid=assistant-message],[data-testid=reply],'
                  '.assistant-message,.reply,[data-testid=assistant-reply],[data-testid=ai-message],'
                  '.assistant-reply,.ai-message,#reply,#response')
REPLIES = REPLY_ROLES + "," + REPLY_ELEMENTS
USERS = ('[data-message-author-role=user],[data-message-role=user],[data-role=user],'
         '[data-author=user],.user-message,[data-testid=user-message]')
# A live region may advertise a stream. Its contents alone do not establish
# the speaker or prove a reply. Use this broad set for exclusion and masking.
STREAMS = ('[aria-live][aria-busy]:not([role=status],[role=alert],[role=log],[role=feed],'
           '[role=progressbar],[role=textbox],[contenteditable],:empty)')
MESSAGES = ','.join((REPLIES, USERS, STREAMS, '[data-message-role],[data-message-author-role]'))
_EXCLUDE = (MESSAGES + ',[inert],[aria-hidden=true],[hidden],aside [data-chat-id],aside [data-conversation-id],'
            '[data-testid=conversation-list],[data-testid=conversation-item],[data-testid=chat-item]')
_SURFACE = f':not(:is({_EXCLUDE}),:is({_EXCLUDE}) *)'
_FIELD = (f':is({_EDITS}){_SURFACE}:not([role=searchbox],[role=search] *,[name=search i],[id*=search i],'
          '[aria-label*="搜索"],[aria-label*="search" i],[placeholder*="搜索"],[placeholder*="search" i],'
          '[data-nasus-mask],[data-nasus-mask] *,[autocomplete=username],[autocomplete=one-time-code])')
EDITORS = _FIELD + ':is(textarea,[contenteditable])'


async def choose(state, kind, semantic, attribute):
    """Try the project's last successful strategy first. Require a unique match across both."""
    memory = state.experience if state else None
    first = memory.preferred(kind) if memory else ""
    choices = {"semantic": semantic.filter(visible=True), "attribute": attribute.filter(visible=True)}
    strategy = first if first in choices else "semantic"
    if not await choices[strategy].count():
        strategy = "attribute" if strategy == "semantic" else "semantic"
    candidates = choices["semantic"].or_(choices["attribute"])
    if await candidates.count() != 1:
        return candidates
    if memory:
        if first and first != strategy:
            state.recover("原定位方式失效，已重新核对控件，仅调整当前步骤。")
        memory.remember(kind, strategy)
    return choices[strategy]


async def composer(page, state, name):
    if name:
        # A named input is an explicit part of the plan. Preserve that constraint.
        return targets._controls(page, "fill", name).and_(page.locator(_SURFACE))
    fields = page.locator(_FIELD)
    labelled = page.get_by_label(_COMPOSER).or_(page.get_by_placeholder(_COMPOSER))
    marked = page.locator('[data-testid=chat-input],[data-testid=message-input],[data-testid=prompt-textarea],'
                          '[data-testid=chat-composer],[data-role=chat-input],[enterkeyhint=send]')
    chat = await choose(state, "composer", fields.and_(labelled), fields.and_(marked))
    if await chat.count():
        return chat
    # Only a visible textarea or rich editor can be used without a positive
    # chat hint. A lone plain input could be for search or authentication.
    return page.locator(EDITORS).filter(visible=True)


async def clickable(page, state, action, name):
    kind = {"agent_choice": "option", "agent_trigger": "agent", "submit": "submit"}[action]
    label = targets._name(name) if kind == "option" else AGENT if kind == "agent" else _SEND
    kinds = f'{_BUTTON},{_OPTIONS}' if kind == "option" else _BUTTON
    controls = page.locator(f':is({kinds}){_SURFACE}:not([contenteditable],[contenteditable] *)')
    named = page.get_by_role("button", name=label).or_(page.get_by_label(label))
    if kind == "option":
        named = named.or_(page.locator(_OPTIONS).filter(has_text=label))
    text = page.get_by_text(label)
    marked = page.get_by_title(label)
    if kind == "option":
        marked = marked.or_(page.get_by_test_id(name))
    else:
        marked = marked.or_(page.locator(_AGENT_MARK if kind == "agent" else _SEND_MARK))
        if kind == "agent":
            marked = marked.or_(page.get_by_test_id(AGENT))
    # A plain div may be a delegated menu item. Require a click affordance
    # on the resolved handle again before the single authorized action.
    labelled = controls.and_(named.or_(text).or_(page.locator(_ACTION).filter(has_text=label)))
    return await choose(state, kind, labelled, controls.and_(marked))


async def verify_click(control, action, name):
    """Only fixed checks run in the page. Never return or store its text or handlers."""
    safe = await control.evaluate(r"""(el, [action, name, excluded, standard]) => {
        if (!el.isConnected || el.closest(excluded) || el.closest('[aria-disabled=true],:disabled,[download]'))
            return false;
        if (action === 'submit' && el.closest('a[href],label,[role=tab]')) return false;
        if (!el.matches(standard) && !el.onclick && el.tabIndex < 0 && getComputedStyle(el).cursor !== 'pointer')
            return false;
        const normalize = text => (text || '').trim().replace(/\s+/g, ' ').toLowerCase();
        const labelled = (el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => document.getElementById(id)?.textContent || '').join(' ');
        const texts = [el.innerText, el.getAttribute('aria-label'), el.title, labelled].map(normalize);
        if (el.matches('input')) texts.push(normalize(el.value));
        const matches = text => action === 'submit'
            ? /^(?:发送(?:消息|问题)?|send(?: message)?)(?:\s*[(（](?:回车|enter)[)）])?$/.test(text)
            : action === 'agent_trigger' ? /^(选择|切换)?\s*(agent|智能体)$/.test(text)
            : text === normalize(name);
        // An icon may have no words. A contradictory label must never be
        // overridden by an old test id or a remembered strategy.
        return texts.every(text => !/[\p{L}\p{N}]/u.test(text) || matches(text));
    }""", [action, name, _EXCLUDE, f"{_ACTION},{_OPTIONS}"])
    if not safe:
        raise runner._Unavailable("对话控件不可操作或标记与用途冲突，未点击。")
