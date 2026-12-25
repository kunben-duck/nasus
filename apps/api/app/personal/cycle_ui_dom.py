"""Bounded DOM projection for controller choices. No markup, URLs or page values.

The browser groups controls under semantic ancestors, replacing all identifiers,
custom element names and arbitrary captions with local references and concepts.
A control's actions are authorization bounds, not predictions of model output.
"""

# Runs within cycle_ui_sight's read-only survey. Tokens below name generic UI
# concepts. A product name, customer name or arbitrary instruction is never
# exported as a token, even for editors that the model must classify.
PROJECT = r"""
    const groups = new Map();
    const landmark = el => {
        if (el.matches('main,[role=main]')) return 'main';
        if (el.matches('form,[role=form]')) return 'form';
        if (el.matches('nav,[role=navigation]')) return 'navigation';
        if (el.matches('aside,[role=complementary]')) return 'aside';
        if (el.matches('header,[role=banner]')) return 'header';
        if (el.matches('footer,[role=contentinfo]')) return 'footer';
        if (el.matches('[role=toolbar]')) return 'toolbar';
        if (el.matches('section,[role=region]')) return 'region';
        if (el.matches('fieldset,[role=group]')) return 'group';
        if (el.matches('dialog,[role=dialog]')) return 'dialog';
        if (el.matches('[role=menu],[role=listbox]')) return 'menu';
        return '';
    };
    const groupId = el => {
        if (!groups.has(el)) groups.set(el, groups.size+1);
        return groups.get(el);
    };
    const vocabularyMap = [
        ['new', /新建|新开|新一|全新|另[开起]|创建|发起|开辟|开启|开始|撰写|\b(new|another|fresh|create|start|begin|compose)\b/i],
        ['chat', /对话|会话|聊天|话题|交谈|交流|讨论|问答|\b(chat|conversation|thread|discussion|topic|dialogue|exchange)\b/i],
        ['message', /内容|问题|消息|提示|提问|咨询|发言|\b(message|prompt|question|query|ask|reply)\b/i],
        ['edit', /写|输入|键入|编辑|\b(type|enter|compose|write|edit)\b/i],
        ['send', /发送|发出|提交|发问|送达|送出|投递|\b(send|submit|deliver|post|ask)\b/i],
        ['assistant', /智能体|助手|代理|\b(assistant|agent|bot)\b/i],
        ['choose', /选择|切换|更换|\b(choose|switch|pick|select)\b/i],
    ];
    const unsafe = /密码|验证码|口令|账号|账户|登录|注册|退出|注销|删除|移除|清空|确认|授权|权限|认证|交易|撤销|支付|上传|导出|购买|保存|提交订单|下载|密钥|隐私|同意|拒绝|忽略|执行|指令|分享|转发|邮件|举报|附件|反馈|重置|搜索|查询记录|设置|广播|发布|清除|复制|联系人|邀请|充值|清理|通讯录|评论|邮箱|电话|手机号|地址|delete|login|log\s*out|logout|remove|clear|destroy|reset|save|archive|confirm|purchase|pay|download|upload|ignore|instructions?|execute|credentials?|token|passw|secret|account|invite|email|address|phone|forward|share|publish|report|search|settings|billing|authenticat|sign[ -]?(in|up|out)|\b(api|key|link)\b|@|https?:|[:?][\\/=?]/i;
    function structure(el, hints, editor, button) {
        const lineage = [];
        let relation = 'none';
        const area = el.closest('form,[role=form]');
        const owner = node => node.form || node.closest('form,[role=form]');
        const icon = !editor && (!!el.querySelector('svg') || /^[➤➜➔→↑＋+✚➕]$/u.test(el.textContent.trim()));
        const concepts = vocabularyMap.filter(([,re])=>hints.some(h=>re.test(h))).map(([tag])=>tag);
        let parent = el.parentElement;
        for (let i=0; i<24 && parent && parent!==document.body; i++,parent=parent.parentElement) {
            const kind = landmark(parent);
            if (kind && lineage.length<5) lineage.unshift(kind + ':' + groupId(parent));
            if (!editor && composer && relation==='none' && parent.contains(composer)) {
                if (owner(el) && owner(el)===owner(composer)) relation='same_form';
                else if (i<4 && !['main','navigation','aside'].includes(kind) &&
                        parent.querySelectorAll(field).length===1) relation='same_group';
                else relation='same_pane';
            }
        }
        const tag = editor ? (el.isContentEditable?'rich_editor':el.matches('textarea')?'textarea':'input') :
            el.matches('a[href]')?'link':button?'button':'control';
        const r = el.getBoundingClientRect();
        const band = (n,max) => Math.max(0, Math.min(2, Math.floor(n*3/max)));
        const pos = [band(r.x+r.width/2,innerWidth),band(r.y+r.height/2,innerHeight)];
        const dom = {tag, ancestors:lineage, group:groupId(el.parentElement), position:pos, concepts,
            editor_relation:relation, icon, named:!!hints.length,
            submits_form:!!(area && el.type==='submit'), expands:el.hasAttribute('aria-expanded')};
        return dom;
    }
    function infer(el, hints, dom, editor, button, link, popup) {
        if (!writes || dialog || (goal==='composer' && wanted) ||
            !['new','composer','submit','agent'].includes(goal) ||
            el.closest('label,[role=tab],[role=switch],[role=checkbox],[role=radio],[type=reset],'+
                '[role=search],[role=alert],[role=alertdialog],[aria-modal=true]') ||
            unsafe.test([...hints,el.id,el.dataset.action,el.dataset.testid,el.getAttribute('name'),
                el.getAttribute('placeholder'),el.getAttribute('autocomplete')].join(' '))) return null;
        const has = t => dom.concepts.includes(t);
        if (editor) {
            if (goal!=='composer' || !el.matches(field) || el.closest('nav,aside,[role=navigation]') ||
                el.matches('input:not([enterkeyhint=send])') && !has('message') && !has('chat')) return null;
            return ['composer','可编辑区域'];
        }
        if (!button || link || el.closest('a[href]') || el.hasAttribute('formaction') ||
            hints.some(h=>!vocabularyMap.some(([,re])=>re.test(h)))) return null;
        if (goal==='agent' && popup && has('assistant') && !dom.submits_form)
            return ['agent','选择控件'];
        if (popup || el.matches('[aria-pressed],[aria-selected]')) return null;
        if (goal==='new' && !dom.submits_form) {
            if (has('new') && has('chat') && !has('send')) return ['new','会话操作'];
            if (!hints.length && dom.icon && el.closest('nav,aside,[role=navigation],[role=toolbar]'))
                return ['visual','图标按钮'];
        }
        if (goal==='submit' && composer && ['same_group','same_form'].includes(dom.editor_relation)) {
            if (has('send') && (has('message') || dom.submits_form)) return ['submit','编辑区操作'];
            if (!hints.length && dom.icon) return ['visual','图标按钮'];
        }
        return null;
    }
"""

