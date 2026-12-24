"""Independent checks on the frozen brief and original case steps. No model calls."""
from __future__ import annotations

import re

from . import case_quality, cycle_business, cycle_intent, delegate_html, delegate_http


# Split only between sentences. A path can contain '?', a JSON number a
# decimal point, and a quoted message can contain any sentence punctuation.
_BREAK = re.compile(cycle_intent._QUOTE.pattern + r"|[。；;！？!]|[.?](?=\s|$)")
_BULLET = re.compile(r"^\s*(?:[-*#]+\s*|(?:\d+[、)）]|\d+\.(?!\d))\s*)?(?:验收条件\s*\d*\s*[:：]\s*)?")
_END = " \t\n。；;！？!?."
_CONTEXT = re.compile(
    r"^(?:需求背景|背景|目的|前提|前置条件|上下文|示例|举例|例如|备注|测试环境|环境说明|范围外|范围说明|排除项|"
    r"background|context|example|preconditions?)\s*[:：]|"
    r"^(?:本次|本轮|此次)?(?:只检查|仅检查|只测试|仅测试|不涉及|不考虑|不测试|不检查|无需测试|排除|忽略|"
    r"返回字段(?:为|是)|字段名(?:为|是))|"
    r"^(?:不要|禁止|请勿|不得|无需|不允许|不应)\s*(?:执行|调用|请求|发送|访问|点击|操作|GET|POST|PUT|PATCH|DELETE)|"
    r"^(?:do not (?:call|send|click)|out of scope|skip)\b", re.I)
_OUTCOME = re.compile(
    r"显示|展示|出现|提示|可见|隐藏|消失|可用|启用|禁用|置灰|灰显|已勾选|未勾选|可点击|"
    r"跳转|(?:路径|地址|URL|网址|内容|值)为|包含|不存在|保持|拒绝|不保存|未保存|不写入|不能超过|不得超过|"
    r"发生变(?:化|更)|发生改变|(?:标题|长度|字数)(?:不超过|不大于|上限)|"
    r"回复(?:应?包含|非空|不为空)|收到回复|下载(?:到|文件|成功|□)|"
    r"返回(?:状态码|错误|成功|结果|数据|□)|HTTP\s*[2-5]\d\d\b|"
    r"\b(?:shows?|displays?|appears?|visible|hidden|disabled|enabled|returns?|responds?|must|should)\b", re.I)
_REQUEST = re.compile(r"(?<![a-z])(?:GET|POST|PUT|PATCH|DELETE)\s+/", re.I)
_CONTEXT_HEADING = re.compile(
    r"(?:需求背景|背景|前提|前置条件|上下文|示例|测试环境|范围外|排除项|禁止以下操作|"
    r"background|context|examples?|preconditions?)\s*[:：]?", re.I)


def evidence_text(text):
    """Keep line boundaries so an excerpt cannot be assembled across an excluded section."""
    context = False
    lines = []
    for line in text.splitlines(keepends=True):
        if (not line.strip() or line.lstrip().startswith("#") or line.rstrip().endswith((":", "："))
                or re.match(r"\s*(?:需求|验收|功能|场景|补充|预期|Given\b|When\b|Then\b)", line, re.I)):
            context = False
        plain = _BULLET.sub("", line)
        if _CONTEXT_HEADING.fullmatch(plain.strip()):
            context = True
        if context or re.match(r"(?:示例|举例|例如|背景|范围外|排除项|examples?|background)\s*[:：]", plain, re.I):
            lines.append("\n")
        else:
            lines.append(line)
    return "".join(lines)


def _clauses(text):
    for original in evidence_text(text).splitlines():
        line = _BULLET.sub("", original)
        start = 0
        for match in _BREAK.finditer(line):
            if len(match[0]) > 1:  # Quoted literal.
                continue
            yield line[start:match.end()].strip().rstrip("；;")
            start = match.end()
        if line[start:].strip():
            yield line[start:].strip()


