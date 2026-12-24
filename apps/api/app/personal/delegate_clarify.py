"""Separate execution settings and provably answered questions from business decisions."""
from __future__ import annotations

import re
import unicodedata

from . import cycle_intent, delegate_coverage, delegate_http


def key(text):
    # Preserve identifiers and punctuation inside the question, e.g. SKU vs sku.
    return text.strip().rstrip("。？！?!").strip()


def _template(text):
    return re.sub(r"[\s。？！?!，,、]+", "", unicodedata.normalize("NFKC", text).casefold())


_REPORT = re.compile(
    r"(?:请|请问)?(?:确认|提供|指定|明确|说明)?(?:本次|本轮)?(?:测试|执行|测试结果)?报告(?:的)?"
    r"(?:(?:需要|是否|有无|有没有|有|要求|规定|使用|采用|指定|提供|固定|特定|什么|哪种|何种|哪些|以|按|为|是|用|"
    r"文件|输出|记录|提交|保存|生成|展示|的|或|和|格式|样式|模板|排版|字段名|字段命名|/|吗|呢|如何|怎样|确认)++)")
_ENTRY = re.compile(
    r"(?:请|请问)?(?:提供|确认|填写|给出|指定|补充|明确)?(?:本次|本轮)?(?:授权的|被测|目标)?"
    r"(?:系统|接口|应用|站点|项目|网站|服务|测试环境|测试)?(?:的)?(?:入口地址|入口网址|入口url|基址|基础地址|"
    r"baseurl|环境地址|测试地址|站点地址)(?:是|为)?(?:什么|多少|哪个|哪里|是否已配置)?")
_FIELD = re.compile(r"(?:请|请问)?(?:确认|明确|提供)?(?:返回|响应)(?:的)?字段(?:名|名称)?(?:是|为)?(?:什么|哪个)?")
_STATUS = re.compile(r"(?:请|请问)?(?:确认|明确|提供)?(?:预期|返回|响应)?(?:http)?状态码(?:是|为)?(?:什么|多少)?")


def _confirmed_read(d, question):
    """A previous answer must describe exactly the single original GET, not just say yes."""
    if not (_FIELD.fullmatch(question) or _STATUS.fullmatch(question)):
        return False
    source = d["requirement"].strip()
    if len(d["criteria"]) != 1 or d["criteria"][0].strip(" 。") != source.strip(" 。"):
        return False
    content = delegate_http.explicit_read(source, source, "核对原始只读请求")
    if not content:
        return False
    [step] = delegate_http.plan(content, source, requirement=source)
    value = step["field"] if _FIELD.fullmatch(question) else str(step["status"])
    if not value:
        return False
    # Field names are case sensitive. Reject composite or ambiguous replies.
    label = r"(?:返回|响应)字段(?:名|名称)?" if _FIELD.fullmatch(question) else r"(?:预期|返回|响应)?(?:HTTP)?状态码"
    answer = re.compile(r"(?:" + label + r"\s*(?:是|为|[:：=])?\s*)?" + re.escape(value) + r"[。.]?")
    turns = d.get("clarifications", [])
    if not turns or question not in map(_template, turns[-1]["questions"]) or not answer.fullmatch(turns[-1]["answer"]):
        return False
    # A contradictory answer anywhere in the brief needs explicit resolution.
    return all(answer.fullmatch(value) or key(value) in {"是", "好的", "确认", "继续"} for value in d["answers"])


def navigation_questions(cycle, rows, questions):
    """Resolve only questions about the start and text scope of complete, independent links."""
    d = cycle["delegation"]
    rules = delegate_coverage.explicit_navigation(cycle)
    if (not rules or rules != d["criteria"] or len(rows) != len(rules)
            or any(row["source"] != rule or row["content"]["precondition"].strip()
                   or row["content"]["steps"] != [delegate_coverage.ui_step(rule, min_actions=1)]
                   for row, rule in zip(rows, rules))):
        return questions
    links = {}
    for rule in rules:
        literals = cycle_intent._QUOTE.findall(rule)
        if len(literals) == 2:
            links[literals[0][1:-1]] = literals[1][1:-1]

    def answered(question):
        # Allow introductory restatements, but no unmentioned literals, permissions,
        # data, exceptions or mixed questions. Unknown wording stays with the user.
        quoted = {s[1:-1] for s in cycle_intent._QUOTE.findall(question)}
        if not (quoted & links.keys() and quoted <= (
                links.keys() | set(links.values()) | {"点击链接→页面显示文本"})):
            return False
        text = cycle_intent._QUOTE.sub("", question)
        if not re.search(r"哪个页面|哪个位置|何处|哪里|所在页面|入口页|标题|区域|显示什么|显示的文本", text):
            return False
        return not re.sub(
            r"需求|包含|并列|链接|用例|场景|依赖|实现|缺少|可执行|前置|状态|明确|观察|目标|"
            r"用户|补充|请|确认|说明|指出|提供|出现|点击|页面|所在|位置|显示|实际|预期|"
            r"标题|区域|其他|文案|文本|文字|哪里|何处|哪个|什么|还是|是否|未|需|但|也|与|及|"
            r"的|在|上|中|之后|后|应|该|它|是|吗|为|或|条|第|[一二三四五六七八九十0-9\s，,。；;：:（()）？?、]", "", text)

    return [q for q in questions if not answered(q)]


def pending(d, questions, brief, node):
    """Never guess an expected result, dismiss a mixed question, or grant a permission."""
    if not d.get("p6") or not questions:
        return questions
    from .delegate_strategy import technical
    decisions = []
    remaining = {}
    for question in questions:
        text = _template(question)
        if technical(question):
            decisions.append("测试操作和执行步骤由 nasus 设计，继续核对原文和覆盖。")
        elif not d["criteria"]:
            remaining.setdefault(key(question), question)
        elif (_REPORT.fullmatch(text) and re.search("格式|模板|样式|排版|字段名|字段命名", text)
                and not re.search("报告|报表|模板|report", brief, re.I)):
            decisions.append("使用本机测试报告的默认格式")
        elif _ENTRY.fullmatch(text) and not re.search(r"基址|环境地址|入口地址|https?://", brief, re.I):
            decisions.append("沿用已授权的测试入口")
        elif _confirmed_read(d, text):
            decisions.append("已根据补充回答核对原文中的请求和断言")
        else:
            remaining.setdefault(key(question), question)
    for decision in dict.fromkeys(decisions):
        if decision not in d["repairs"]:
            d["repairs"].append(decision)
            node.output(decision)
    return list(remaining.values())


def reason(d, questions):
    if d.get("deferred_questions"):
        return "已完成两轮澄清，仍有待核对规则，暂时无法分离可独立执行的场景。已有决定保留，可按需补充。"
    if d.get("pending_decisions") and any(r.get("replies") for r in d.get("clarifications", [])):
        return "已保留逐题回答，仅列出仍影响执行或判断的业务信息和冲突。"
    if d.get("clarifications"):
        return "已保留之前的回答，请只补充仍未确定的业务规则。"
    return "以下信息会影响执行或结果判定，补充后将继续核对。"