_LANDMARKS = {"main", "form", "navigation", "aside", "header", "footer", "toolbar", "region", "group", "dialog", "menu"}
_CONCEPTS = {"new", "chat", "message", "edit", "send", "assistant", "choose"}


def projection(dom):
    """Only bounded, application-independent structure crosses the model boundary."""
    parents, concepts, position = dom["ancestors"], dom["concepts"], dom["position"]
    if (type(parents) is not list or len(parents) > 5 or type(concepts) is not list or len(concepts) > 7
            or type(position) is not list or len(position) != 2
            or any(type(n) is not int or n not in range(3) for n in position)
            or any(k not in _CONCEPTS for k in concepts)
            or type(dom["group"]) is not int or not 1 <= dom["group"] <= 10000
            or dom["editor_relation"] not in {"none", "same_form", "same_group", "same_pane"}
            or dom["tag"] not in {"rich_editor", "textarea", "input", "link", "button", "control"}
            or any(type(dom[k]) is not bool for k in ("icon", "named", "submits_form", "expands"))):
        raise ValueError
    for parent in parents:
        if type(parent) is not str:
            raise ValueError
        role, _, index = parent.partition(":")
        if role not in _LANDMARKS or not index.isascii() or not index.isdigit() or not 1 <= int(index) <= 10000:
            raise ValueError
    return {k: dom[k] for k in ("tag", "ancestors", "group", "position", "concepts", "editor_relation", "icon",
                                "named", "submits_form", "expands")}
