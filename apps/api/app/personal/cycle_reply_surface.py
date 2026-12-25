"""Observe the active conversation locally, without publishing page text to the UI controller."""
from __future__ import annotations

from . import cycle_chat_controls as chat


def _options():
    from . import cycle_environment
    return dict(fields=chat._FIELD, excluded=cycle_environment._SURFACE_EXCLUDE,
                replies=chat.REPLIES, roles=chat.REPLY_ROLES, users=chat.USERS, streams=chat.STREAMS)


_SURFACE = r"""
    const excluded = opts.excluded + ',[role=complementary],[role=alert],[role=status],[role=alertdialog],'
        + '[role=tooltip],[role=progressbar],[role=banner],[data-history],template,script,style';
    const visible = el => el.isConnected && !el.closest(excluded) && el.getClientRects().length > 0 &&
        el.checkVisibility({opacityProperty:true,visibilityProperty:true});
    const fields = Array.from(document.querySelectorAll(opts.fields)).filter(visible);
    const edit = fields.length === 1 ? fields[0] : null;
    // A streaming composer can disappear while the answer is being drawn.
    // Preserve the original pane, never widen it to an unrelated page.
    const pane = edit?.closest('main,[role=main]') || (!edit && opts.before?.pane) || document.body;
    const content = el => visible(el) && !el.closest('textarea,input,[contenteditable],[role=textbox],button,a') &&
        !el.querySelector('textarea,input,[contenteditable],[role=textbox],[data-nasus-mask]') &&
        !!el.innerText?.trim();
    const nodes = css => Array.from(pane.querySelectorAll(css)).filter(content);
    // A single conversation can render its replies in a body-level portal
    // beside main. Do not widen message discovery to unrelated page sections.
    const repliesInView = () => {
        const messages = nodes(opts.replies);
        if (pane === document.body || !edit || !pane.contains(edit) ||
            Array.from(document.querySelectorAll('main,[role=main]')).filter(visible).length !== 1)
            return messages;
        const direct = Array.from(document.body.children).filter(el =>
            el.matches(opts.roles) && content(el) && !el.matches('[aria-live],dialog,[role=dialog]') &&
            !['fixed','sticky'].includes(getComputedStyle(el).position));
        return messages.concat(direct);
    };
    // A speaker caption is not the answer. Require a separate paragraph in
    // that bubble and a preceding message, without testing component names.
    const assistant = /^(?:(?:AI\s*)?助手|模型|assistant|ai)\s*(?:说|答|回答|回复|said)?\s*[:：]?$/i;
    const labelled = () => {
        const pairs = new Map();
        for (const paragraph of nodes('p,pre,blockquote,[role=paragraph]')) {
            let body = paragraph;
            for (let i=0; i<4 && body.parentElement && body.parentElement!==pane; i++) {
                const box = body.parentElement, prev = box.previousElementSibling;
                if (prev && content(prev) && !box.closest(opts.users) &&
                    Array.from(box.childNodes).some(n => n.nodeType===3 && assistant.test(n.textContent.trim()))) {
                    pairs.set(box, {body, prev});
                    break;
                }
                body = box;
            }
        }
        return [...pairs.values()];
    };
"""


async def has_messages(page, *, explicit=False):
    """A positive indication of prior content is never a passing reply assertion."""
    return await page.evaluate("""opts => {""" + _SURFACE + r"""
        if (repliesInView().length || nodes(opts.users+','+opts.streams).length || labelled().length) return true;
        if (opts.explicit) return false;
        if (nodes('[role=log],[role=feed]').length) return true;
        return nodes('article,[role=article]').some(el =>
            el.previousElementSibling && content(el.previousElementSibling) &&
            el.previousElementSibling.matches('article,[role=article]'));
    }""", {**_options(), "explicit": explicit})


async def before_send(page):
    """Keep a weak set of populated nodes in the document until this send settles."""
    return await page.evaluate_handle("""opts => {""" + _SURFACE + r"""
        // Include hidden pre-rendered content. Revealing an old message is
        // not a new reply. Empty shells can still receive a fresh stream.
        const occupied = new WeakSet();
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
            if (!walker.currentNode.nodeValue.trim()) continue;
            for (let e=walker.currentNode.parentElement; e && !occupied.has(e); e=e.parentElement)
                occupied.add(e);
        }
        // A re-render can replace existing DOM nodes. Matching prior text
        // then needs an independent echo of the current question.
        const history = new Set(repliesInView().map(el => el.innerText.trim()));
        return {occupied, pane, history, streams: new WeakSet()};
    }""", _options())


async def latest(page, *, before, message, busy, preferred):
    """Read one local reply in document order, never a raw log or notification."""
    return await page.evaluate("""opts => {""" + _SURFACE + r"""
        const {before, message, busy} = opts;
        const none = [0, '', ''];
        if (before && (!before.pane.isConnected || before.pane !== pane)) return none;
        const reduced = s => s.trim().replace(/[\u200B-\u200D\uFEFF]/g,'').replace(/\s+/g,' ');
        const echoed = el => {
            if (!content(el) || before.occupied.has(el)) return false;
            const value = reduced(el.innerText), expected = reduced(message);
            return value === expected ||
                value.replace(/^(?:你说|用户|you said|you)(?:\s*[:：]\s*|\s+)/i,'') === expected;
        };
        const pairs = before ? labelled().filter(({prev}) => echoed(prev)).map(({body}) => body) : [];
        const rows = new Set(repliesInView().concat(pairs));
        if (before) {
            // Some live regions remove aria-busy once generation finishes.
            for (const el of nodes('[aria-live]')) {
                if (el.matches(opts.streams)) before.streams.add(el);
                if (before.streams.has(el)) rows.add(el);
            }
        }
        const denied = opts.users + ',[aria-invalid=true],[data-status=error],[data-state=error],'
            + '[data-error=true],[role=progressbar],.error,.error-message,header,nav,[role=heading]';
        // Collapse nested annotations on a single message to its content.
        for (const el of rows) {
            for (let parent=el.parentElement; parent && parent!==pane; parent=parent.parentElement)
                rows.delete(parent);
        }
        const replies = [...rows].filter(el => !el.closest(denied) &&
            !el.querySelector('[role=alert],[role=status],[aria-invalid=true],[data-status=error]'));
        replies.sort((a,b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
        const el = replies.at(-1);
        if (!el || (before && before.occupied.has(el)) || el.closest(busy) || el.querySelector(busy)) return none;
        const text = el.innerText.trim();
        if (text.length > 8192) return none;
        if (before && (!el.closest(opts.replies) || before.history.has(text)) && !pairs.includes(el)) {
            // A free-standing live region alone is weak evidence. Require
            // a new, visible echo of this exact submission in the preceding
            // sibling branch of the same conversation, outside the editor.
            let paired = false;
            for (let block=el; block && block!==pane; block=block.parentElement) {
                const prev = block.previousElementSibling;
                if (!prev || !visible(prev) || prev.querySelector(opts.fields) ||
                    prev.matches('header,footer,nav,form,button,[role=button]')) continue;
                if (echoed(prev) || Array.from(prev.querySelectorAll('*')).some(echoed)) {
                    paired = true;
                    break;
                }
            }
            if (!paired) return none;
        }
        const semantic = el.matches(opts.roles), attribute = el.matches(opts.elements);
        const strategy = semantic && attribute ? opts.preferred || 'semantic' :
            semantic ? 'semantic' : attribute ? 'attribute' : '';
        return [replies.length, text, strategy];
    }""", {**_options(), "before": before, "message": message, "busy": busy, "preferred": preferred,
           "elements": chat.REPLY_ELEMENTS})
