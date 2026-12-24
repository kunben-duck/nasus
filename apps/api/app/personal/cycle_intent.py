"""Compile approved UI steps into semantic operations. No selectors or scripts from a model."""
from __future__ import annotations

import re

from . import cycle_runner

# Quotes delimit literals, including punctuation which would otherwise start another obligation.
_QUOTE = re.compile(r'''“[^”]*”|‘[^’]*’|"[^"]*"|'[^']*'|「[^」]*」|『[^』]*』|【[^】]*】''')
_JOIN = re.compile(r"(?:[，,;；。\n、]|然后|接着|并且|且|并(?!非)|后(?=点击|提交|勾选|选择)|"
                   r"\b(?:and then|then|and)\b)\s*", re.I)
_CONTROL = re.compile(r"(?:输入框|下拉列表|下拉框|复选框|文本框|选项框|字段|按钮|链接|菜单|选项|控件|"
                      r"\s+(?:text ?box|check ?box|input|field|dropdown|button|link|option|menu))$", re.I)
_UNSAFE = re.compile(
    r"密码|验证码|口令|密钥|登录|银行卡|删除账户|删除账号|转账|确认支付|执行脚本|"
    r"删除全部|全部删除|删除所有|清空所有|立即支付|确认付款|立即付款|销户|drop database|"
    r"password|passcode|one-time-code|credential|api[_ -]?key|authorization|cookie|"
    r"\b(?:log ?in|sign ?in|token|secret|transfer funds|delete account)\b|"
    r"(?:https?|javascript|file|data):|<script\b", re.I)
_ENTRY = re.compile(
    r"(?:进入|访问|打开|查看|浏览|检查)(?:系统|网站|应用|测试系统|被测系统|当前|起始|目标|指定)?"
    r"(?:首页|主页|页面|网页|网址|地址|链接|入口)|(?:进入|访问|打开)(?:网站|系统|应用|被测系统)|"
    r"(?:visit|open|view|go to) (?:the )?(?:home ?page|page|site|app|website|start page)", re.I)
_ACTIONS = {"open", "click", "fill", "select", "check", "uncheck"}
STEP_FIELDS = frozenset({"source_step", "method", "action", "selector", "path", "value", "auto"})
_CLICK_BASIC = r"点击进入|点击|单击|点按|进入|打开|\b(?:click(?: on)?|press|tap)\b"
_CLICK_ALIASES = r"轻触|点选|按动|按一下|按下|\b(?:activate|hit)\b"
_ASSERTIONS = {"expect_" + name for name in ("visible", "hidden", "text", "value", "checked", "unchecked",
                                               "enabled", "disabled", "url")}
_NEGATIVE = re.compile(r"不再|不得|禁止|不能|不可|不应|不要|不显示|未显示|没有|不存在|隐藏|"
                       r"未勾选|未选中|禁用|置灰|\b(?:no|not|never|hidden|disabled|unchecked|without)\b", re.I)


def ensure_safe(content: dict):
    """Reject unsupported flows before any optional model request or browser work."""
    if not isinstance(content, dict) or not isinstance(content.get("steps"), list) or not 1 <= len(content["steps"]) <= 16:
        raise ValueError("没有可执行的已确认步骤。")
    values = [content.get("title", ""), content.get("precondition", "")]
    for pair in content["steps"]:
        if not isinstance(pair, dict) or not all(isinstance(pair.get(k), str) and pair[k].strip()
                                                 for k in ("action", "expected")):
            raise ValueError("每条用例步骤都需要原始操作与预期结果。")
        values.extend([pair["action"], pair["expected"]])
    for i, value in enumerate(values):
        if not isinstance(value, str) or len(value) > 2000:
            raise ValueError("用例内容无效。")
        if i < 2:
            value = re.sub(r"(?:无需|未|不需要|无须)登录|no login required|not logged in", "", value, flags=re.I)
        if _UNSAFE.search(value):
            raise ValueError("用例涉及不支持的前提、敏感字段或环境操作。")
        cycle_runner._check_input(value)


