"""Bind acceptance descriptions to immutable user text before semantic review.

Offsets are Python character indexes into the requirement plus any user answers.
Only actual slices of that text may serve as execution evidence.
"""
from __future__ import annotations

import re


_PUNCTUATION = str.maketrans("，。；：！？（）“”‘’", ",.;:!?()\"\"''")
_LITERAL = re.compile(r'''"([^"\r\n]*)"|“([^“”\r\n]*)”|‘([^‘’\r\n]*)’|'([^'\r\n]*)'|「([^「」\r\n]*)」''')
_ASCII = re.compile(r"[a-zA-Z0-9_]")
_NUMBER = re.compile(r"[+-]?[a-zA-Z0-9_]+(?:[.-][a-zA-Z0-9_]+)*%?")
_TRUTH = re.compile(r"(?<![a-z])(?:true|false|null)(?![a-z])", re.I)
_REQUEST = re.compile(r"(?<![A-Za-z])(?:GET|HEAD|PUT|POST|PATCH|DELETE|OPTIONS)\s+"
                      r"/[A-Za-z0-9._%~/?&=+#-]*", re.I)
_INPUT = re.compile(r"(?:输入框|下拉框|文本框)(?:里|中|内)?(?:输入|填入|填写|选择|录入)\s*"
                    r"([A-Za-z0-9\u4e00-\u9fff_.-]{1,40}?)(?=[,，。;；\s]|后|并|$)")
_NEGATIVE = re.compile(r"不|未|无|勿|禁止|拒绝|避免|严禁|不得|失败|"
                       r"(?<![a-z])(?:not|never|without|forbidden|cannot|don't|mustn't)(?![a-z])", re.I)
_WRITE = re.compile(r"提交|删除|清空|移除|写入|保存|新增|新建|创建|更新|编辑|修改|审批|支付|付款|转账|退款|"
                    r"发送|上传|导入|下单|发布|撤销|授权|(?<![a-z])(?:post|put|patch|delete|submit|save|"
                    r"create|update|remove|upload|approve|pay)(?![a-z])", re.I)
_PERIOD = re.compile(r"[^。；;！？!\r\n]+[。；;！？!]?")
_LOCATION = re.compile(r"(?:查询|搜索|查找|检索)\s*([\u4e00-\u9fff]{2,10}?)"
                       r"(?:的|是否(?:可以|可|能)?)\s*(?:配送|送达|物流|网点|天气|气温|邮费|运费)")


def _canonical(text):
    """Fold layout only. Never merge adjacent tokens or change quoted input data."""
    protected = set()
    for match in _LITERAL.finditer(text):
        protected.update(range(match.start() + 1, match.end() - 1))
    result, positions = [], []
    for i, char in enumerate(text):
        if i not in protected:
            if char.isspace():
                continue
            char = char.translate(_PUNCTUATION)
            if (result and _ASCII.fullmatch(result[-1]) and _ASCII.fullmatch(char)
                    and positions[-1] != i - 1):
                result.append(" ")
                positions.append(i - 1)
        result.append(char)
        positions.append(i)
    return "".join(result), positions


def normalized_match(description: str, source: str) -> bool:
    """Use the same narrow formatting comparison when rechecking a frozen plan."""
    left = _canonical(description)[0].rstrip(".;!")
    return bool(left) and left == _canonical(source)[0].rstrip(".;!")


def _boundary(text, start, end):
    """Reject fragments clipped out of a prohibition, a larger ID, or a quantity."""
    before, after = text[max(0, start - 60):start], text[end:end + 8]
    part = text[start:end]
    prefix = re.split(r"[。，；,;!！?？\n]", before)[-1]
    if _NEGATIVE.search(prefix) or re.search(r"(?:不|禁止|不得|未|勿|严禁|无法|不能|不可|不要|无需|不应)\s*$", before):
        raise ValueError("原文片段可能截断否定条件，请完整摘录限制和结果。")
    if (_ASCII.fullmatch(part[0]) and _ASCII.fullmatch(before[-1:])
            or _ASCII.fullmatch(part[-1]) and _ASCII.fullmatch(after[:1])
            or part[0].isdigit() and re.search(r"(?:\d[.,]|[+-])$", before)
            or part[-1].isdigit() and re.match(r"(?:\.\d|,\d{3}|%)", after)):
        raise ValueError("原文片段截断了标识或数值，请完整摘录。")


