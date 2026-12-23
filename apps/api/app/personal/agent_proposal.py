"""Local, user-initiated proposals. Only the separate cycle command grants authority."""
from __future__ import annotations

import re

from . import (agent_artifacts, cycle_intent, cycle_runner, delegate_coverage, delegate_scope,
               delegate_store, project_context)
from .storage import Conflict, encode, new_id, one

_PREVIOUS = r"(?:上文|上面|上述|前面|刚才|上一(?:轮|条|次|个))(?:我)?(?:说|发|提供|提交)?的?"
_OBJECT = r"(?:需求文档|需求|文档|附件|内容|说明)"
_MULTIPLE = (r"(?:这|所选|选中|以下|上述|本次|全部|所有|所附|附带)?的?"
             r"(?:些|批|组|[ \t]*(?:几|多|[两二三四五六七八九十\d]{1,3})[ \t]*[份个条])需求(?:文档)?")
_TARGET = (rf"(?:{_PREVIOUS}(?:这[份个条])?{_OBJECT}?|{_MULTIPLE}|"
           rf"(?:这|该|当前|以下|下列|下面|所选|选中|附带|所附|上传|附件[里中])?的?(?:一?[份个条])?{_OBJECT})")
_REFERENCE = rf"(?:按(?:照)?|基于|根据|对|用|针对|为)?{_TARGET}"
_RUN = r"(?:进行|做|跑|发起|开启|启动|开始|安排|完成|执行|运行|走)"
_CHANNEL = r"(?:(?:web[ \t]*)?ui|api|e2e|接口|浏览器|页面|界面)"
_END_TO_END = r"(?:全程|全流程|端到端|(?:批量|一次性)(?:全程|全流程)?)"
_KIND = (rf"(?:{_END_TO_END}[ \t]*)?"
         rf"(?:{_CHANNEL}[ \t]*(?:[/+和与及、][ \t]*{_CHANNEL}[ \t]*)?)?(?:自动化[ \t]*)?")
_ACTION = (
    rf"(?:(?:重新|再次|再)?(?:批量)?{_RUN}[ \t]*(?:一[遍次轮下个][ \t]*)?{_KIND}测试(?:用例)?"
    rf"|{_END_TO_END}[ \t]*{_KIND}测试"
    rf"|(?:请|麻烦|帮我|给我|替我|重新|再次|再)[ \t]*{_KIND}测试"
    r"|测试一[遍次轮下]|重新测|重测|再测)"
)
_SUBJECT = r"[\w/ .-]{1,40}(?:流程|功能|模块|接口|页面?|场景|可用性|连通性)"
# A target alone ('登录页面', '当前的全量功能') has no acceptance rule.
_SUBJECT_ONLY = re.compile(rf"{_SUBJECT}[。！!]*")
_LITERAL = re.compile(cycle_intent._QUOTE.pattern + r"|~~~[\s\S]*?~~~|`{3}[\s\S]*?`{3}|`[^`\n]*`")
# Match a request at a clause boundary. Quoted examples, resources and document
# text are never scanned for instructions.
_REQUEST = re.compile(
    rf"(?:^|(?<=[，,。；;！!\n]))[ \t]*(?:请|麻烦)?(?:帮我|替我|给我)?"
    rf"(?:(?:一次性)?{_REFERENCE}[，, ]*)?(?:请)?(?:帮我|替我|给我)?(?:现在|直接|自动|立即|开始|继续|完整)?"
    rf"(?:一次性|一起|分别)?{_ACTION}(?:闭环)?(?:一[下遍轮次])?(?:[，, ]*{_REFERENCE})?"
    r"(?:[，, ]*(?:并|并且|完成后)?(?:生成|输出|给出|反馈|汇报)(?:汇总)?(?:测试)?(?:报告|(?:进度和)?结果))?"
    rf"(?:吧|一下)?(?=$|[，,。；;！!：:\s]|https?://|{_SUBJECT}(?=$|[，,。；;！!：:\s]))", re.I
)
_DECLINE = re.compile(
    r"(?:^|[，,。；;！!\n])[ \t]*(?:但是?|请|我|现在|暂时|先|还是|目前|这次)*"
    r"(?:(?:不要|不用|不必|不需要|别|无需|禁止|暂不|先不|取消|停止|不想|不)(?:再|重新|直接|自动|实际|真的)?"
    rf"(?:(?:批量|一次性)?{_RUN}(?=$|[，,。；;！!\s]|(?:实际|任何|这些|所有)?(?:{_KIND}测试|用例))"
    rf"|{_KIND}测试(?!其他|额外)|重测)"
    r"|(?:仅|只)(?:需|要|用)?(?:帮我)?(?:分析|设计|生成|写|出|规划|讨论|整理|评审|检查)"
    rf"(?=$|[，,。；;！!\s]|{_KIND}(?:测试|用例)|需求|方案|报告|计划))", re.I
)
_CONSULT = re.compile(
    r"^(?:请问|你能|如何|怎么|能否|可否|是否可以|能不能|可不可以|为什么|是?什么意思|可以吗|需要什么|[?？]"
    r"|我?(?:只是)?想(?:问|了解|知道)|(?:请)?(?:告诉我|教我|解释))")