def _parts(text):
    literals = []

    def store(match):
        literals.append(match.group())
        return chr(0xE000 + len(literals) - 1)

    if re.search("[\ue000-\uf8ff]", text):
        raise ValueError("步骤包含无法解析的字符。")
    protected = re.sub(r"[^\S\n]+", " ", _QUOTE.sub(store, text))
    if re.search(r'''[“”‘’"'「」『』【】]''', protected):
        raise ValueError("请核对用例中的引号。")
    for part in _JOIN.split(protected):
        part = part.strip().removesuffix(".").strip()
        if part:
            yield re.sub("[\ue000-\uf8ff]", lambda m: literals[ord(m[0]) - 0xE000], part)


def _text(raw):
    raw = raw.strip()
    if _QUOTE.fullmatch(raw):
        return raw[1:-1]
    if _QUOTE.search(raw):
        raise ValueError("未能唯一识别操作目标或预期值。")
    return raw


def _name(raw):
    raw = re.sub(r"^(?:the\s+|页面上?的|名为)", "", raw.strip(), flags=re.I)
    raw = re.sub(r"""^(?:按钮|链接|输入框|字段|菜单)\s*(?=[“‘「『【"'])""", "", raw)
    raw = _CONTROL.sub("", raw).strip()
    return _text(raw)


def _op(action, selector="", value="", path=""):
    return dict(action=action, selector=selector, value=value, path=path)


def _action(text):
    if _ENTRY.fullmatch(text):
        raise ValueError("无法推断中途返回的页面路径。")
    if _NEGATIVE.search(_QUOTE.sub("", text)):
        raise ValueError("不能将否定说明当作操作。")
    if m := re.fullmatch(r"(?:打开|访问|进入|跳转到|open|visit|go to)\s*(.+)", text, re.I):
        if _QUOTE.fullmatch(m[1]) and _text(m[1]).startswith("/"):
            return _op("open", path=_text(m[1]))
    if m := re.fullmatch(r"(?:打开|访问|进入|跳转到|open|visit|go to)\s*([/].*)", text, re.I):
        return _op("open", path=m[1])
    if m := re.fullmatch(rf"(?:{_CLICK_BASIC}|{_CLICK_ALIASES})\s*(.+)", text, re.I):
        return _op("click", _name(m[1]))
    if text in {"保存", "提交", "查询", "搜索", "确定", "取消", "下一步", "重置"}:
        return _op("click", text)
    if m := re.fullmatch(r"(取消勾选|取消选中|勾选|选中|uncheck |check )\s*(.+)", text, re.I):
        return _op("uncheck" if m[1].lower().startswith(("取消", "un")) else "check", _name(m[2]))
    if m := re.fullmatch(r"(?:在|向|往|于)?(.+?)(?:中|里|内)?\s*(填写|填入|输入(?!框)|键入|选择|选取)\s*[:：]?\s*(.+)", text):
        return _op("select" if "选" in m[2] else "fill", _name(m[1]), _text(m[3]))
    if m := re.fullmatch(r"(填写|输入|选择|设置|将)\s*(.+?)\s*(?:设置为|修改为|为|[:：=])\s*(.+)", text):
        return _op("select" if m[1] == "选择" or "下拉" in m[2] else "fill", _name(m[2]), _text(m[3]))
    if m := re.fullmatch(r"(填写|输入|选择)\s*(.+?)\s*(" + _QUOTE.pattern + ")", text):
        return _op("select" if m[1] == "选择" else "fill", _name(m[2]), _text(m[3]))
    if m := re.fullmatch(r"(enter|type|select)\s+(.+?)\s+(?:in(?:to)?|from)\s+(.+)", text, re.I):
        return _op("select" if m[1].lower() == "select" else "fill", _name(m[3]), _text(m[2]))
    if m := re.fullmatch(r"(?:fill(?: in)?|set)\s+(.+?)\s+(?:with|to)\s+(.+)", text, re.I):
        return _op("fill", _name(m[1]), _text(m[2]))
    if m := re.fullmatch(r"(输入|填写|选择|enter |type |select )\s*(.+)", text, re.I):
        if _QUOTE.fullmatch(m[2]):
            return _op("select" if m[1].lower() in {"选择", "select "} else "fill", value=_text(m[2]))
    if m := re.fullmatch(r"(?:清空|clear )\s*(.+)", text, re.I):
        return _op("fill", _name(m[1]), "")
    raise ValueError("操作无法安全映射到单一页面动作。")