def _observable(clause):
    if _CONTEXT.search(clause) or clause.endswith(("？", "?")):
        return False
    plain = cycle_intent._QUOTE.sub("□", clause)
    return bool(_OUTCOME.search(plain) or cycle_business.NONEMPTY_REPLY.search(plain)
                or (_REQUEST.search(plain) and re.search(r"返回|响应|\b[2-5]\d\d\b", plain)))


def ui_step(rule, *, min_actions=2):
    """Parse a single ordered group. All actions must precede all assertions, even across quotes."""
    text = rule.strip(_END)
    if (len(text) > 2000 or _REQUEST.search(text) or not _observable(text)
            or evidence_text(text) != text or any(_CONTEXT.search(c) for c in _clauses(text))):
        return None
    try:
        parts = list(cycle_intent._parts(text))
        first = next((i for i, part in enumerate(parts) if _observable(part)), None)
        if first is None or first < min_actions or not all(_observable(p) for p in parts[first:]):
            return None
        # Preserve the literal expectation, including punctuation in quoted values.
        at = text.rfind(parts[first])
        if at < 0 or list(cycle_intent._parts(text[at:])) != parts[first:]:
            return None
        actions = [re.sub(r"(?<=[”’」』】\"']|框|钮|接|单|件)(?:之后|后)$", "", p) for p in parts[:first]]
        step = dict(action="，".join(actions), expected=text[at:])
        ops = cycle_intent.plan(dict(steps=[step]), "/")[1:]
        if len(ops) == len(parts) and all(op["selector"] or op["path"] for op in ops[:first]):
            return step
    except ValueError:
        pass  # Ambiguous clauses stay with the normal generation and review path.
    return None


_COUNT = r"(?:[一二两三四五六七八九十]|[1-9][0-9]?)"
_SCOPE_COUNT = re.compile(rf"(?<!上){_COUNT}(?=条|项|行|个|场景)")
_SCOPE_PART = re.compile(
    # Count statements and clarifications about the boundaries of a scenario.
    rf"(?:本次|本轮)?(?:只有|仅有|只验收|仅验收){_COUNT}(?:项|条)验收条件|"
    rf"(?:均|都)?以(?:原文|原需求(?:的完整句子)?|原始{_COUNT}行需求)为准|"
    rf"(?:其余|其他|剩余)(?:{_COUNT})?(?:条|项|个场景|场景|条件|用例)(?:均|都)?(?:保持|沿用)(?:原文|原需求|不变)|"
    rf"没有第{_COUNT}项|(?:上一条|上述|之前的)?补充(?:全部|仅|只)?是范围说明|"
    r"不单独(?:验收|验证)|不作为独立(?:验收条件|测试点)|不(?:扩展|添加|增加)其他(?:场景|测试点|验收条件)|"
    # Independent cases from the already authorized environment.
    rf"(?:{_COUNT}(?:个?场景|条验收条件|项)|场景)(?:分别)?(?:从授权环境)?(?:相互|互相)?独立(?:验证|执行|测试)?|"
    rf"(?:{_COUNT}项)?(?:互不依赖|无需联动)|测试数据由环境提供|(?:现有)?环境已准备(?:全部)?测试数据|"
    r"直接读取现状并与原文预期比较|不(?:需要|用)设置或修改数据|接口只读取当前结果|页面从授权入口开始|"
    r"(?:页面)?(?:只|仅)(?:需)?(?:核对|检查|验证)原文操作后的可见结果|"
    r"不(?:要求|需要)(?:查明|验证|核对)(?:页面与)?接口(?:的)?联动关系|"
    r"(?:也)?不测试其他前置状态或异常分支")
_ECHO_PART = re.compile(
    r"点击(?:链接|按钮)和(?:填写|输入|选择)[\u4e00-\u9fff]{1,10}(?:是|属于)到达该结果的连续(?:操作|步骤)|"
    r"(?:唯一)?预期是原文指定的[\u4e00-\u9fff]{1,10}(?:输入框|下拉框|控件)值|"
    r"(?:仅|只)核对(?:本地)?回显|不提交(?:表单)?")


