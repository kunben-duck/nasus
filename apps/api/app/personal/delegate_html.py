"""A closed, locally verifiable contract for one anonymous HTML availability check."""
from __future__ import annotations

import re

from . import cycle_intent, cycle_runner, delegate_http

# No model-selected targets or assertions. Both the operation and the observable
# result must be stated together, outside of examples and negations.
_REQUEST = re.compile(
    r"(?:(?:仅|只)?(?:请求|访问|发起)?(?:一次)?\s*GET\s+(?P<path>/[a-z0-9_./-]*)"
    r"|(?:仅|只)?对(?:本机)?根路径\s*/\s*(?:发起|发送)(?:一次)?\s*GET(?:\s*请求)?)"
    r"[\s,，]*(?P<expected>(?:预期|期望|应|应当)?\s*(?:返回|响应)?\s*(?:HTTP\s*(?:状态码\s*)?|状态码\s*)(?:为|是|[:：=])?\s*200"
    r"[\s,，]*(?:(?:并且|且|并|和)\s*)?(?:返回|响应|响应体为|响应为|为)?\s*"
    r"(?:HTML(?:\s*(?:页面|文档))?|(?:响应\s*)?Content-Type\s*(?:为|包含|=|:|：)\s*text/html"
    r"[\s,，]*(?:且|并)?\s*(?:响应体|正文)\s*(?:包含|含有)\s*<html))(?=$|[\s，,；;。])", re.I)
_TITLE = re.compile(
    r"^(?:请|帮我)?(?:全程测试|测试|检查|验证)?(?:本机|本地)?\s*(?:[a-z0-9_-]+[ ]*)?"
    r"(?:首页|主页|页面|网站|网页|服务)?的?(?:只读)?(?:可用性|连通性)(?:测试|检查)?\s*[:：]\s*", re.I)

# Supplemental clauses must describe the fixed transport, assertion, or
# evidence policy. An unrecognized clause (even after a valid GET) disqualifies
# the local shortcut. Never silently drop a second operation or assertion.
_POLICY = re.compile(
    r"只读|(?:不|禁止|无需)(?:登录|写入(?:被测服务)?|重试|访问其他(?:路径|主机|路径或主机)|"
    r"自动跟随重定向|跟随重定向|再请求其他URL)|其他路径、主机及写操作均排除|不登录或写入|"
    r"仅记录结果|(?:请)?(?:按(?:这些规则|以上规则|已有信息|原需求))?(?:直接)?(?:继续|执行|开始测试)|"
    r"(?:预期)?(?:HTTP|状态码(?:为)?)200|"
    r"(?:响应)?Content-Type(?:的媒体类型)?(?:按大小写不敏感匹配|包含|为|=)text/html|允许charset等参数|"
    r"(?:响应体|正文)(?:大小写不敏感地?)?包含(?:<html(?:即合格)?|HTML文档标记[（(]如<html[）)])|"
    r"允许标签属性|不要求DOCTYPE|HTML标记在完整响应体中检查|"
    r"3xx(?:不通过|不跟随)|记为不通过并记录状态码及可用的Content-Type|"
    r"(?:连接拒绝、超时或请求失败|超时|解码失败)记为?未通过|并记录错误|"
    r"状态200但Content-Type或HTML标记不符合时记为?未通过|"
    r"超时(?:时间)?(?:设为|为|[:=：])?5(?:秒|s)|按声明的charset解码|未声明则用UTF-?8|"
    r"解码失败记录声明的charset[（(]无声明记为UTF-?8[）)]和错误类型|不记录原始字节|"
    r"(?:在本次测试报告中)?记录(?:状态码、|实际)Content-Type和短(?:响应)?片段(?:即可)?|"
    r"(?:从解码后的响应体开头截取|响应片段)最多200个?字符(?:用于报告)?", re.I)


def example(rule):
    """Parse one affirmative request clause, preserving its literal expectation."""
    match = _REQUEST.fullmatch(rule.strip(" \t。；;."))
    if not match:
        return None
    path = match["path"] or "/"
    if delegate_http._RISK.search(path):
        return None
    try:
        cycle_runner.validate_path(path)
    except ValueError:
        return None
    return dict(action="GET " + path, expected=match["expected"])


