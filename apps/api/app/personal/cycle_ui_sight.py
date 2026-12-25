"""Bounded, read-only observations of controls in the authorized top document.

Only the closed vocabulary and the current approved control name can cross
the browser boundary. Locator indices are valid for this observation only.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re

import httpx

from . import (cycle_chat_controls as chat, cycle_ui_dom, cycle_entry, cycle_environment, cycle_login_ui,
               cycle_targets, cycle_ui_runner as runner)


@dataclass(frozen=True)
class Candidate:
    locator: object = field(repr=False, compare=False)
    role: str
    label: str
    actions: tuple[str, ...]
    zone: str
    dom: dict = field(default_factory=dict, compare=False)
    visual: bool = False


_LIMIT = 24
_NAMED = {"click", "fill", "select", "check", "uncheck", "option", "composer"}
# The model can see several safe paths (e.g. a toolbar, a side panel and
# an existing menu); the controller decides which to try and when to stop.
_NAMES = {
    "new": cycle_entry._NEW.pattern + "|" +
           r"^(?:(?:开启|开始|发起|新建|创建|另开)(?:一个)?新?(?:话题|讨论|交流)|"
           r"新话题|另开(?:会话|对话)|new (?:thread|topic)|start a (?:chat|conversation))$",
    "agent": chat.AGENT.pattern + r"|^(?:(?:切换|选择|更换)助手|助手列表|(?:choose|change|switch) agent)$",
    "composer": chat._COMPOSER.pattern + r"|^(?:问我一个问题|有什么可以帮你|写下你的问题|说点什么|输入提问)[…。.]?$",
    "submit": chat._SEND.pattern + r"|^(?:发出消息|提交问题|send prompt)$",
    "expand": cycle_entry._EXPAND.pattern,
    "menu": r"^(?:更多(?:操作|工具|功能)?|会话工具|对话工具|主题工具|工具栏|菜单|侧边栏|导航菜单|"
            r"more(?: actions| tools)?|menu|chat tools|sidebar)$",
    "dismiss": r"^(?:知道了|我知道了|稍后再说|暂时跳过|跳过引导|关闭提示|关闭引导|"
               r"got it|maybe later|skip tour|dismiss)$",
    "context": r"^(?:首页|帮助|帮助中心|设置|搜索|反馈|历史记录|历史会话|会话列表|"
               r"模型选择|选择模型|"
               r"home|help|settings|search|history|feedback)$",
}
# Unfamiliar menu captions may include names of customers or projects. Export
# only fixed concepts, never unmatched parts, identifiers or panel contents.
_MENU_TERMS = (
    "新建", "开始", "发起", "开启", "切换", "工作台", "工作区", "空间", "会话", "对话", "聊天",
    "聊一聊", "聊聊", "问一问", "问答", "提问", "知识", "助手", "智能体", "消息", "历史", "最近",
    "话题", "讨论", "工具", "应用", "功能", "资源", "收藏", "常用", "快捷", "外观", "主题",
    "界面", "颜色", "字体", "偏好", "语言", "布局", "个性化", "导航", "管理", "选项", "列表",
    "分组", "入口", "菜单", "更多", "展开", "打开",
)
# Custom framework controls can be bound through an onclick property rather
# than an attribute. Never read handlers, HTML, form values, or editable text.
_NODES = ("button,input,textarea,select,a[href],summary,[contenteditable],[role],"
          "[data-testid],[aria-label],[title],div,span,li,i")
_SURVEY = r"""(nodes, {goal, names, wanted, writes, messages, newId, terms, field, composer}) => {
    if (window !== window.top) return [];
    const sensitive = """ + runner._SENSITIVE + r""";
    const patterns = Object.entries(names).map(([k, pattern]) => [k, new RegExp(pattern, 'i')]);
    const exact = wanted ? new RegExp(wanted, 'i') : null;
    const create = new RegExp(newId, 'i');
    const exclude = messages + ',[data-nasus-mask],[hidden],[aria-hidden=true],[inert],[aria-disabled=true],'+
        '[role=log],[data-testid=conversation-item],[data-testid=chat-item],.chat-history-item,.conversation-item,'+
        ':is([data-chat-id],[data-conversation-id]):not(main,body,[role=main]),[download]';
    const controls = 'button,a[href],input,textarea,select,summary,[contenteditable],'+
        '[role=button],[role=link],[role=menuitem],[role=option],[role=tab],[role=checkbox],[role=radio]';
    const visible = el => el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0 &&
        el.checkVisibility({opacityProperty:true,visibilityProperty:true});
    const dialogs = Array.from(document.querySelectorAll(
        'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]')).filter(visible);
    if (dialogs.length > 1) return [];
    const dialog = dialogs[0];
    if (dialog && (dialog.querySelector('form,input,textarea,select,[contenteditable]') ||
        !/新手|引导|欢迎使用|使用提示|功能介绍|新功能|小贴士|onboarding|welcome|tour/i.test(
            [dialog.getAttribute('aria-label'), dialog.innerText].join(' ')) ||
        /授权|登录|隐私|协议|密码|同意|支付|删除|确认|permission|password|privacy|consent|sign in|delete|confirm/i.test(
            [dialog.getAttribute('aria-label'), dialog.innerText].join(' ')))) return [];
    const target = document.querySelector('base[target]')?.getAttribute('target');
    function local(raw, dest) {
        try {
            const url = new URL(raw || location.href, document.baseURI);
            return (!dest || dest === '_self') && url.origin === location.origin && /^https?:$/.test(url.protocol)
                && !url.username && !url.password;
        } catch { return false; }
    }
    const vocabulary = new RegExp(terms.join('|'), 'g');
    function menuLabel(el, hints) {
        // Limit an inferred affordance to disclosure in chrome. An arbitrary
        // button with a familiar word is not evidence of a menu.
        if (!el.matches('button,[role=button]') || el.form || el.closest('form,a,label') ||
            !el.closest('header,nav,aside,[role=navigation],[role=toolbar],.toolbar') ||
            el.getAttribute('aria-expanded') === 'true') return '';
        const panel = document.getElementById(el.getAttribute('aria-controls') || '');
        if (el.getAttribute('aria-haspopup') !== 'menu' &&
            !(el.getAttribute('aria-expanded') === 'false' && panel && !visible(panel))) return '';
        if (!hints.every(t => /^[\u4e00-\u9fff ]{1,20}$/.test(t)) ||
            /密码|验证码|账号|账户|登录|退出|注销|删除|清空|确认|授权|权限|认证|交易|撤销|支付|发送|上传|导出|购买|保存|提交|下载|密钥|隐私|同意|拒绝|忽略|执行|指令|delete|submit|logout|remove|pay|download/i.test(
                [...hints, el.dataset.action, el.dataset.testid].join(' '))) return '';
        const aliases = {'聊一聊':'聊天', '聊聊':'聊天', '问一问':'提问'};
        const tags = new Set(hints.flatMap(t => t.match(vocabulary) || []).map(tag => aliases[tag] || tag));
        if (!tags.size || tags.size > 6 || !Array.from(tags).some(tag =>
                !/^(管理|列表|分组|选项|打开|开启|展开|新建|开始|发起|切换|更多|入口|菜单)$/.test(tag))) return '';
        if (tags.size === 1) tags.add('入口');
        return Array.from(tags).join(' · ');
    }
    """ + cycle_ui_dom.PROJECT + r"""
    const result = [];
    for (const [i, el] of nodes.entries()) {
        if (!el.isConnected || (dialog && !dialog.contains(el)) || el.closest(exclude) ||
            el.matches(':disabled,[readonly],[aria-readonly=true],input[type=hidden]') ||
            el.parentElement?.closest(controls) || el.closest('label')?.control && el.closest('label').control !== el)
            continue;
        const editor = el.matches('textarea,input:not([type]),input[type=text],input[type=search],[contenteditable]') &&
                       (!el.hasAttribute('contenteditable') || el.isContentEditable);
        const button = el.matches('button,a[href],input[type=button],input[type=submit],summary,'+
                                  '[role=button],[role=link],[role=menuitem],[role=tab]');
        const option = el.matches('[role=option],[role=radio],[role=menuitemradio],[role=menuitemcheckbox]');
        const toggle = el.matches('input[type=radio],input[type=checkbox],[role=checkbox],[role=switch],[role=radio]');
        const custom = !editor && !toggle && !option && el.matches('div,li,span,i') &&
            (el.onclick || el.tabIndex >= 0 ||
            (el.parentElement && getComputedStyle(el).cursor === 'pointer' && getComputedStyle(el.parentElement).cursor !== 'pointer'));
        if (!(editor || button || option || toggle || custom || el.matches('select')) ||
            el.querySelector(controls) || !visible(el) || sensitive(el) || getComputedStyle(el).pointerEvents === 'none')
            continue;
        const link = el.closest('a[href]');
        if (link && (!local(link.getAttribute('href'), link.getAttribute('target') ?? target) ||
            /\/(?:chats?|conversations?|c)\/(?!new\/?(?:[?#]|$))[^/?#]+/i.test(link.href))) continue;
        const form = el.form;
        if (form && !local(el.getAttribute('formaction') ?? form.getAttribute('action'),
            el.getAttribute('formtarget') ?? form.getAttribute('target') ?? target)) continue;
        const formSubmit = form && ['submit','image'].includes(el.type);
        const popup = el.hasAttribute('aria-controls') || ['true','menu','listbox'].includes(el.getAttribute('aria-haspopup'));
        const names = [el.getAttribute('aria-label'),el.getAttribute('title'),
            ...(el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
                .map(id => document.getElementById(id)?.textContent),
            ...Array.from(el.labels || [], label => label.innerText)];
        if (editor) names.push(el.placeholder);
        if (!editor && (button || custom || option)) {
            names.push(el.innerText);
            // For input buttons the value is the visible caption. Only accept it
            // as a consistency check and never export it as a label.
            if (el.matches('input[type=button],input[type=submit]') && el.value &&
                !names.some(t => t && t.trim() === el.value.trim())) continue;
            for (const icon of el.querySelectorAll('span[title],svg[aria-label],i[title]'))
                names.push(icon.getAttribute('title') || icon.getAttribute('aria-label'));
        }
        const hints = names.filter(Boolean).map(t => t.trim().replace(/\s+/g,' '))
            .filter(t => !/^[\s+＋✚➕☰⋯…➤🤖\uE000-\uF8FF]*$/u.test(t));
        if (hints.some(h => h.length > 32)) continue;
        const test = el.dataset.testid || '';
        const token = el.dataset.action || '';
        if (/delete|destroy|remove|logout|revoke|purchase|payment|download|reset|授权|删除|清空|注销|购买|支付/i.test(
                [test, token, el.id, el.getAttribute('name')].join(' '))) continue;
        const marks = [];
        if (create.test(test)) marks.push(['new','新建对话']);
        if (/^agent-(trigger|select|picker)$/.test(test) || /^(select|switch)-agent$/.test(token))
            marks.push(['agent','Agent']);
        if (/^send(-message)?(-button)?$/.test(test) || /^send(-message)?$/.test(token) ||
            el.querySelector('[data-icon=send]')) marks.push(['submit','发送']);
        if (/^(chat-input|message-input|prompt-textarea|chat-composer)$/.test(test) ||
            el.dataset.role === 'chat-input' || el.enterKeyHint === 'send') marks.push(['composer','消息输入框']);
        if (marks.length > 1) continue;
        const dom = structure(el,hints,editor,button);
        let [kind, label] = marks[0] || [];
        // Contradictory names never turn a control into a valid target.
        if (hints.length) {
            if (exact && hints.every(h => exact.test(h))) {
                if (kind && !hints.every(h => patterns.some(([k, p]) => k === kind && p.test(h)))) continue;
                kind = 'exact';
            } else {
                const match = patterns.find(([k,p]) => (!kind || k === kind) && hints.every(h => p.test(h)));
                if (!match) {
                    if (kind || dialog || !writes) continue;
                    label = menuLabel(el, hints);
                    if (label) kind = 'menu';
                    else {
                        const inferred = infer(el,hints,dom,editor,button,link,popup);
                        if (!inferred) continue;
                        [kind,label] = inferred;
                    }
                } else {
                    kind = match[0];
                }
            }
            if (!label || marks.length) label = hints[0];
        }
        if (goal === 'composer' && editor && !el.matches(field)) continue;
        if (!kind && editor && !el.matches('input') && !el.closest('nav,aside,[role=navigation]') &&
            !unsafe.test([el.id,el.dataset.action,el.dataset.testid,el.getAttribute('name'),
                el.getAttribute('placeholder'),el.getAttribute('autocomplete')].join(' ')))
            [kind,label] = ['composer','空白编辑区'];
        if (!kind) [kind,label] = infer(el,hints,dom,editor,button,link,popup) || [];
        if (!kind) continue;
        const visual = kind === 'visual';
        if (visual) kind = goal;
        if (goal === 'submit' && kind === 'submit') {
            if (el.closest('label,[role=tab],[type=reset]')) continue;
            const owner = node => node.form || node.closest('form');
            if (composer && owner(el) !== owner(composer)) continue;
        }
        const zone = dialog ? 'dialog' : el.closest('aside,nav,[role=navigation]') ? 'sidebar' :
            el.closest('[role=toolbar],header,.toolbar') ? 'toolbar' : 'main';
        const role = editor ? 'textbox' : el.matches('select') ? 'select' : toggle ? 'checkbox' :
            option ? 'option' : link ? 'link' : el.getAttribute('role') === 'menuitem' ? 'menuitem' : 'button';
        const actions = [];
        if (goal !== 'inspect' && dialog) {
            if (writes && kind === 'dismiss' && !link && !formSubmit && (button || custom)) actions.push('dismiss');
        } else if (goal !== 'inspect') {
            if (writes && !link && !formSubmit && (button || custom) && el.getAttribute('aria-expanded') !== 'true') {
                if (kind === 'expand' || (kind === 'menu' && popup)) actions.push('expand');
                if (kind === 'menu' && popup) actions.push('hover');
            }
            if (kind === 'exact') {
                if ((goal === 'click' && (button || custom)) || (goal === 'fill' && editor) ||
                    (writes && goal === 'composer' && editor && !el.matches('input[type=search]')) ||
                    (goal === 'select' && role === 'select') || (['check','uncheck'].includes(goal) && toggle) ||
                    (writes && goal === 'option' && !link && !formSubmit && (option || button || custom))) actions.push(goal);
            } else if (writes && goal === kind) {
                if ((goal === 'composer' && !exact && editor && !el.matches('input[type=search]')) ||
                    (goal === 'new' && !formSubmit && (button || custom)) ||
                    (goal === 'agent' && !formSubmit && !link && (button || custom)) ||
                    (goal === 'submit' && !link && (button || custom))) actions.push(goal);
            }
        }
        result.push({i, role, label, actions, zone, dom, visual});
    }
    const composers = result.filter(item => item.actions.includes('composer'));
    if (composers.length > 1) {
        const known = composers.some(c => !['空白编辑区','可编辑区域'].includes(c.label));
        for (const item of composers) {
            if (known && item.label === '空白编辑区') item.actions = [];
            else if (!known && !composers.some(c => c.dom.concepts.includes('message') ||
                    c.dom.concepts.includes('chat'))) item.visual = true;
        }
    }
    return result;
}"""


async def observe(page, scope, goal: str, name: str = "", *, editor=None) -> list[Candidate]:
    """Never expose HTML, URLs, chat text or action arguments to the model."""
    await cycle_environment._check_page(page, scope)
    login = page.locator(cycle_login_ui._LOGIN_FORM).or_(page.get_by_role("heading", name=cycle_entry._LOGIN_HEADING))
    if cycle_login_ui._login_route(httpx.URL(page.url)) or await login.filter(visible=True).count():
        raise runner._Unavailable("页面正在等待登录或验证，未向模型发送页面信息。")
    exact = ""
    if goal in _NAMED and re.fullmatch(r"[\u4e00-\u9fffA-Za-z _-]{1,32}", name.strip()) and not re.search(
            r"密码|登录|验证码|授权|删除|支付|隐私|pass(word|code)|token|secret|credential|sign in|login|delete", name, re.I):
        exact = cycle_targets._name(name.strip(), editable=goal in {"fill", "select", "composer"}).pattern
    if goal == "composer" and name and not exact:
        raise runner._Unavailable("用例指定的消息输入框无法安全核验，未选择其他输入框。")
    controls = page.locator(_NODES)
    rows = await controls.evaluate_all(_SURVEY, dict(
        goal=goal, names=_NAMES, field=chat._FIELD, composer=editor, terms=_MENU_TERMS, wanted=exact, writes=scope.allow_writes,
        messages=cycle_environment._MESSAGES, newId=cycle_entry._ID.pattern))
    await cycle_environment._check_page(page, scope)
    def identity(row):
        return row["zone"], row["role"], row["label"].casefold()

    signatures = Counter(map(identity, rows))
    for row in rows:
        if signatures[identity(row)] > 1:
            # Generic editable controls can be distinguished by DOM group.
            # Duplicate named business actions still have to be unique.
            if row["visual"] or (goal == "composer" and not name and row["role"] == "textbox"):
                continue
            row["actions"] = []
    rows.sort(key=lambda row: not row["actions"])
    if len(rows) > _LIMIT and rows[_LIMIT]["actions"]:
        raise runner._Unavailable("当前页面有过多可操作候选项，未截断后盲选。")
    return [Candidate(controls.nth(row["i"]), row["role"], row["label"], tuple(row["actions"]), row["zone"],
                      row["dom"], row["visual"])
            for row in rows[:_LIMIT]]