def scope_only(text: str, *, count: int | None = None) -> bool:
    """Accept only complete explanations. A heading alone cannot exclude additional requirements."""
    text = re.sub(r"^\s*(?:范围说明|补充说明)\s*[:：]\s*", "", text)
    parts = [part.strip() for part in re.split(r"[。；;，,\n]", text) if part.strip()]
    if not parts:
        return False
    for part in parts:
        if not _SCOPE_PART.fullmatch(part):
            # A direct readback can only explain a single existing scenario.
            if count != 1 or not _ECHO_PART.fullmatch(part) or _observable(part):
                return False
            continue
        if match := _SCOPE_COUNT.search(part):
            token = match[0]
            number = int(token) if token.isdecimal() else "零一二三四五六七八九十".index(token.replace("两", "二"))
            implied = number - 1 if part.startswith("没有第") else number
            if count is not None and count != implied:
                return False
            count = implied
    return True


def scope_notes(answers):
    """Keep every reply in the brief for authorization and review."""
    return (answer for answer in answers if scope_only(answer))


def scope_fragments(answers):
    """The analyst may quote a whole explanation or just one sentence from it."""
    result = set()
    for answer in answers:
        whole = scope_only(answer)
        if whole:
            result.add(answer.strip(_END))
        for clause in _clauses(answer):
            if whole or scope_only(clause):
                result.add(clause.strip(_END))
    return result


def explicit_echo(cycle):
    """Recognize direct readback of a named field, never infer persistence or extra setup."""
    d = cycle["delegation"]
    if (not d.get("p6") or not cycle.get("browser_authorized") or not cycle.get("authorized")
            or cycle.get("allow_writes") or cycle.get("login_required") or d.get("include_code")
            or any(not scope_only(answer, count=1) for answer in d["answers"])):
        return None
    rule = d["requirement"].strip()
    # The pre-analysis shortcut cannot establish the relationship between separate passages.
    if (len(list(_clauses(rule))) != 1 or not (step := ui_step(rule)) or re.search(
            r"提交|保存|持久|刷新|重载|重新|回读|重开|之后再|如果|若|否则|或者|仅当|"
            r"\b(?:submit|save|persist|refresh|reload|reopen|if|unless|or)\b", rule, re.I)):
        return None
    ops = cycle_intent.plan(dict(steps=[step]), "/")[1:]
    field, result = ops[-2:]
    if (any(op["action"] not in {"click", "fill", "select"} for op in ops[:-2])
            or field["action"] not in {"fill", "select"} or result["action"] != "expect_value"
            or not field["selector"] or field["selector"] != result["selector"]
            or field["value"] != result["value"] or field["selector"] not in step["expected"]
            or not re.search(r"值为|内容为|has (?:the )?value", step["expected"], re.I)):
        return None
    return rule


def explicit_navigation(cycle):
    """Independent named links from the authorized entry, optionally followed by field echo."""
    d = cycle["delegation"]
    if (not d.get("p6") or d.get("answers") or d.get("include_code") or cycle.get("login_required")
            or cycle.get("allow_writes") or not cycle.get("authorized") or not cycle.get("browser_authorized")):
        return []
    rules = [line.strip() for line in d["requirement"].splitlines() if line.strip()]
    if len(rules) < 2:
        return []
    seen = set()
    for rule in rules:
        step = ui_step(rule, min_actions=1)
        if not step or not re.match(r"^点击\s*(?:" + cycle_intent._QUOTE.pattern + r")\s*链接(?:[，,]|$)", step["action"]):
            return []
        ops = cycle_intent.plan(dict(steps=[step]), "/")[1:]
        if len(ops) == 2:
            if (ops[-1]["action"] != "expect_text" or ops[-1]["selector"]
                    or not re.fullmatch(r"页面(?:显示|展示|出现)\s*(?:" + cycle_intent._QUOTE.pattern + ")", step["expected"])):
                return []
        elif not explicit_echo({**cycle, "delegation": {**d, "requirement": rule}}):
            return []
        actions = tuple((op["action"], op["selector"], op["value"]) for op in ops[:-1])
        if actions in seen:
            # Two outcomes for the exact same actions may conflict. Keep the normal assessment.
            return []
        seen.add(actions)
    return rules