def _supported(clause, origin, path):
    clause = re.sub(r"^\s*\d+[.、)）]\s*", "", clause.strip())
    if not clause:
        return True
    if re.fullmatch(r"(?:基址|地址)(?:为|[:：])\s*" + re.escape(origin) + r"/?", clause):
        return True
    if re.fullmatch(r"使用\s*" + re.escape(origin.split(":")[0]), clause, re.I):
        return True
    if re.fullmatch(r"(?:仍)?(?:仅|只)(?:请求)?一次\s*(?i:GET)(?:\s+(?:" + re.escape(origin) + r")?"
                    + re.escape(path) + ")?", clause):
        return True
    if path == "/" and re.fullmatch(r"(?:仍)?(?:仅|只)对(?:本机)?根路径\s*/?\s*发起(?:一次)?\s*GET", clause, re.I):
        return True
    return bool(_POLICY.fullmatch(re.sub(r"\s+", "", clause)))


def probe(cycle):
    d = cycle["delegation"]
    if (not d.get("p6") or cycle.get("login_required") or cycle.get("build_path")
            or cycle.get("auto_regress") or not cycle.get("authorized") or not cycle.get("browser_authorized")):
        return None
    brief = "\n".join([d["requirement"], *d["answers"]])
    origin = cycle["origin"]
    if re.search("本机|本地", brief) and not re.match(r"^https?://127\.0\.0\.1:", origin):
        return None
    text = _TITLE.sub("", brief.strip()).strip()
    match = _REQUEST.match(text)
    if not match:
        return None
    source = match[0]
    step = example(source)
    if not step or len(source) > 2000:
        return None
    path = step["action"][4:]
    if cycle["entry_path"] != path:
        return None
    for sentence in re.split(r"[。；;\n]", text[match.end():]):
        redirect = re.match(r"\s*(?:\d+[.、)）]\s*)?3xx", sentence, re.I)
        for clause in re.split(r"[,，]|、(?=不)", sentence):
            if redirect and clause.strip() == "不必检查响应体":
                continue
            if not _supported(clause, origin, path):
                return None
    title = "页面可用性 · " + step["action"][:120]
    return dict(point=title, source=source, content=dict(title=title, precondition="", steps=[step]))


def incompatible(cycle):
    """A recognized HTML contract must not silently degrade into JSON or a browser visit."""
    d = cycle["delegation"]
    if not d.get("p6"):
        return ""
    text = _TITLE.sub("", d["requirement"].strip()).strip()
    match = _REQUEST.match(text)
    if not match:
        return ""
    if cycle.get("login_required") or cycle.get("build_path") or cycle.get("auto_regress"):
        return "单次 HTML 可用性检查不能使用登录窗口、构建探测或自动回归。请关闭这些选项后重新发起。"
    if cycle["entry_path"] != (match["path"] or "/"):
        return "GET 的路径与授权入口不一致。请核对目标路径后重新发起。"
    if delegate_http._RISK.search(match["path"] or "/"):
        return "该路径涉及登录或其他敏感操作，不支持单次匿名 HTML 可用性检查。未发送请求。"
    if "本机" in text or "本地" in text:
        if not re.match(r"^https?://127\.0\.0\.1:", cycle["origin"]):
            return "需求指定本机服务，请在新周期中选择对应的本机入口。"
    return ("当前 HTML 可用性检查仅支持一次匿名 GET，要求 HTTP 200、text/html 和正文 HTML 标记。"
            "请核对附加条件和授权入口，拆分其他操作或断言后重新发起。")


def plan(cycle, row):
    """Re-derive the entire operation at admission and again at the report gate."""
    expected = probe(cycle)
    if not expected or row["source"] != expected["source"] or row["content"] != expected["content"]:
        raise ValueError("页面可用性请求或预期与原文不一致。")
    cycle_intent.ensure_safe(row["content"])
    return [cycle_runner.Step(method="GET", path=cycle["entry_path"], status=200, html=True).model_dump()]
