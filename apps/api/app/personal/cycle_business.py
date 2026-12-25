"""Bind browser operations to complete, ordered business instructions, without a model."""
from __future__ import annotations

import re

from . import cycle_files, cycle_intent as intent, dialogue_titles

ACTIONS = {"capture", "send", "upload", "download", "press", "drag"}
ASSERTIONS = {"expect_changed", "expect_unchanged", "expect_title", "expect_topic", "expect_length",
              "expect_reply", "expect_download"}
_LITERAL = "(?:" + intent._QUOTE.pattern + ")"
_FILE = rf"(?:{_LITERAL}|[\w.-]+\.\w+)"
_CONTROL = rf"(?:{_LITERAL}|[\w-]{{1,40}}?)"
_FIELD = rf"(?:在|向)?\s*({_CONTROL})\s*(?:的)?(?:输入框|文本框|控件|按钮)?(?:中|内|上)?"
_KEYS = {"enter": "Enter", "回车": "Enter", "tab": "Tab", "escape": "Escape", "esc": "Escape",
         "arrowup": "ArrowUp", "arrowdown": "ArrowDown"}
_LABEL = re.compile(r"^(?:(?:场景|验收条件)\s*(?:\d+|[一二三四五六七八九十]{1,3})\s*[：:]|操作[：:])?"
                    r"\s*(?:当)?(?:用户|使用者)?\s*")
_MODE_NAME = r"(?:普通对话|默认对话|[\w-]{1,20}问答|智能体对话|Agent对话|[\w-]{1,24} Agent)"
# Reviewed evidence may keep a mode heading on its own line. Preserve it
# in the quote and check it against the actual clicks in compile_step.
_MODE = re.compile(rf"^({_MODE_NAME})(?:\s*[：:]|[ \t]*\r?\n)\s*(?=点击|单击|发送|提问|先?新建|先?创建|在[“\"「])")
_AGENT_TRIGGER = re.compile(rf"(?:点击|单击)\s*({_LITERAL})\s*(?:按钮)?(?:后)?")
_AGENT_CHOICE = re.compile(rf"(?:再)?选择\s*({_LITERAL})\s*(?:选项)?")
# Merely rendering a control named “上传” must not produce an upload operation.
_TRIGGER = re.compile(r"上传|下载|发送|提问|拖动|拖拽|按下?\s*(?:回车|Enter|Tab|Esc|Arrow)|"
                      r"不变|未变化|发生变化|未改变|发生改变|不超过|不得超过|不能超过|≤|不大于|至多|上限|回复", re.I)
_DYNAMIC_RESULT = re.compile(r"^(?:则|预期(?:结果)?[：:]?)?\s*(?:应该|应当|应)?\s*"
                             r"(?:(?:成功)?下载(?=文件|成功|到|□|$)|(?:有|收到|获得|最后|模型|系统)?回复(?=包含|非空|$)|"
                             r".{1,30}(?:不变|发生变化|未改变|发生改变|不超过|≤|不大于|上限))")
_NEXT_TURN = re.compile(r"[，,]\s*(?=(?:再|接着|随后)?(?:发送|提问))")
_VERBS = {"upload": r"上传", "download": r"下载|导出|点击", "send": r"发送|提问",
          "drag": r"拖动|拖拽", "press": r"按下?", "click": r"点击|单击"}
_SETUP = re.compile(r"^(?:在)?(已有会话|现有会话|会话已存在|会话不存在|没有会话|无会话)(?:中|里|时)?[，,]?\s*")
_FRESH = re.compile(r"^(?:先)?(?:新建|创建)(?:一个)?(?:独立的?)?新?(?:会话|对话)"
                    r"\s*(?:(?:之后|后)[，,]?|[，,]|并(?:且)?)\s*")
_SPLIT = re.compile(r"(?:之后|后|时)?\s*(?:[，,；;。\n]|然后|并且|且|并(?!非))\s*|(?:之后|后|时)\s*")
_TITLE = r"(?:原有?|当前|已有|现有|新建的?|自动新建的?)?(?:会话的?|对话的?)?标题"
_SUBJECT = rf"(?:{_TITLE}|{_LITERAL})"
_REPLY = r"(?:最后(?:一轮|一条)?的?)?(?:(?:系统|模型|助手|AI\s*助手)的?)?回复"
NONEMPTY_REPLY = re.compile(
    rf"(?:等待)?(?:本(?:次|轮)(?:提问|问题|消息)?的?)?(?:收到|获得|有)?(?:一条|1条)?的?"
    rf"(?:非空的?{_REPLY}|{_REPLY}(?:内容)?(?:应)?(?:非空|不为空))")