_EXAMPLE = re.compile(r"(?:例如|比如|举例|示例|例子|意思是|我想知道|请问|说|输入|写着|文案|提示词)[：:，, ]*$")
_RULE = re.compile(
    r"(?i)(?:需求(?:正文|说明)?|验收条件|验收标准|业务规则|操作|场景|"
    r"\b(?:GET|HEAD|POST|PUT|DELETE|PATCH)\s+/|后|时|点击|访问|打开|输入|保存|登录|提交|页面)"
    r".{0,150}(?:返回|响应|状态码|HTTP\s*[1-5]\d\d|显示|展示|提示|跳转|进入|拒绝|保持|应|必须|不允许|预期)"
    r"|(?:预期(?:结果)?|验收条件|验收标准)\s*[:：]\s*\S+"
)
_MISSING = "请在下一条消息中直接补充要验证的操作和预期结果，或引用本项目的需求、附上需求文档。我会据此准备待授权的全程测试提案。"
_MIXED = "全程测试请仅引用本项目的需求，移除其他资料和比较范围。批量测试时，请将补充内容保存到对应需求再发起。"
_PRIVATE = "请移除需求里的完整网址和登录凭据。测试入口与登录信息请在本轮授权区单独填写。"


def _instructions(message):
    # Match command boundaries without interpreting quotes or code as commands.
    # Preserve offsets: _parse slices the unmodified message, including test data.
    return _LITERAL.sub(lambda m: "□" * len(m[0]), message)


def _declined_or_consulting(message, request):
    if _DECLINE.search(message) or _CONSULT.match(message):
        return True
    # Question marks in a route and words such as 是否 in an expected result
    # belong to the requirement. Only inspect the phrasing around the request.
    if request:
        prefix = message[:request.start()].rstrip("，,。；; \n")
        message = message[request.end():].lstrip("，,：: \t\n")
        if _EXAMPLE.search(prefix) or _CONSULT.match(message):
            return True
    return bool(re.search(r"(?:[，,。；;]\s*(?:如何|怎么)|[？?]\s*$)", message))


def requested(command) -> bool:
    intent = getattr(command, "intent", None)
    if intent == "delegate":
        return True
    if intent != "auto" or (command.source_id and not command.document_text):
        # Older clients used the entire message for the attachment.
        return False
    message = _instructions(command.message)
    request = _REQUEST.search(message)
    return bool(request) and not _declined_or_consulting(message, request)


def continuation(db, task, command) -> bool:
    """Only the next user message may answer a specific local request for a brief."""
    if command.intent != "auto" or not db.execute("""SELECT 1 FROM agent_work WHERE task_id=? AND turn_id=?
            AND json_extract(progress,'$.awaiting_test_brief')=1""", (task["id"], task["turn_id"])).fetchone():
        return False
    message = command.message
    _check(message)
    if command.document_text:
        _check(command.document_text)
    plain = _instructions(message)
    if command.comparison or command.parallel_review or _declined_or_consulting(plain, _REQUEST.search(plain)):
        return False
    if re.search(_PREVIOUS, plain) or re.search(
            r"(?:[？?吗呢]|什么|哪些|如何|怎么办)[。！!]*$|^(?:先别|先不|不用了|取消|算了|谢谢|你好|帮我|请帮我|"
            r"模型|助手|你说|之前|上次|示例|举例|例如|比如|提示词|(?:请|先)?(?:分析|评审|讨论|解释|生成用例|设计用例))", plain):
        return False
    refs = command.resources
    if refs:
        return (all(ref.kind == "requirement" for ref in refs) and not command.source_id
                and (not command.design_id or len(refs) == 1 and command.design_id == refs[0].id))
    if command.design_id or command.document_text:
        return True
    if command.source_id or not plain.strip("□ \n\t"):
        return False
    # Recognize input-to-value readbacks with the same parser as the execution planner.
    return bool(_RULE.search(plain) or any(delegate_coverage.ui_step(line, min_actions=1)
                                           for line in message.splitlines()))


