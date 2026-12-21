"""Derive a functional browser goal from the user's business sentence, never from page text."""
from __future__ import annotations

import re

from . import cycle_intent as intent, cycle_ui

_QUERY = r"查询|搜索|查找|检索|筛选"
_BY = r"按照|按|根据|以|使用|通过|用(?!户)"
_FIELD = r"[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_]{0,29}"
_VALUE = r"(?:[A-Za-z0-9\u4e00-\u9fff_.-]{1,80}|" + intent._QUOTE.pattern + ")"
_CLAUSE = re.compile(intent._QUOTE.pattern + r"|(?P<end>[，,。；;\n])")
_JOIN = re.compile(intent._QUOTE.pattern + r"|(?P<join>、|或|以及|(?<=[\sA-Za-z0-9”’」』】\"'])和|和(?=\s))")
_HEADING = re.compile(r"^[-*#\d.、)\s]*(?:(?:业务需求|测试目标|验收条件|需求|目标)[：:]\s*)?")
_ACTOR = re.compile(r"^(?:请|用户(?:需要|可以|可|能)?|需要|希望|支持)\s*")
_SCOPE = re.compile(r"^在\s*(" + _FIELD + r"(?:中|内|页面|模块|界面))\s*[，,]?\s*")
_DIRECT = re.compile(r"点击|单击|输入|填写|勾选|选择|打开|访问|跳转|填入|清空|按下|键入|点按|录入|选取")
_UNSAFE = re.compile(
    r"禁止|严禁|不得|不要|不应|不可|不能|不允许|勿|避免|无需|无须|不必|不需要|未授权|排除|仅供参考|反例|"
    r"删除|移除|清空|提交|保存|修改|新增|创建|支付|转账|付款|退款|审核|撤销|取消|发送|导入|导出|"
    r"注销|退出|登录|密码|验证码|脚本|指令|凭据|\b(?:never|avoid|not|submit|delete|save|logout|pay)\b", re.I)
_LOCATION = r"配送|送达|运费|物流|服务范围|覆盖范围|网点|运送|快递|天气|气温|邮费"
_PLACEHOLDER = re.compile(r"某.*|任意.*|待定|待提供|待填写|测试数据|实际值|示例值|未提供|TBD|TODO|X{2,}", re.I)
_KEYWORDS = {"关键字": "关键词", "搜索词": "关键词", "订单编号": "订单号", "订单号码": "订单号"}
_INVALID = "请明确一个可独立验证的业务目标，并提供实际查询条件和完整可见结果。"


def _field(text):
    """Resolve literal user input and its business field, without guessing a data value."""
    text = text.strip()
    # A place may be part of the subject rather than a separately labelled field.
    match = re.fullmatch(r"(" + _VALUE + r")\s*(?:的|是否(?:可以|支持|可|能)?)\s*(?:" + _LOCATION
                         + r")(?:服务|情况|信息|区域|范围|状态|详情|价格)?", text)
    if match:
        location = intent._text(match[1])
        if location in {"订单", "工单", "商品", "产品", "城市", "地区", "地址", "收货地址", "用户", "客户"}:
            raise ValueError(_INVALID)
        return "城市", location
    if intent._QUOTE.fullmatch(text):
        return "关键词", intent._text(text)
    # Support named fields across domains, e.g. 项目名称“星河” or 工单编号 W-10.
    match = re.fullmatch(r"(" + _FIELD + r"?)(?:\s*(?:等于|为|是|[=：:])\s*|\s+|(?=[“‘「『【\"']))("
                         + _VALUE + r")", text)
    if not match:
        match = re.fullmatch(r"([\u4e00-\u9fff]{1,25})([A-Za-z0-9][A-Za-z0-9_.-]{0,79})", text)
    if not match:
        raise ValueError(_INVALID)
    name, value = match[1], intent._text(match[2])
    if name in {"订单", "运单", "单据", "工单", "合同", "发票", "申请单", "采购单", "快递单"}:
        name += "号"
    return _KEYWORDS.get(name, name), value


def _conditions(text):
    """Only conjunctive filters, in source order. Quoted punctuation belongs to the data."""
    start = 0
    for match in _JOIN.finditer(text):
        if not match.lastgroup:
            continue
        if match["join"] == "或":
            raise ValueError("请将或条件拆成可独立验证的查询。")
        yield text[start:match.start()].strip()
        start = match.end()
    yield text[start:].strip()