def fragment_of(fragment, sequence):
    """Only complete, contiguous parts count. A substring of a quoted value never does."""
    key = fragment.strip(_END + "，,")
    if not key or key not in sequence:
        return False
    try:
        parts = list(cycle_intent._parts(sequence))
        target = list(cycle_intent._parts(key))
    except ValueError:
        return False
    return bool(target) and any(parts[i:i + len(target)] == target for i in range(len(parts)))


def checklist(brief: str, criteria: list[str], *, answers=()) -> list[str]:
    """Combine fragments only when the whole instruction can be independently checked."""
    # The model can repeat a scope note as a criterion, or the independent
    # scan can mistake “可见结果” in an explanation for a missing assertion.
    # Apply the same check to both sources, including HTTP-only checklists.
    notes = scope_fragments(answers)
    rules = [rule for rule in criteria if rule.strip(_END) not in notes and not scope_only(rule)]
    seen = {_BULLET.sub("", item).strip(_END) for item in rules}
    # A bound multi-quote criterion may already include the exact result sentence
    # from a later paragraph. Keep independently worded scenarios and other results.
    for rule in rules:
        seen.update(clause.strip(_END) for clause in _clauses(rule))
    clauses = list(_clauses(brief))
    for clause in clauses:
        key = _BULLET.sub("", clause).strip(_END)
        if key and key not in seen and _observable(clause) and not scope_only(clause):
            rules.append(clause)
            seen.add(key)
    # A model can turn each click, reply and title observation into its own
    # AC. Collapse only exact parts of a complete, independently recompiled
    # sentence already included in this checklist. Keep free-standing rules.
    sequences = []
    assigned = {r.strip(_END) for r in rules}
    for clause in clauses:
        whole = clause.strip(_END)
        if ui_step(clause):
            sequences.append(whole)
        elif whole in assigned and cycle_business.relevant(clause):
            if content := cycle_business.plan(clause, ""):
                steps = cycle_intent.plan(content, "/")
                if sum(s["action"] == "send" for s in steps) == 1:
                    sequences.append(whole)
    if not sequences:
        return rules
    separate = {r.strip(_END) for r in clauses}
    return [r for r in rules if r.strip(_END) in separate or not any(fragment_of(r, s) for s in sequences)]


def _matches(rule, source, step):
    expected = step.get("expected", "").strip(_END)
    action = step.get("action", "").strip(_END)
    if not action or action == expected or not case_quality.quoted(expected, source):
        return False
    if not (case_quality.quoted(rule, source) or case_quality.quoted(source, rule)):
        return False
    if rule == source and (html := delegate_html.example(rule)):
        return step == html
    if bound := cycle_business.plan(rule, ""):
        try:
            return (case_quality.quoted(rule, source)
                    and cycle_intent.plan(dict(steps=[step]), "/") == cycle_intent.plan(bound, "/"))
        except ValueError:
            return False
    if sequence := ui_step(rule, min_actions=1):
        # The final assertion alone cannot certify a missing or reordered interaction.
        if not case_quality.quoted(rule, source):
            return False
        try:
            return (cycle_intent.plan(dict(steps=[step]), "/")
                    == cycle_intent.plan(dict(steps=[sequence]), "/"))
        except ValueError:
            return False
    if match := _REQUEST.search(rule):
        # Compare request and assertion together, including the optional JSON
        # value. "HTTP 200" alone is not evidence for every endpoint in a quote.
        try:
            return bool(delegate_http.plan({"steps": [step]}, rule[match.start():], allow_writes=True))
        except ValueError:
            return False
    if case_quality.quoted(rule, expected):
        # A model may have extracted only the outcome. The independent
        # checklist will also require its complete source clause.
        return True
    if _REQUEST.search(action) or not case_quality.quoted(expected, rule):
        return False
    # Quoting a button name instead of writing it bare must not change the
    # binding when two scenarios share their result.
    raw, context, clause = [cycle_intent._QUOTE.sub(lambda m: m[0][1:-1], t) for t in (action, source, rule)]
    if raw in context and raw not in clause:
        return False
    return all(m[0][1:-1] in clause for m in cycle_intent._QUOTE.finditer(action) if m[0][1:-1] in context)