def _missing(db, task_id, turn_id):
    db.execute("""UPDATE agent_work SET progress=json_set(progress,'$.awaiting_test_brief',json('true'))
                  WHERE task_id=? AND turn_id=?""", (task_id, turn_id))
    return _MISSING


def _parse(message):
    match = _REQUEST.search(_instructions(message))
    previous = bool(match and re.search(_PREVIOUS, match.group()))
    if match:
        before = message[:match.start()].rstrip("，,；; \n")
        after = message[match.end():].lstrip("，,。；;！!：: \n")
        if before and "上述" in match.group():
            previous = False  # The requirement precedes the request in this very message.
        message = "\n".join(part for part in (before, after) if part)
    message = re.sub(r"^(?:需求(?:正文|如下|说明)?|业务规则)\s*[：:]\s*", "", message.strip())
    if re.fullmatch(rf"(?:请|这是|就是|就用|见|参考)?{_REFERENCE}[。！!]*", message):
        return "", previous or bool(re.search(_PREVIOUS, message))
    if re.fullmatch(rf"(?:请|帮我|直接)*(?:(?:分析|整理|阅读){_TARGET}|(?:设计|生成)(?:测试)?(?:用例|报告)"
                    r"|开始(?:执行|测试)?|执行|运行|测试一下|测试(?:进度|结果|状态|报告))[。！!]*", message):
        return "", previous
    return message, previous


def _check(text):
    if re.search(r"https?://|(?:账号|用户名|登录名|口令|cookie|passwd|pwd)\s*[:=：]", text, re.I):
        raise Conflict(_PRIVATE)
    try:
        cycle_runner._check_input(text)
    except ValueError:
        raise Conflict(_PRIVATE) from None


def _source(db, project, inputs, body):
    refs = inputs.get("resources", [])
    if "comparison" in inputs or len(refs) > 1 or any(r["kind"] != "requirement" for r in refs):
        raise Conflict(_MIXED)
    design, revision = inputs.get("design_id"), inputs.get("design_revision")
    source = inputs.get("source_id")
    if refs:
        if (design and design != refs[0]["id"]) or (source and not design):
            raise Conflict(_MIXED)
        design, revision = refs[0]["id"], refs[0]["revision"]
    if design:
        text, source = delegate_scope._brief(db, project, design, revision)
        original = refs[0]["data"]["requirement"] if refs else inputs["requirement"]
        if not body or body in (text, original):
            return text, source, {"design_id": design, "design_revision": revision}
    elif inputs.get("attached_document"):
        text = inputs["requirement"]
    else:
        return body, source, None
    return "\n".join(dict.fromkeys(part for part in (text, body) if part)), source, None


def _previous(db, project, task_id, rowid):
    row = db.execute("""SELECT turn_id,content FROM agent_messages
        WHERE task_id=? AND role='user' AND rowid<? ORDER BY rowid DESC LIMIT 1""", (task_id, rowid)).fetchone()
    if not row:
        return "", None, None
    turn, message = row
    inputs, progress = agent_artifacts.work(db, task_id, turn)
    if proposal := progress.get("test_proposal"):
        if proposal.get("requirements"):
            raise Conflict("上轮包含多条需求，请用 @ 重新选择本轮的需求范围。")
        pin = {key: proposal[key] for key in ("design_id", "design_revision")}
        text, source = delegate_scope._brief(db, project, **pin)
        return text, source, pin
    # An artifact decision or a tool's implicit reference cannot supply a new brief.
    if inputs.get("origin_turn") != turn or inputs.get("intent") == "delegate" or progress.get("awaiting_test_brief"):
        return "", None, None
    # Retain a user-supplied brief after an earlier design instruction. Do not
    # turn that instruction, or an assistant's generated draft, into evidence.
    parts = re.split(r"[：:\n]", message, maxsplit=1)
    if re.match(r"^(?:请|帮我)*(?:根据|按|分析|整理|生成|设计|评审)", parts[0]) and re.search(
            r"需求|文档|用例", parts[0]):
        message = parts[1].strip() if len(parts) == 2 else ""
    body, earlier = _parse(message)
    if earlier or _CONSULT.match(body) or re.search(r"[?？吗]$|^(?:请帮我|帮我|请整理)", body):
        return "", None, None
    return _source(db, project, inputs, body)