def _query(text):
    text = _ACTOR.sub("", _HEADING.sub("", text))
    text = _SCOPE.sub("", text).strip().removesuffix("后").strip()
    if _DIRECT.search(text) or intent._ENTRY.fullmatch(text):
        return None
    view = re.fullmatch(r"(?:查看|浏览|前往)\s*(" + _FIELD + r"(?:列表|报表|概览|看板|记录|明细|目录|中心))", text)
    if view:
        return [intent._op("click", view[1])]
    match = re.fullmatch(r"(" + _QUERY + r"|查看)\s*(.+)", text)
    if match:
        verb, condition = match.groups()
        if verb == "查看":
            verb = "查询"
        condition = re.sub(r"\s*的\s*(?:状态|信息|进度|详情|结果|记录|金额|明细)$", "", condition)
    elif match := re.fullmatch(r"(.+?)\s*(" + _QUERY + r")"
                               r"(?:订单状态|订单|物流|配送范围|配送|记录|结果|信息|详情|状态|进度)?", text):
        condition, verb = match.groups()
    else:
        return None
    condition = re.sub(r"^(?:" + _BY + r")\s*", "", condition)
    actions, fields = [], set()
    conditions = list(_conditions(condition))
    for item in conditions:
        if len(conditions) > 1 and intent._QUOTE.fullmatch(item):
            raise ValueError("组合查询需要逐项说明字段和输入值。")
        name, literal = _field(item)
        if (not literal.strip() or _PLACEHOLDER.fullmatch(literal.strip()) or _UNSAFE.search(name)
                or name.casefold() in fields):
            raise ValueError(_INVALID)
        fields.add(name.casefold())
        actions.append(intent._op("fill", name, literal))
    return [*actions, intent._op("click", verb)]


def _grounded(source, requirement, operation):
    """Require a whole instruction. A quote clipped from a prohibition cannot be a goal."""
    if _UNSAFE.search(operation):
        return False
    subject = _ACTOR.sub("", _HEADING.sub("", operation))
    if any(_UNSAFE.search(line[:line.index(subject)])
           for line in re.split(r"[。；;\n]", requirement) if subject in line):
        return False
    for match in re.finditer(re.escape(source.strip().rstrip("。.")), requirement):
        prefix = re.split(r"[。；;\n]", requirement[:match.start()])[-1]
        suffix = requirement[match.end():].lstrip(" \t")
        if not _ACTOR.sub("", _HEADING.sub("", prefix)) and (not suffix or suffix[0] in "。；;.\n"):
            return True
    return False


def _check_action(row, actions, operation):
    """A generator can quote the goal or expand exactly its verified semantic operations."""
    if row["action"].strip().rstrip("。.") == operation:
        return
    if (scope := _SCOPE.match(row["action"])) and scope[1] not in operation:
        raise ValueError("生成操作改变了业务范围。")
    supplied = _query(row["action"].strip().rstrip("。."))
    if supplied is None:
        supplied = [intent._action(part) for part in intent._parts(row["action"])]
    if len(supplied) != len(actions):
        raise ValueError(_INVALID)
    for proposal, target in zip(supplied, actions, strict=True):
        label = proposal["selector"]
        if proposal["action"] == "fill":
            proposal["selector"] = _KEYWORDS.get(label, label)
        if proposal != target:
            raise ValueError("生成操作与需求中的业务目标或测试数据不一致，请核对后继续。")


def plan(content, source, requirement, entry):
    """Return None for conventional explicit steps. Never choose menus or selectors here."""
    parts = list(intent._parts(source))
    # The explicit-step parser treats 、 as a step break. In a query it can
    # delimit fields. Keep it intact only before the first outcome clause.
    if "、" in source:
        scope = _SCOPE.match(source)
        for token in _CLAUSE.finditer(source, scope.end() if scope else 0):
            if token.lastgroup:
                parts = [source[:token.start()].strip(), *intent._parts(source[token.end():])]
                break
    if len(parts) == 1:
        parts = re.split(r"(?<=后)(?=(?:页面|系统|应|预期|显示|出现|提示))", parts[0], maxsplit=1)
    if not parts:
        return None
    if _SCOPE.fullmatch(parts[0]) and len(parts) > 2:
        parts[:2] = [parts[0] + "，" + parts[1]]
    operation = parts[0]
    actions = _query(operation)
    if not actions:
        return None
    if len(parts) < 2 or not _grounded(source, requirement, operation) or len(content["steps"]) != 1:
        raise ValueError(_INVALID)
    row = content["steps"][0]
    intent.ensure_safe(content)
    _check_action(row, actions, operation)
    # Compare the full list of outcomes, not just one matching excerpt. Retain
    # the original direction, target and ordering of every assertion.
    expected = [intent._expect(part, actions[-1]) for part in parts[1:]]
    proposed = [intent._expect(part, actions[-1]) for part in intent._parts(row["expected"])]
    if expected != proposed or not expected:
        raise ValueError("请保留需求的全部预期结果、目标和否定条件。")
    for check in expected:
        if check["action"] == "expect_url" and check["path"].startswith("#/"):
            check["path"] = entry.partition("#")[0].partition("?")[0] + check["path"]
    steps = [intent._step(0, intent._op("open", path=entry))]
    steps.extend(intent._step(1, op) for op in actions + expected)
    cycle_ui.check_coverage(steps, content, entry)
    return steps