def _outcomes(rule):
    """One sentence can require multiple observations after the same action."""
    if _REQUEST.search(rule) or delegate_html.example(rule) or cycle_business.plan(rule, ""):
        return []
    try:
        return [p for p in cycle_intent._parts(rule) if _observable(p)]
    except ValueError:
        return []


def _observed(part, expected):
    if case_quality.quoted(part, expected):
        return True
    # A literal quoted in a forbidden message must not become a positive check.
    if cycle_intent._NEGATIVE.search(cycle_intent._QUOTE.sub("", part)) and not cycle_intent._NEGATIVE.search(expected):
        return False
    return case_quality.quoted(expected.strip(_END), part)


def _obligations(text):
    # A linked action and its result(s) must be verified in one browser case.
    # Separate complete scenarios and HTTP requests still need independent matches.
    if ui_step(text, min_actions=1) or (cycle_business.relevant(text) and len(cycle_business.draft(text) or []) == 1):
        return [text.strip(_END)]
    return [c.strip(_END) for c in _clauses(text) if _observable(c)]


def _candidates(rows):
    for i, row in enumerate(rows):
        source = row.get("source", "").strip(_END)
        clauses = set(_obligations(source))
        for n, step in enumerate(row["content"].get("steps", []), 1):
            # A shared quote and result do not say which of two input
            # scenarios was tested. Require an unambiguous action or source.
            if len(clauses) > 1 and sum(_matches(c, source, step) for c in clauses) > 1:
                continue
            yield i, n, source, step


def _dynamic_links(criterion, expected, rows):
    """A multi-turn exchange needs a single case in the right order, including every observation."""
    required = cycle_intent.plan(expected, "/")
    fresh = cycle_business.requires_fresh(criterion)
    found = []
    for i, row in enumerate(rows):
        content = row["content"]
        if (not content.get("steps") or content.get("precondition")
                or criterion.strip(_END) != row.get("source", "").strip(_END)
                or fresh != cycle_business.requires_fresh(content["steps"][0]["action"])
                or any(not case_quality.quoted(step["expected"], criterion) for step in content["steps"])):
            continue
        try:
            if cycle_intent.plan(content, "/") == required:
                found.extend(dict(row=i, step=n) for n in range(1, len(content["steps"]) + 1))
        except ValueError:
            continue
    return found


def links(criteria: list[str], rows: list[dict]) -> list[list[dict]]:
    """Bind each criterion to original (one-based) steps, never a title or whole case."""
    steps = list(_candidates(rows))
    result = []
    for criterion in criteria:
        if bound := cycle_business.plan(criterion, ""):
            result.append(_dynamic_links(criterion, bound, rows))
            continue
        clauses = _obligations(criterion) or [criterion.strip(_END)]
        found = {}
        for clause in clauses:
            matches = [(i, n, step) for i, n, source, step in steps if _matches(clause, source, step)]
            if not matches or any(not any(_observed(part, step["expected"]) for _, _, step in matches)
                                  for part in _outcomes(clause)):
                found.clear()
                break
            for i, n, _ in matches:
                found[i, n] = {"row": i, "step": n}
        result.append(list(found.values()))
    return result
