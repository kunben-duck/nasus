"""Find an unlabelled first-turn title from changes in an independently verified conversation.

Only structural labels and per-observation candidate IDs reach the UI controller.
Candidate text stays on the page until the local assertion needs a value.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import monotonic

from . import cycle_ui_runner as runner

# Treat chat messages, a welcome card and global application chrome as distinct
# from the current conversation. An explicitly labelled title inside a reply
# is still part of the reply.
EXCLUDE = ('[role=log],[role=article],[role=alert],[role=alertdialog],dialog,[role=dialog],'
           '[role=status],[role=tooltip],[data-message-role],[data-message-author-role],'
           '[data-testid=chat-welcome],[data-testid=conversation-welcome],'
           '.chat-welcome,.conversation-welcome,.chat-empty,.conversation-empty,[data-testid=chat-empty-state]')
_CURRENT = ':is([aria-current=true],[aria-current=page]):is([data-chat-id],[data-conversation-id])'
MASK = (f'h2,main header,[role=main] header,{_CURRENT},'
        '[role=region][aria-labelledby] [id],section[aria-labelledby] [id]')

# Use a document-local WeakMap to invalidate a choice when a framework
# replaces a heading while the model is deciding. The local ordinal and
# text never appear in the observation, event ledger or project experience.
_PROBE = r"""({messages, history, omitted, active, edits}) => {
    const source = document, ids = new WeakMap(), prior = new Set();
    let seq = 0;
    const sensitive = """ + runner._SENSITIVE + r""";
    const heading = 'h1,h2,[role=heading]:is([aria-level="1"],[aria-level="2"],:not([aria-level]))';
    const excluded = messages + ',' + omitted + ',[hidden],[inert],[aria-hidden=true],[data-nasus-mask],' +
        'article,footer,[role=banner],form,[role=menu],[role=toolbar],[role=listbox],pre,code,[contenteditable],' +
        '[aria-live]:not([aria-live=off])';
    const interactive = 'button,[role=button],a[href],input,textarea,select,[role=textbox],label';
    const visible = el => !el.closest(excluded) && el.getClientRects().length &&
        el.checkVisibility({opacityProperty:true,visibilityProperty:true});
    function sample({marker, remember}) {
        if (source !== document) return null;
        const rows = [];
        if (remember) prior.add(source.title.trim());
        function add(el, kind) {
            if (!visible(el) || sensitive(el) || el.querySelector(excluded + ',' + interactive)) return;
            const text = el.innerText?.trim();
            if (!text || text.length > 240 || /[\r\n]/.test(text)) return;
            if (remember) { prior.add(text); return; }
            if (prior.has(text)) return;
            if (!ids.has(el)) ids.set(el, ++seq);
            rows.push({kind, key:ids.get(el), text});
        }
        // The answer itself can contain Markdown headings. Only inspect
        // the chat pane above the first visible message and outside history.
        const mains = Array.from(source.querySelectorAll('main,[role=main]')).filter(visible);
        // A named region that owns the editor is also a valid chat pane.
        // Restrict its candidate to its own unique accessible-name source.
        const regions = mains.length ? [] :
            Array.from(source.querySelectorAll('[role=region][aria-labelledby],section[aria-labelledby]'))
                .filter(el=>visible(el) && !el.closest(history) && el.querySelector(edits));
        if (mains.length === 1 || regions.length === 1) {
            const main = mains[0] || regions[0];
            const owner = main.dataset.activeChatId || main.dataset.activeConversationId ||
                main.dataset.chatId || main.dataset.conversationId;
            const first = Array.from(main.querySelectorAll(messages)).find(el =>
                !el.closest(history) && el.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
                el.getClientRects().length);
            const editor = Array.from(main.querySelectorAll(edits)).some(el =>
                !el.closest(history) && el.getClientRects().length &&
                el.checkVisibility({opacityProperty:true,visibilityProperty:true}));
            if (remember || ((!owner || owner === marker) && first && editor)) {
                if (!mains.length) {
                    const id = main.getAttribute('aria-labelledby').trim();
                    const labels = Array.from(source.querySelectorAll('[id]')).filter(e=>e.id===id);
                    const label = labels[0];
                    if (id && labels.length === 1 && main.contains(label) && !label.closest(history+','+interactive)
                        && (remember || label.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING)) {
                        add(label,'region');
                    }
                } else for (const el of main.querySelectorAll(heading+',header')) {
                    if (el.closest(history+','+interactive)) continue;
                    if (!remember && !(el.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
                    if (el.matches('header')) {
                        if (el.querySelector(heading)) continue;
                        // A toolbar can surround an unlabelled title. Inspect only
                        // standalone text outside controls and never concatenate them.
                        if (!el.querySelector(interactive)) {
                            add(el,'header');
                            continue;
                        }
                        for (const leaf of el.querySelectorAll('div,span,strong,b')) {
                            if (leaf.childElementCount || leaf.closest(interactive+','+history)) continue;
                            add(leaf,'header');
                        }
                    } else {
                        add(el,'heading');
                    }
                }
            }
        }
        // Read only an application-designated current row whose business
        // identifier equals the one bound to this case. Never search history.
        for (const row of source.querySelectorAll(active)) {
            if (!row.closest(history)) continue;
            const id = row.dataset.chatId || row.dataset.conversationId;
            if (remember || id === marker) add(row,'current');
        }
        return rows;
    }
    return sample;
}"""

_ROLES = {
    "region": ("region-label", "main", "当前对话区域新增或更新的可访问名称"),
    "heading": ("heading", "main", "会话主区新增或更新的标题"),
    "header": ("heading", "main", "会话顶部新增或更新的标题"),
    "current": ("current-item", "sidebar", "已绑定当前会话的侧栏标题"),
}


@dataclass(repr=False)
class Probe:
    reader: object
    selected: dict | None = None
    marked: bool = False
    calls: int = 0
    elapsed: float = 0
    feedback: str = ""


async def baseline(page, scope):
    """Remember the visible pre-submit values, including changes while choosing an Agent."""
    from . import cycle_chat_controls as chat, cycle_environment as sessions

    state, env = scope.dynamic, scope.environment
    if not (scope.navigator and env and env.mode == "fresh" and not state.turns and not state.immediate_topic):
        return
    if not state.title_probe:
        args = dict(messages=sessions._MESSAGES, history=sessions._HISTORY_AREAS, omitted=EXCLUDE,
                    active=_CURRENT, edits=chat._FIELD)
        state.title_probe = Probe(await page.evaluate_handle(_PROBE, args))
    await state.title_probe.reader.evaluate("fn => fn({remember:true})")


async def _candidates(scope):
    from . import cycle_dynamic, cycle_environment

    state = scope.dynamic
    items = await state.title_probe.reader.evaluate("(fn,marker) => fn({marker})", scope.environment.marker)
    if items is None:
        raise runner._Unavailable("会话文档已替换，无法核验首问前后的动态标题。")
    rows = []
    for row in items:
        text = row["text"]
        if (text in {state.query.strip(), state.reply.strip()} or cycle_environment.placeholder(text)
                or cycle_dynamic._PLACEHOLDER.fullmatch(text) or cycle_dynamic._TITLE_LOADING.fullmatch(text)):
            continue
        rows.append(row)
    if len({r["text"] for r in rows}) > 1 or len({r["kind"] for r in rows}) != len(rows):
        raise runner._Unavailable("新出现的标题位置或内容存在冲突，未依据预期关键词猜选目标。")
    return rows


async def read(page, scope, name):
    """Resolve a stable location once, then verify the same observation for each assertion."""
    from . import cycle_dynamic, cycle_environment, cycle_targets

    await cycle_environment.verify(page, scope)
    state = scope.dynamic
    probe = state.title_probe
    explicit = await cycle_dynamic._title(page, name, False, state)
    if await cycle_targets._count(explicit):
        if probe.selected:
            raise runner._Unavailable("已核验的标题来源发生变化，未混用不同位置的结果。")
        probe.marked = True
        return await cycle_dynamic._value(explicit)
    if probe.marked:
        raise runner._Unavailable("会话标题标记已消失，未改用其他区域的文本。")
    rows = await _candidates(scope)
    if probe.selected:
        if probe.selected not in rows:
            raise runner._Unavailable("已选标题在断言期间被替换或内容发生变化，未改用其他位置。")
        return probe.selected["text"]
    if not rows or scope.pending:
        return None
    await asyncio.sleep(.18)
    if scope.pending or rows != await _candidates(scope):
        return None
    nav = scope.navigator
    if probe.calls >= 3:
        raise runner._Unavailable("复查后仍无法确定会话标题位置，未重复发送问题。")
    probe.calls += 1
    candidates = {f"t{probe.calls}x{i}": row for i, row in enumerate(rows, 1)}
    controls = []
    for code, item in candidates.items():
        role, zone, label = _ROLES[item["kind"]]
        controls.append(dict(id=code, role=role, zone=zone, label=label, actions=["locate_title"]))
    view = dict(goal="locate_title", target="会话标题", controls=controls, choices=["stop", "recheck"],
                state=dict(submitted=True, candidate_count=len(rows), reply_received=True, identity_bound=True),
                recent=nav.recent[-6:], experience=[], feedback=probe.feedback)
    start = monotonic()
    decision = await nav._request(scope, view)
    probe.elapsed += monotonic() - start
    trace = nav.trace[-1]
    if not decision:
        if probe.calls < 3:
            nav.local_review("title")
        probe.feedback = "invalid_choice"
        return None
    action = decision["action"]
    if action == "stop":
        trace["outcome"] = "stopped"
        raise runner._Unavailable("主控模型未确认标题位置，未猜选目标或重复发送问题。")
    if action == "recheck":
        trace["outcome"] = "observed"
        probe.feedback = "state_rechecked"
        return None
    if action != "locate_title" or decision["id"] not in candidates:
        trace["outcome"] = "rejected"
        probe.feedback = "invalid_choice"
        return None
    await cycle_environment.verify(page, scope)
    if scope.pending or await explicit.count() or rows != await _candidates(scope):
        trace["outcome"] = "changed"
        probe.feedback = "page_changed"
        return None
    probe.selected = candidates[decision["id"]]
    nav.title_steps.append(scope.step)
    nav.recent.append(action)
    trace.update(outcome="selected", diagnostic="已复核" + _ROLES[probe.selected["kind"]][2] + "，由本机执行原始断言。")
    trace.setdefault("evidence", []).extend(["dynamic_title", "title_checked"])
    return probe.selected["text"]