def _legacy(description, text):
    """Locate a *candidate*, never pass a paraphrase on similarity alone."""
    def pairs(value):
        chars = "".join(c for c in value if c.isalnum())
        return set(zip(chars, chars[1:]))

    wanted = pairs(re.sub(r"^(?:请)?(?:验证|检查|确认)", "", description))
    if len(wanted) < 5:
        return None
    choices = []
    previous = None
    for match in _PERIOD.finditer(text):
        current = pairs(match[0])
        if not current:
            continue
        candidates = [(match, current)]
        if previous:
            first, words = previous
            # Adjacent clauses are useful only when each supplies distinct evidence.
            if wanted & (current - words) and wanted & (words - current):
                candidates.append((first, current | words))
        for first, combined in candidates:
            common = len(wanted & combined)
            score = 2 * common / (len(wanted) + len(combined))
            if score >= .55 and common >= 4:
                choices.append((score, first.start(), match.end()))
        previous = (match, current)
    choices.sort(reverse=True)
    if not choices or len(choices) > 1 and choices[0][0] - choices[1][0] < .10:
        return None
    return choices[0][1:]


def _locate(fragment, text, folded, offsets, legacy):
    if not fragment or not any(c.isalnum() for c in fragment):
        raise ValueError("请提供有效的需求原文片段。")
    start = text.find(fragment)
    if start >= 0:
        if text.find(fragment, start + 1) >= 0:
            raise ValueError("原文片段重复出现，请包含能区分场景的上下文。")
        end = start + len(fragment)
    else:
        key = _canonical(fragment)[0]
        index = folded.find(key)
        if index < 0 and key.endswith((".", ";", "!")):
            key = key[:-1]
            index = folded.find(key)
        if index >= 0:
            if folded.find(key, index + 1) >= 0:
                raise ValueError("排版规范化后匹配多处，请补全原文上下文。")
            start, end = offsets[index], offsets[index + len(key) - 1] + 1
        elif legacy and (candidate := _legacy(fragment, text)):
            start, end = candidate
        else:
            raise ValueError("未能唯一定位需求依据，请分段摘录原文，改写内容放入条件描述。")
    _boundary(text, start, end)
    return dict(start=start, end=end, text=text[start:end])


def _guard(description, source):
    """Guard concrete inputs and actions. Negation scope needs semantic review."""
    if any(word.casefold() not in source.casefold() for word in _WRITE.findall(description)):
        raise ValueError("条件描述引入了缺少原文依据的写入操作。")
    if _REQUEST.search(description) and _REQUEST.findall(description) != _REQUEST.findall(source):
        raise ValueError("条件描述中的请求方法或路径与原文不符。")
    numbers = set(_NUMBER.findall(source))
    if any(word not in numbers for word in _NUMBER.findall(description) if any(c.isdigit() for c in word)):
        raise ValueError("条件描述中的数值、状态码或标识与原文不符。")
    if _TRUTH.search(description) and _TRUTH.findall(description.casefold()) != _TRUTH.findall(source.casefold()):
        raise ValueError("条件描述与原文中的字段预期不符。")
    if any(value not in description for value in _LOCATION.findall(source)):
        raise ValueError("请保留业务查询中的原始地点。")
    if any(value not in description for value in _INPUT.findall(source)):
        raise ValueError("请保留相应控件的原始测试输入。")
    for match in _LITERAL.finditer(description):
        if match[0][1:-1] not in source:
            raise ValueError("条件描述中引用的输入或预期值与证据不符。")
    offset = 0
    for match in _LITERAL.finditer(source):
        if re.search(r"(?:输入|填写|录入|选择|搜索|查询)(?:为|值)?\s*$", source[:match.start()]):
            value = match[0][1:-1]
            index = description.find(value, offset)
            if index < 0:
                raise ValueError("请在条件描述中按原顺序保留测试输入。")
            offset = index + len(value)