_STATES = {
    "unchecked": r"未勾选|未选中|取消勾选|取消选中|不应勾选|不应选中|unchecked|not checked",
    "checked": r"勾选|选中|已勾选|已选中|checked",
    "disabled": r"禁用|已禁用|未启用|不可用|不可点击|不应可用|不应启用|置灰|灰显|disabled|not enabled",
    "enabled": r"可用|启用|已启用|可点击|enabled",
    "hidden": r"不可见|不显示|不应显示|不应可见|不再显示|未显示|不存在|隐藏|消失|已隐藏|hidden|not visible",
    "visible": r"可见|存在|已显示|显示|visible|displayed",
}
_PAGE = re.compile(r"(?:(?:当前)?(?:页面|界面|网页|系统|屏幕|窗口)(?:上|中|内)?|(?:the )?(?:page|screen))?", re.I)


def _expect(text, previous):
    text = re.sub(r"^(?:应当|应该|应|预期|确认|验证|检查|expect (?:that )?)\s*", "", text, flags=re.I)
    if m := re.fullmatch(r"(?:(?:页面|地址|路径|URL|网址)?(?:应当|应该|应|成功)?(?:跳转至|跳转到|为|变为|进入)|"
                         r"(?:url|path) (?:is|equals))\s*(.+)", text, re.I):
        if _text(m[1]).startswith(("/", "#/")):
            return _op("expect_url", path=_text(m[1]))
    if m := re.fullmatch(r"(?:(?:页面|界面|系统)?(?:应当|应该|应)?(?:不再|未|不|不得|不应|不能|不可|禁止)"
                         r"(?:显示|出现|展示|包含|含)|(?:the )?(?:page|screen) (?:should|does|must) not "
                         r"(?:show|display|contain))\s*(.+)", text, re.I):
        return _op("expect_hidden", _name(m[1]))
    for state, pattern in _STATES.items():
        if m := re.fullmatch(r"(.+?)\s*(?:应当|应该|应|为|处于|变为|is |should be )?\s*(?:" + pattern + r")(?:状态)?",
                             text, re.I):
            subject = _QUOTE.sub("", m[1]).strip()
            if _NEGATIVE.search(subject) or subject.endswith(("不", "未", "无")):
                raise ValueError("无法识别控件的预期状态。")
            return _op("expect_" + state, _name(m[1]))
    if m := re.fullmatch(r"(.*?)\s*(?:应当|应该|应|should |must )?(?:的值为|值为|的内容为|内容为|中显示|里显示|显示为|显示|展示|出现|包含|提示|"
                         r"shows?|displays?|contains?|reads?|has value|has the value)\s*[:：]?\s*(.+)", text, re.I):
        raw, literal = m[1].strip(), m[2]
        if message := re.fullmatch(r"(?:(?:错误|成功|失败)?(?:信息|消息|提示|文案|文字)(?:信息)?[:：]?\s*)?("
                                   + _QUOTE.pattern + r")(?:提示|信息|文案)?", literal):
            literal = message[1]
        value = _text(literal)
        name = "" if _PAGE.fullmatch(raw) else _name(raw)
        if _NEGATIVE.search(_QUOTE.sub("", raw)) or raw.endswith(("不", "未", "无")):
            raise ValueError("不能将否定语义改为肯定断言。")
        if previous and previous["action"] in ("fill", "select") and (
                (name and previous["selector"] == name) or
                raw in {"输入框", "下拉框", "文本框", "字段", "控件"} or
                (not raw and value == previous["value"])):
            return _op("expect_value", previous["selector"], value)
        if "值为" in text or "has value" in text.lower() or re.search(r"输入框|下拉框|文本框|field|input", raw, re.I):
            return _op("expect_value", name, value)
        return _op("expect_text", name, value)
    if m := re.fullmatch(r"(.+?)(?:的值)?(?:为|是|等于| is | equals )\s*(.+)", text, re.I):
        raw, value = m[1], _text(m[2])
        return _op("expect_value" if previous and previous["selector"] == _name(raw)
                   and previous["action"] in ("fill", "select") else "expect_text", _name(raw), value)
    if _QUOTE.fullmatch(text):
        return _op("expect_text", value=_text(text))
    raise ValueError("预期结果缺少可核对的页面事实。")


