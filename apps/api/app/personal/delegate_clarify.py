"""Separate execution settings and provably answered questions from business decisions."""
from __future__ import annotations

import re
import unicodedata

from . import delegate_http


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


def pending(d, questions, brief, node):
    """Never guess an expected result, dismiss a mixed question, or grant a permission."""
    if not d.get("p6") or not questions or not d["criteria"]:
        return questions
    decisions = []
    remaining = {}
    for question in questions:
        text = _template(question)
        if (_REPORT.fullmatch(text) and re.search("格式|模板|样式|排版|字段名|字段命名", text)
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
    answered = {key(q) for turn in d.get("clarifications", []) for q in turn["questions"]}
    if any(key(q) in answered for q in questions):
        return "已核对之前的回答，仍无法确定以下规则。请直接写出完整的操作、数据和预期，避免重复提交相同回答。"
    return "以下信息会影响执行或结果判定，补充后将继续核对。"
