"""A local, bounded projection of the chat pane for the UI controller.

The DOM reader returns categories, never text, paths, input contents or a
serialized accessibility tree. Role queries use the browser's accessible-name
algorithm independently of the markup and of the screenshot permission.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re

from . import cycle_chat_controls as chat, cycle_environment as sessions


@dataclass(frozen=True)
class Scene:
    pane: bool = False
    intro: str = ""
    position: str = ""
    headings: int = 0
    logs: int = 0
    controls: int = 0
    prior_content: bool = False
    region: bool = False

    def summary(self):
        return dict(scope="region" if self.region else "main" if self.pane else "document", invitation=self.intro or "none",
                    relation_to_input=self.position or "unknown", headings=self.headings,
                    message_logs=self.logs, controls=self.controls, conversation_content=self.prior_content)


# Short, passive invitations in the same work area as the editor. A toast,
# application bar, input placeholder, menu label or message cannot be a prompt.
# Never forward the page's words, even those that look like a prompt.
_READ = r"""({fields, excluded, messages}) => {
    const visible = e => e.isConnected && !e.closest(excluded) && e.getClientRects().length > 0
        && e.checkVisibility({visibilityProperty:true,opacityProperty:true});
    const editors = Array.from(document.querySelectorAll(fields)).filter(visible);
    const editor=editors.length === 1 && window === top ? editors[0] : null;
    const main=editor?.closest('main,[role=main]');
    const pane=main || editor?.closest('[role=region][aria-labelledby],section[aria-labelledby]');
    const root=pane || document.body;
    const records=Array.from((main || document.body).querySelectorAll('[role=log],[role=feed]')).filter(visible);
    const prior_content=records.some(e=>!!(e.innerText?.trim() || e.querySelector('article,[role=article]')));
    const nodes=root.querySelectorAll('*');
    if (!editor || nodes.length > 3500) return {prior_content};
    const box=editor.getBoundingClientRect();
    const linked=new Set(['aria-describedby','aria-labelledby'].flatMap(key =>
        (editor.getAttribute(key)||'').split(/\s+/).filter(Boolean).map(id=>document.getElementById(id))));
    const passive = 'header,footer,nav,aside,form,button,label,a,select,textarea,[contenteditable],'+
        '[role=button],[role=menu],[role=tab],[role=alert],[role=status],[role=banner],'+
        '[role=alertdialog],[role=dialog],[role=log],[aria-live],[aria-modal=true],'+
        '[role=navigation],[role=complementary],[role=tooltip],[onclick]';
    const greeting = /^(?:(?:你好|您好|嗨|欢迎(?:回来|使用)?|早上好|下午好|晚上好|今天|现在|接下来)[，,！!。 ]*){0,3}/;
    const invitations = [
        /^(?:请|可以|试着|开始|直接)?(?:输入|提出|发送|写下|说出)(?:一个|你的|您的|您想问的|你想问的)?(?:消息|问题|提问|需求|疑问)$/,
        /^(?:我|有什么|有什么我|我有什么|你有什么|您有什么|我能|我可以|我能够|有啥)(?:可以|能|能够|需要)?(?:帮助|帮)(?:到)?[你您](?:的|吗|什么|做什么|解决什么问题)?$/,
        /^[你您]?(?:想|要|想要)(?:问|聊|了解)(?:点|些|一聊)?什么$/,
        /^(?:how (?:can|may) i help(?: you)?(?: today)?|ask (?:me )?(?:anything|a question))$/i,
        /^what (?:can i help you with|would you like to (?:ask|discuss))$/i
    ];
    let headings=0, controls=0, count=0, intro='', position='';
    for (const e of nodes) {
        if (!visible(e)) continue;
        if (e.matches('h1,h2,[role=heading]')) headings++;
        if (e.matches('button,[role=button],textarea,[role=textbox]')) controls++;
        if (!pane || e.closest(passive+','+messages) || e.childElementCount > 4 ||
            !Array.from(e.childNodes).some(n=>n.nodeType===3 && n.textContent.trim()) ||
            e.querySelector('button,input,textarea,[contenteditable],a,[role=button]')) continue;
        const r=e.getBoundingClientRect();
        if (!r.width || !r.height || r.bottom <= 0 || r.top >= innerHeight || r.left >= innerWidth ||
            r.right <= 0) continue;
        let floating=false;
        for (let parent=e; parent && parent!==pane; parent=parent.parentElement) {
            if (['fixed','sticky'].includes(getComputedStyle(parent).position)) {floating=true; break}
        }
        if (floating) continue;
        const text=(e.innerText || '').trim().replace(/\s+/g,' ');
        if (!text || text.length>54) continue;
        const heading=e.matches('h1,h2,h3,[role=heading]');
        const prompt=text.replace(greeting,'').replace(/[?？。!！.… ]+$/,'');
        // A new heading explicitly describing the editor, grouped together
        // with multiple question starters, can use any language or wording.
        const starters=heading && linked.has(e) && !e.parentElement.contains(editor)
            && !e.parentElement.querySelector(messages)
            && Array.from(e.parentElement.querySelectorAll('button,[role=button]'))
                .filter(b=>visible(b) && !b.closest(messages) && /[?？]$/.test(b.innerText?.trim())).length >= 2;
        if (!starters && !invitations.some(pattern=>pattern.test(prompt))) continue;
        intro=starters?'linked_starters':heading?'prompt_heading':'prompt_text';
        position=r.bottom <= box.top ? 'above' : r.top >= box.bottom ? 'below' : 'beside';
        count++;
    }
    return {pane:!!pane, region:!!pane && !main, intro:count===1?intro:'', position:count===1?position:'',
            headings:Math.min(9,headings),controls:Math.min(24,controls),logs:Math.min(9,records.length),prior_content};
}"""


async def read(page):
    return Scene(**await page.evaluate(_READ, dict(
        fields=chat._FIELD, excluded=sessions._SURFACE_EXCLUDE, messages=sessions._MESSAGES)))


async def roles(page):
    """Only counts for browser-computed roles, including implicit ARIA roles."""
    names = ("main", "region", "heading", "textbox", "button", "navigation", "log", "dialog")
    counts = await asyncio.gather(*(page.get_by_role(name).count() for name in names))
    return {name: min(count, 24) for name, count in zip(names, counts)}


async def survey(page):
    """Additional read-only view of disclosure controls and named landmarks."""
    main = page.get_by_role("main")
    unique_main = await main.count() == 1
    if not unique_main:
        main = page.get_by_role("region").filter(has=page.get_by_role("textbox"))
        if await main.count() != 1:
            return dict(unique_main=False, unique_region=False)
    controls = main.get_by_role("button")
    return dict(unique_main=unique_main, unique_region=not unique_main, accessible_roles=await roles(page),
                prompts=min(4, await main.get_by_role("heading", name=re.compile(
                    r"提问|问题|帮助|帮你|帮您|ask|help", re.I)).count()),
                menus=min(6, await controls.and_(page.locator(
                    '[aria-expanded=false],[aria-haspopup=menu]')).count()))