# The optional model may interpret unfamiliar phrasing, but it must point to
# actual source literals. No extra action, path or assertion can be invented.
_HINTS = {
    "click": _CLICK_ALIASES + r"|(?:^|(?<=请))触发",
    "fill": r"录入|写入|键入|填上|\b(?:write|populate)\b",
    "select": r"挑选|选取|\b(?:choose|pick)\b",
    "check": r"打勾|勾上|\btick\b",
    "uncheck": r"去掉勾|去勾|\buntick\b",
    "expect_text": r"呈现|文案|提示语|显示出|看见|可看到|读到|看到|message|reads|should see",
    "expect_visible": r"可看到|看见|看到|可找到|找得到|can see",
    "expect_value": r"填入了|保存为|填写内容|回填|value of",
}
# The final source check covers both deterministic syntax and the same
# limited vocabulary accepted when grounding a model-assisted operation.
ACTION_VERBS = {
    "open": r"访问|打开|进入|跳转到|\b(?:go to|visit|open)\b",
    "click": _CLICK_BASIC + "|" + _HINTS["click"],
    "check": r"勾选|选中|\bcheck\b|" + _HINTS["check"],
    "uncheck": r"取消勾选|取消选中|\buncheck\b|" + _HINTS["uncheck"],
    "fill": r"填写|填入|输入(?!框)|设置|\b(?:enter|type|fill(?: in)?|set)\b|" + _HINTS["fill"],
    "select": r"选择|\bselect\b|" + _HINTS["select"],
}
_GENERIC = re.compile(r"符合预期|^业务正常$|^正常$|^(?:一切)?正常运行$|全部通过|as expected", re.I)


def _grounded(part, proposed, expected):
    action = proposed["action"]
    hint = _HINTS.get(action)
    pending = _QUOTE.sub("", part)
    if (not hint or not re.search(hint, pending, re.I)
            or expected != action.startswith("expect_")
            or _NEGATIVE.search(pending) or _GENERIC.search(pending)):
        raise ValueError("模型解释缺少可核对的用例依据。")
    words = [s for s in (proposed["selector"], proposed["value"]) if s]
    literals = [match.group()[1:-1] for match in _QUOTE.finditer(part)]
    if (not words or any(s not in part for s in words)
            or not literals or any(s not in words for s in literals)
            or (action in {"fill", "select", "expect_value", "expect_text"} and proposed["value"] not in literals)
            or (action in {"click", "check", "uncheck", "expect_visible"} and proposed["selector"] not in literals)):
        raise ValueError("操作目标或测试数据未能与原文逐项对应。")
    return proposed


def _step(source, op):
    action, name, value, path = (op[k] for k in ("action", "selector", "value", "path"))
    from . import cycle_business
    controls = name + (value.replace("\n", "") if action == "send" else value)
    if (action not in _ACTIONS | _ASSERTIONS | cycle_business.ACTIONS | cycle_business.ASSERTIONS
            or len(name) > 300 or len(value) > 500
            or any(ord(c) < 32 for c in controls) or _UNSAFE.search(name + " " + value)):
        raise ValueError("步骤超出支持的能力或长度限制。")
    if action in {"open", "expect_url"}:
        if name or value or (action == "expect_url" and "?" in path):
            raise ValueError("页面路径步骤配置无效。")
        route, sep, fragment = path.partition("#")
        cycle_runner.validate_path(route)
        if sep:
            cycle_runner.validate_path(fragment)
    elif (path or (not name.strip() and action not in {"expect_text", "fill", "select", "expect_value",
                                                         "upload", "send", "expect_reply", "expect_download"})
          or (action not in {"fill", "select", "expect_value", "expect_text", "capture", "upload", "download",
                             "send", "press", "drag", "expect_reply", "expect_title", "expect_length",
                             "expect_download"} and value)
          or (action in {"select", "expect_text", "send", "upload", "press", "drag", "expect_title",
                          "expect_length"} and not value.strip())
          or re.search(r">>|^(?:css=|xpath=|//)|[<>]", name, re.I)):
        raise ValueError("缺少明确的控件名称或预期值。")
    return dict(method="UI", **op, source_step=source, auto=True)