_REPLY_RESULT = re.compile(
    rf"(?:收到|获得|有)?{_REPLY}(?:应?(?:包含|含有)\s*({_LITERAL}))?|{NONEMPTY_REPLY.pattern}")
_DOWNLOAD = re.compile(rf"(?:成功)?下载(?:成功|到)?(?:的)?(?:文件)?(?:(?:名)?(?:为|是)?\s*({_FILE}))?")
_INPUT = rf"(?:在\s*({_LITERAL})\s*(?:输入框|文本框)?(?:中|内)?)?"
_SEND = re.compile(rf"{_INPUT}(?:依次|连续|分别)?(?:发送|提问)(?:消息|问题)?\s*[:：]?\s*({_LITERAL})")
_BOUNDARY = re.compile(rf"{_INPUT}发送\s*(?:(?:包含|含有|含)(换行(?:符)?(?:和|与)多余空格)的)?"
                       r"([1-9][0-9]{0,2})\s*个(?:中文)?字符(?:的消息)?")
_PRESS = re.compile(rf"{_FIELD}\s*按(?:下)?\s*({'|'.join(_KEYS)})\s*键?", re.I)
_DRAG = re.compile(rf"(?:(?:将|把)?\s*({_LITERAL})\s*拖(?:动|拽)?|拖(?:动|拽)\s*({_LITERAL}))(?:到|至)\s*({_LITERAL})")
_UPLOAD = re.compile(rf"(?:在\s*({_LITERAL})\s*(?:控件|按钮)?(?:中|内)?)?(?:仅|只)?上传(?:文件)?\s*({_FILE})")
_FORBID = re.compile(r"(?:不允许|不应|禁止|请勿|不要|不能|不可|不必|严禁|无须|无需|不得|避免|"
                     r"do not|never|without|avoid)\s*[^，,。；;！？!\n]{0,24}$", re.I)


def _field(step, name):
    return step.get(name) if isinstance(step, dict) else getattr(step, name)


def dynamic(steps):
    return any(_field(s, "action") in ACTIONS | ASSERTIONS for s in steps)


def requires_write(steps):
    return any(_field(s, "action") in {"upload", "send", "drag"} or
               (_field(s, "action") == "press" and _field(s, "value") == "Enter") for s in steps)


def relevant(text):
    return bool(_TRIGGER.search(intent._QUOTE.sub("□", text)))


def requires_fresh(text):
    """An explicit new conversation requires separate session authorization."""
    return isinstance(text, str) and bool(_FRESH.match(_MODE.sub("", _LABEL.sub("", text.strip()))))


def _subject(raw, setup):
    if intent._QUOTE.fullmatch(raw):
        return intent._text(raw)
    return "会话标题" if setup or "会话" in raw else "对话标题" if "对话" in raw else "标题"