def can_restore(requirement: str, span: dict) -> bool:
    """Only an intact, unique statement may replace a rejected paraphrase locally."""
    start, end, text = span["start"], span["end"], span["text"]
    if (not text.strip() or len(text) > 2000 or re.search(r"[。\n\r]\s*\S", text)
            or not 0 <= start < end <= len(requirement)
            or requirement[start:end] != text or requirement.find(text) != start
            or requirement.find(text, start + 1) >= 0):
        return False
    before = requirement[:start].rstrip(" \t")
    after = requirement[end:].lstrip(" \t")
    stops = "。！!？?\n\r"
    if before and before[-1] not in stops and not (before.endswith(".") and requirement[start - 1].isspace()):
        return False
    if (after and text[-1] not in stops and after[0] not in stops
            and not (text.endswith(".") and requirement[end].isspace()) and not re.match(r"\.(?:\s|$)", after)):
        return False
    # Do not promote a subordinate clause, a cropped list of workflow steps,
    # or text lifted out of a longer instruction into a stand-alone rule.
    try:
        _boundary(requirement, start, end)
    except ValueError:
        return False
    return True


def original_span(requirement, item):
    """After a multi-part correction only lift adjacent text, never bridge omitted rules."""
    parts = item["evidence"]
    if len(parts) > 1:
        if not item.get("original_description"):
            return None
        for left, right in zip(parts, parts[1:]):
            if not re.fullmatch(r"(?:[\s，,、]|返回|预期)*", requirement[left["end"]:right["start"]]):
                return None
    start, end = parts[0]["start"], parts[-1]["end"]
    span = dict(start=start, end=end, text=requirement[start:end])
    if not normalized_match(item["description"], span["text"]) and can_restore(requirement, span):
        return span
    return None


def verify_support(item):
    """A review request can include conflicting facts, a supported verdict cannot."""
    _guard(item["description"], "\n".join(part["text"] for part in item["evidence"]))


def resolve(items, requirement: str) -> list[dict]:
    """Resolve each criterion independently. Multi-span evidence always requires review."""
    folded, offsets = _canonical(requirement)
    result = []
    seen = set()
    for i, item in enumerate(items, 1):
        identifier = f"AC-{i:03d}"
        legacy = isinstance(item, str)
        description = item if legacy else item["description"]
        excerpts = [item] if legacy else item["sourceEvidence"]
        try:
            if not description.strip() or not excerpts:
                raise ValueError("请同时提供验收条件与原文依据。")
            spans = [_locate(value.strip(), requirement, folded, offsets, legacy) for value in excerpts]
            spans.sort(key=lambda row: row["start"])
            if any(a["end"] > b["start"] for a, b in zip(spans, spans[1:])):
                raise ValueError("原文片段重复或重叠，请合并后再核对。")
            source = "\n".join(span["text"] for span in spans)
            key = (_canonical(description)[0], tuple(span["start"] for span in spans))
            if key in seen:
                raise ValueError("验收条件重复，请按独立场景整理。")
            seen.add(key)
            if not legacy and item.get("needs_review"):
                # Compare competing facts only after the reviewer has had a
                # chance to identify an actual conflict in the quoted sources.
                verification = "pending"
            elif len(spans) == 1 and source == description == excerpts[0]:
                verification = "exact"
            elif len(spans) == 1 and normalized_match(description, source):
                verification = "normalized"
            else:
                _guard(description, source)
                verification = "pending"
        except ValueError as exc:
            raise ValueError(f"{identifier} {exc}") from None
        result.append(dict(id=identifier, description=description, evidence=spans, verification=verification))
    return result