def _proposal(item):
    if (not isinstance(item, dict)
            or item.keys() - STEP_FIELDS
            or type(item.get("source_step")) is not int or item.get("method", "UI") != "UI"
            or item.get("auto", True) is not True or not isinstance(item.get("action"), str)
            or not all(isinstance(item.get(k, ""), str) for k in ("selector", "value", "path"))):
        raise ValueError("模型步骤格式无效。")
    return _op(item["action"], item.get("selector", ""), item.get("value", ""), item.get("path", ""))


def _compile(content, entry_path, suggestions):
    ensure_safe(content)
    # The entry belongs to the operator, never to a proposal. Keep the SPA route intact.
    start, _, fragment = entry_path.partition("#")
    cycle_runner.validate_path(start)
    if fragment:
        cycle_runner.validate_path(fragment)
    result = [dict(method="UI", **_op("open", path=entry_path), source_step=0, auto=True)]
    from . import cycle_business
    if len(content["steps"]) > 1 and any(cycle_business.requires_fresh(row["action"]) for row in content["steps"]):
        raise ValueError("新会话只在用例开始时准备一次，请将独立首问拆分为不同用例。")
    position = 0

    def proposal(index):
        nonlocal position
        if suggestions is None:
            return None
        if position == len(suggestions):
            raise ValueError("模型步骤未完整覆盖用例。")
        candidate = suggestions[position]
        proposed = _proposal(candidate)
        if candidate["source_step"] != index:
            raise ValueError("模型步骤必须按对应的原始步骤顺序执行。")
        position += 1
        return proposed

    def append(index, op, proposed):
        if not op or (proposed and proposed != op):
            raise ValueError("动作或预期结果与用例原文不一致。")
        if op["action"] == "expect_url" and op["path"].startswith("#/"):
            # Resolve a hash-only expectation relative to the authorized app.
            op["path"] = start.partition("?")[0] + op["path"]
        result.append(_step(index, op))
        if len(result) > 48:
            raise ValueError("拆分后的浏览器测试步骤超过 48 步。")

    for index, row in enumerate(content["steps"], 1):
        if ops := cycle_business.compile_step(row):
            for op in ops:
                append(index, op, proposal(index))
            continue
        previous = None
        for expected, text in ((False, row["action"]), (True, row["expected"])):
            parts = list(_parts(text))
            if not parts:
                raise ValueError("用例缺少可识别的操作或预期。")
            for offset, part in enumerate(parts):
                part = re.sub(r"^(?:再|接着|随后|请|please )\s*", "", part, flags=re.I)
                if not expected and index == 1 and offset == 0 and _ENTRY.fullmatch(part):
                    continue
                proposed = proposal(index)
                try:
                    op = _expect(part, previous) if expected else _action(part)
                except ValueError:
                    if proposed is None:
                        raise
                    op = _grounded(part, proposed, expected)
                append(index, op, proposed)
                if not expected:
                    previous = op
    if suggestions is not None and position != len(suggestions):
        raise ValueError("模型步骤超出已确认用例。")
    return result


def plan(content: dict, entry_path: str) -> list[dict]:
    return _compile(content, entry_path, None)


def validate(content: dict, entry_path: str, steps: list[dict]) -> list[dict]:
    """Validate a proposed sequence without its implicit entry navigation."""
    if not isinstance(steps, list) or not 1 <= len(steps) < 48:
        raise ValueError("请提供 1 至 47 个有用例依据的步骤。")
    return _compile(content, entry_path, steps)