def _boundary_text(size, whitespace):
    """Use deterministic fixtures only for an explicit character count, never guessed content."""
    prefix = "测\n  试" if whitespace else ""
    if size < len(prefix) or size > 500:
        raise ValueError("无法在指定的消息长度中生成要求的测试数据。")
    return (prefix + "测试数据" * ((size + 3) // 4))[:size]


def _actions(text):
    actions = []
    parts = list(intent._parts(text))
    # Only a named Agent trigger, a literal menu choice and a message
    # together describe a chat mode switch. Keep regular form selects intact.
    if len(parts) == 3 and (choice := _AGENT_CHOICE.fullmatch(parts[1])):
        trigger = _AGENT_TRIGGER.fullmatch(parts[0])
        if (not trigger or intent._text(trigger[1]).casefold() not in {"agent", "智能体"}
                or not _SEND.fullmatch(parts[2])):
            raise ValueError("选择智能体需要明确的入口、选项和发送内容。")
        actions.extend([intent._op("click", intent._text(trigger[1])), intent._op("click", intent._text(choice[1]))])
        parts = parts[2:]
    for part in parts:
        part = re.sub(r"^(?:再|接着|随后|请)\s*", "", part)
        plain = intent._QUOTE.sub("□", part)
        if (_FORBID.search(plain) or intent._NEGATIVE.search(plain)
                or re.search(r"^(?:若|如果|仅当|除非|重复|不|未)", plain)):
            raise ValueError("不能将否定说明或未经核对的条件当作操作。")
        if match := _UPLOAD.fullmatch(part):
            name = cycle_files.validate_name(intent._text(match[2]))
            op = intent._op("upload", intent._text(match[1] or ""), name)
        elif match := _BOUNDARY.fullmatch(part):
            op = intent._op("send", intent._text(match[1] or ""), _boundary_text(int(match[3]), match[2]))
        elif match := _SEND.fullmatch(part):
            op = intent._op("send", intent._text(match[1] or ""), intent._text(match[2]))
        elif actions and actions[-1]["action"] == "send" and intent._QUOTE.fullmatch(part):
            op = intent._op("send", actions[-1]["selector"], intent._text(part))
        elif match := _PRESS.fullmatch(part):
            op = intent._op("press", intent._name(match[1]), _KEYS[match[2].lower()])
        elif match := _DRAG.fullmatch(part):
            op = intent._op("drag", intent._text(match[1] or match[2]), intent._text(match[3]))
        elif re.fullmatch(rf"(?:点击|单击)\s*{_CONTROL}\s*(?:按钮|链接)?", part):
            op = intent._action(part)
        else:
            raise ValueError("未能逐项核对文件、消息、控件或操作顺序。")
        actions.append(op)
    if not actions or (len(actions) > 1 and re.search("仅上传|只上传", intent._QUOTE.sub("", text))):
        raise ValueError("不能省略操作或为仅上传的场景增加操作。")
    return actions


def dialogue_mode(steps, label):
    """A mode label must agree with the actual controls. It never supplies a missing click."""
    if _FORBID.search(label) or intent._NEGATIVE.search(label) or "仅供参考" in label:
        return None
    targets = [op["selector"] for op in steps if op["action"] == "click"]
    if not targets:
        return "普通对话" if label in {"", "普通对话", "默认对话"} else None
    if (len(targets) != 2 or targets[0].casefold() not in {"agent", "智能体"}
            or label in {"普通对话", "默认对话"}):
        return None
    selected = targets[1]
    if label in {"", selected, selected + " Agent", "智能体对话", "Agent对话"}:
        return selected


def compile_step(row):
    """Compile one complete trigger and all its observations. None leaves legacy syntax intact."""
    if not relevant(row["action"]) and not _DYNAMIC_RESULT.search(intent._QUOTE.sub("□", row["expected"])):
        return None
    action = _LABEL.sub("", row["action"].strip())
    mode = _MODE.match(action)
    if mode:
        action = action[mode.end():]
    fresh = _FRESH.match(action)
    if fresh:
        action = action[fresh.end():]
    setup = None if fresh else _SETUP.match(action)
    captures, assertions = {}, []
    if setup:
        captures["会话标题"] = "empty" if setup[1] in {"会话不存在", "没有会话", "无会话"} else ""
        action = action[setup.end():]
    actions = _actions(action)
    expected, revised_word = dialogue_titles.split(row["expected"], dialogue_mode(actions, ""))
    for part in intent._parts(expected):
        part = re.sub(r"^(?:则|预期(?:结果)?[：:]?)?\s*(?:应该|应当|应)?\s*", "", part)
        if match := _DOWNLOAD.fullmatch(part):
            if actions[-1]["action"] != "click":
                raise ValueError("下载需要明确触发下载的按钮或链接。")
            name = cycle_files.validate_name(intent._text(match[1]), download=True) if match[1] else ""
            actions[-1] = intent._op("download", actions[-1]["selector"], name)
            op = intent._op("expect_download", value=name)
        elif match := re.fullmatch(rf"({_SUBJECT})(?:应)?(保持不变|不变|未改变|未变化|发生变化|发生改变|改变)", part):
            label = _subject(match[1], setup)
            if captures.get(label) == "empty":
                raise ValueError("不能在没有基准值时比较原值。")
            captures[label] = ""
            changed = match[2] in {"发生变化", "发生改变", "改变"}
            op = intent._op("expect_changed" if changed else "expect_unchanged", label)
        elif match := re.fullmatch(rf"({_TITLE})(?:应)?(?:显示为?|等于|为|是|展示为?)\s*({_LITERAL})", part):
            label = _subject(match[1], setup)
            if "新建" in match[1]:
                if captures.get(label, "empty") != "empty":
                    raise ValueError("新建与已有会话的前提不一致。")
                captures[label] = "empty"
            op = intent._op("expect_title", label, intent._text(match[2]))
        elif match := re.fullmatch(rf"({_SUBJECT})?(?:的)?(?:长度|字数)?(?:应)?"
                                   r"(?:不超过|不大于|不得超过|不能超过|至多|上限为|≤)\s*"
                                   r"([1-9][0-9]{0,5})\s*(?:个)?(?:字符|字)?", part):
            label = _subject(match[1], setup) if match[1] else (assertions[-1]["selector"] if assertions else "")
            if not label:
                raise ValueError("字符上限缺少对应的断言对象。")
            op = intent._op("expect_length", label, match[2])
        elif match := _REPLY_RESULT.fullmatch(part):
            if actions[-1]["action"] != "send":
                raise ValueError("回复断言须对应刚发出的消息。")
            if match[1] and not intent._text(match[1]).strip():
                raise ValueError("回复包含的预期内容不能为空。")
            op = intent._op("expect_reply", value=intent._text(match[1] or ""))
        else:
            if (intent._QUOTE.fullmatch(part) or re.match(r"^(?:下载|发送|提问|上传|回复|最后一轮回复)", part)):
                raise ValueError("预期未明确对应本轮操作的可观察结果。")
            op = intent._expect(part, actions[-1])
        assertions.append(op)
    if not assertions:
        raise ValueError("缺少可核对的预期。")
    if revised_word:
        if (setup or [op["action"] for op in assertions] != ["expect_reply", "expect_changed", "expect_text"]
                or assertions[-1]["value"] != revised_word or assertions[-1]["selector"] != assertions[1]["selector"]
                or not first_turn(actions + assertions) or actions[-1]["action"] != "send"):
            raise ValueError("标题补充只适用于同一首问的明确回复、标题变化和原关键词。")
        label = assertions[-1]["selector"]
        captures[label] = "empty"
        assertions[-1] = intent._op("expect_topic", label)
    ops = [intent._op("capture", k, v) for k, v in captures.items()] + actions + assertions
    if mode or fresh:
        complete = first_turn(ops) or (fresh and reply_turn(ops))
        if not complete or not dialogue_mode(ops, mode[1] if mode else ""):
            raise ValueError("对话模式与首问操作不一致。")
    return ops if dynamic(ops) else None


def _split(text):
    """Try only boundaries outside literals and accept only a complete, compilable split."""
    text = text.strip().rstrip("。；;.")
    protected = intent._QUOTE.sub(lambda m: "□" * len(m[0]), text)
    for sep in _SPLIT.finditer(protected):
        pair = dict(action=text[:sep.start()].strip(), expected=text[sep.end():].strip())
        if not pair["action"] or not pair["expected"]:
            continue
        # Keep the literal response excerpt when its field name has a line of its own.
        if "标题" in pair["expected"] and re.search(r"发送|提问", protected[:sep.start()]):
            pair["expected"] = re.sub(r"^预期(?:结果)?[：:]\s*\n\s*(?=(?:系统|模型)?回复)", "", pair["expected"])
        try:
            if compile_step(pair):
                return pair
        except ValueError:
            continue


def reply_turn(steps):
    """One send and one reply, with no implied baseline or title comparison."""
    return [s["action"] for s in steps if s["action"] not in {"open", "click"}] == ["send", "expect_reply"]


def first_turn(steps):
    """One question with a reply and a changed conversation title, no unrelated assertions."""
    sends = [op for op in steps if op["action"] == "send"]
    if (len(sends) != 1 or not sends[0]["value"]
            or sum(op["action"] == "expect_reply" for op in steps) != 1
            or not any(op["action"] == "expect_changed" for op in steps)):
        return False
    for op in steps:
        if op["action"] in {"open", "click", "send", "expect_reply"}:
            continue
        if (op["action"] not in {"capture", "expect_changed", "expect_title", "expect_topic", "expect_length", "expect_text"}
                or op["selector"] not in {"会话标题", "对话标题"}
                or (op["action"] == "expect_text" and not op["value"].strip())):
            return False
    return True


def draft(rule):
    """Canonical source rows. Do not assemble a partial case when a clause is ambiguous."""
    if not isinstance(rule, str) or not rule or len(rule) > 2000 or not relevant(rule):
        return None
    from . import delegate_coverage
    if delegate_coverage.evidence_text(rule) != rule:
        return None
    # A first question, its reply and any title checks can be written on separate
    # lines. Keep the actual separators in both excerpts, including newlines.
    # Only group one complete turn. A later action must not become a check.
    if (("\n" in rule or "。" in rule.rstrip("。")) and "回复" in rule
            and ("标题" in rule or requires_fresh(rule))):
        if pair := _split(rule):
            try:
                ops = intent.plan(dict(steps=[pair]), "/")
            except ValueError:
                ops = []
            if first_turn(ops) or (requires_fresh(rule) and reply_turn(ops)):
                return [pair]
    rows = []
    for clause in delegate_coverage._clauses(rule):
        if pair := _split(clause):
            rows.append(pair)
            continue
        # Several turns may each have their own expected reply in one sentence.
        masked = intent._QUOTE.sub(lambda m: "□" * len(m[0]), clause)
        start = 0
        for sep in _NEXT_TURN.finditer(masked):
            if pair := _split(clause[start:sep.start()]):
                rows.append(pair)
                start = sep.end()
        if not start or not (pair := _split(clause[start:])):
            return None
        rows.append(pair)
    if 1 <= len(rows) <= 16:
        try:
            intent.plan(dict(steps=rows), "/")
        except ValueError:
            return None
        return rows


def plan(rule, title):
    if rows := draft(rule):
        content = dict(title=title, precondition="", steps=rows)
        try:
            intent.ensure_safe(content)
        except ValueError:
            return None
        return content


def file_problem(rule):
    """Explain a concrete unsupported fixture without exposing the original name or path."""
    if not relevant(rule):
        return None
    try:
        parts = list(intent._parts(rule))
    except ValueError:
        return None
    for part in parts:
        text = _SETUP.sub("", _LABEL.sub("", part))
        text = re.sub(r"(?:之后|后|时)$", "", text)
        upload = _UPLOAD.fullmatch(text)
        download = _DOWNLOAD.fullmatch(text)
        if upload or (download and download[1]):
            try:
                cycle_files.validate_name(intent._text(upload[2] if upload else download[1]), download=bool(download))
            except ValueError as exc:
                return str(exc)


def _prohibited(steps, brief):
    # A second positive excerpt cannot override a prohibition elsewhere in the brief.
    # Do not match verbs inside literal data, or mix prohibitions for different files.
    for clause in re.split(r"[。；;\n]", brief):
        masked = intent._QUOTE.sub(lambda m: "□" * len(m[0]), clause)
        for index, step in enumerate(steps):
            verb = _VERBS.get(step["action"])
            if not verb:
                continue
            if (step["action"] == "click" and index and steps[index - 1]["action"] == "click"
                    and steps[index - 1]["selector"].casefold() in {"agent", "智能体"}):
                verb += "|选择"
            for match in re.finditer(verb, masked):
                prefix = masked[:match.start()].rstrip()
                if not (_FORBID.search(prefix) or prefix.endswith(("不", "未"))):
                    continue
                literals = {v[0][1:-1] for v in intent._QUOTE.finditer(clause[match.end():])}
                if not literals or literals.intersection({step["selector"], step["value"]}):
                    return True
    return False


def validate_targets(steps, source, writes, requirement=None):
    """Recompile from the complete affirmative source, including setup, before accepting a proposal."""
    expected = plan(source, "")
    if not expected and not dynamic(steps):
        return False
    if (not expected or not steps or not isinstance(steps[0].get("path"), str)
            or intent.plan(expected, steps[0]["path"]) != steps):
        raise ValueError("操作、输入、基准值或断言与原文不一致。")
    if requires_write(steps) and writes is not True:
        raise ValueError("本周期未授权写入，不能上传文件、发送消息、拖动或按回车。")
    from . import delegate_coverage
    brief = delegate_coverage.evidence_text(requirement if requirement is not None else source)
    if _prohibited(steps, brief):
        raise ValueError("目标操作存在禁止要求。")
    for line in source.splitlines():
        if not line.strip():
            continue
        valid = False
        for occurrence in re.finditer(re.escape(line.strip().rstrip("。；;.")), brief):
            before = re.split(r"[。；;\n]", brief[:occurrence.start()])[-1]
            if _FORBID.search(before):
                raise ValueError("存在禁止要求，不能执行目标操作。")
            prefix = delegate_coverage._BULLET.sub("", before).strip()
            if (_LABEL.fullmatch(prefix) and re.match(r"\s*(?:[。；;.\n]|$)", brief[occurrence.end():])):
                valid = True
        if not valid:
            raise ValueError("未找到完整的肯定指令，不能省略前提或执行提示文案。")
    return True