def _draft(db, project, task_id, text, source, progress):
    if len(text) > 16000:
        raise Conflict("合并后的需求超过 16000 字，请精简后再发起全程测试。")
    # Avoid attaching a new code authorization to an unrelated draft just because
    # the wording matches. A repeated upload can have a new ID for the same file.
    roots = {r[0] for r in db.execute("SELECT root_id FROM agent_sources WHERE task_id=?", (task_id,))}
    for identifier, revision in db.execute("""SELECT id,revision FROM designs WHERE project_id=?
            AND status='draft' AND mode NOT IN ('imported','delegated') AND requirement=? AND dialogue='[]'
            AND (source_id IS ? OR source_id IN (SELECT id FROM sources WHERE digest=(
                SELECT digest FROM sources WHERE id=?))) ORDER BY rowid DESC""", (project, text, source, source)):
        if set(project_context._requirement_roots(db, project, [identifier])) == roots:
            return {"design_id": identifier, "design_revision": revision}
    identifier = new_id()
    db.execute("""INSERT INTO designs(id,project_id,requirement,status,source_id)
                  VALUES(?,?,?,'draft',?)""", (identifier, project, text, source))
    progress["requirement_id"] = identifier
    return {"design_id": identifier, "design_revision": 1}


def prepare(db, task_id, turn_id) -> str:
    project = one(db, "SELECT project_id FROM agent_tasks WHERE id=?", task_id)[0]
    rowid, message = one(db, """SELECT rowid,content FROM agent_messages WHERE task_id=? AND turn_id=?
                                AND role='user'""", task_id, turn_id)
    inputs, progress = agent_artifacts.work(db, task_id, turn_id)
    # Fail the entire command on sensitive input, before it enters chat recall.
    _check(message)
    _check(inputs["requirement"])
    plain = _instructions(message)
    if inputs.get("intent") == "delegate" and _declined_or_consulting(plain, _REQUEST.search(plain)):
        return "这条消息没有明确要求执行。请关闭全程测试后继续咨询或设计用例，或补充要验证的操作和预期。"
    if db.execute("""SELECT 1 FROM agent_sources s JOIN code_roots r ON r.id=s.root_id
            WHERE s.task_id=? AND (r.active=0 OR r.project_id<>?)""", (task_id, project)).fetchone():
        raise Conflict("对话引用的代码目录已撤销，请新建对话并重新提供需求。")
    body, previous = _parse(message)
    refs = inputs.get("resources", [])
    if len(refs) > 1:
        if (previous or body or any(key in inputs for key in ("comparison", "design_id", "source_id"))
                or any(r["kind"] != "requirement" for r in refs)):
            return _MIXED
        pins = [{"design_id": ref["id"], "design_revision": ref["revision"]} for ref in refs]
        for pin in pins:
            text = delegate_scope.requirement(db, project, **pin)
            _check(text)
            delegate_store._validate_input(text)
        # Keep single-proposal display fields for old clients. Both authorization
        # endpoints verify the type and the entire selection before granting access.
        progress["test_proposal"] = pins[0] | {"requirements": pins}
        db.execute("UPDATE agent_work SET progress=? WHERE task_id=? AND turn_id=?", (encode(progress), task_id, turn_id))
        return f"已准备 {len(pins)} 条需求的批量全程测试提案，尚未执行。请核对全部需求、测试环境与权限后统一授权。"
    if previous:
        if any(key in inputs for key in ("resources", "comparison", "design_id", "source_id")):
            return _MIXED
        try:
            text, source, pin = _previous(db, project, task_id, rowid)
            if not text:
                return _missing(db, task_id, turn_id)
            _check(text)
        except Conflict as exc:
            return str(exc)
        if body and body != text:
            text, pin = text + "\n" + body, None
    else:
        try:
            text, source, pin = _source(db, project, inputs, body)
        except Conflict as exc:
            return str(exc)
    if not pin and (len(re.findall(r"\w", text)) < 4 or (_SUBJECT_ONLY.fullmatch(text) and not _RULE.search(text))):
        return _missing(db, task_id, turn_id)
    _check(text)
    delegate_store._validate_input(text)
    progress["test_proposal"] = pin or _draft(db, project, task_id, text, source, progress)
    db.execute("UPDATE agent_work SET progress=? WHERE task_id=? AND turn_id=?", (encode(progress), task_id, turn_id))
    return "全程测试提案已准备好，尚未执行。请核对需求，在本轮授权区填写测试入口、确认权限后再启动。"
