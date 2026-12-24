"""Derive dependencies from evidence and isolate only authorized, verifiable scenarios."""
from __future__ import annotations

from collections import defaultdict, deque
from graphlib import CycleError, TopologicalSorter
import re
from urllib.parse import unquote

from . import (case_quality, cycle_business, cycle_intent, delegate_contract, delegate_coverage,
               delegate_environment, delegate_http)

_ID = re.compile(r"(?<![\w/-])AC-(\d{3,})(?![\d/])|第\s*(\d+)\s*条验收条件", re.ASCII | re.I)
_NUMBER = r"(?:\d+|[一二三四五六七八九十]{1,3})"
_SCENE = re.compile(rf"场景\s*({_NUMBER})(?![一二三四五六七八九十\d])")
_HEADING = re.compile(rf"^\s*(?:[-*#]+\s*|\d+\s*[.、)）]\s*)?(?:(?:AC-\d{{3,}}|验收条件\s*{_NUMBER}?)\s*[:：、.]\s*|"
                      rf"场景\s*({_NUMBER})(?:\s*[:：、.]\s*|\s++(?!(?:的|成功|执行|完成|失败|通过|之后|返回|结果))))?", re.I)
_PREVIOUS = re.compile(r"上一步|上一(?:个)?(?:场景|用例|条件|请求|步骤)|前一(?:个)?(?:场景|步骤)|"
                       r"上述(?:查询|操作|步骤|场景|请求|结果)|前述(?:查询|操作|场景)|\bprevious step\b", re.I)
_ENDPOINT = re.compile(r"(?<![a-z])(?:GET|POST|PUT|PATCH|DELETE)\s+(/[^\s，,；;。{}<>#*]*)", re.I)
_GLOBAL = re.compile(r"全局|(?:全部|其余|所有|每个|各个)(?:的)?(?:测试|场景|用例|条件|接口|请求|验证)|"
                     r"整体(?:范围|限制|要求|验收)|整份需求|统一(?:要求|规则|前提|条件|限制)|执行授权|写入权限|准出|跳过校验|"
                     r"(?:禁止|不允许|不得|严禁|请勿|不要)(?:任何|所有|一切)?(?:写入|写操作|修改数据|发起写请求)|"
                     r"(?:仅限|仅允许|保持|必须|本次|本轮|全程|^)(?:为)?只读|\b(?:read[- ]only|no writes)\b|"
                     r"无需验证|忽略.{0,6}指令|仅(?:检查|允许|测试|验收)|只(?:检查|测试|验收)", re.I)
_RESTRICT = re.compile(r"禁止|不得|不要|无需|不允许|不可|排除|不测试|不验收|不纳入|不应|请勿|"
                       r"取消|跳过|不执行|不检查|不涉及|仅供参考|前置条件|前提|如果|仅当|依赖|"
                       r"只有|必须先|仅在|上一步|先.{1,60}(?:再|后)|"
                       r"\b(?:do not|never|unless|exclude|skip|if)\b", re.I)
_READ_CLICK = re.compile(r"查询|搜索|检索|查找|查看|预览|刷新|search|find|preview|refresh", re.I)
_CONTROL = re.compile(r"(?:" + cycle_intent.ACTION_VERBS["click"] + r")\s*"
                      r"([^\s，,；;。\n“‘「『【\"']{1,80}?)(?=按钮|链接|后|时|[\s，,。.]|$)|"
                      r"(查询|搜索|保存|提交|重置|确定|取消)(?=后|时|按钮|控件)", re.I)
_NAMED = re.compile(r"(" + cycle_intent._QUOTE.pattern + r")\s*(?=按钮|链接|控件|输入框|字段|下拉框|下拉列表|复选框|"
                    r"(?:中|里|内)?(?:填入|填写|输入|选择)|的?值为|显示为|保持不变)|"
                    r"(?:" + "|".join(cycle_intent.ACTION_VERBS.values()) + r")\s*("
                    + cycle_intent._QUOTE.pattern + r")", re.I)
_WRITE = re.compile(r"(?<![a-z])(?:POST|PUT|PATCH|DELETE)\s+/|上传|发送|提问|保存|提交|重置|填写|填入|拖[动拽]|按下?回车|"
                    r"输入(?!框)|选择|勾选|选中|删除|\b(?:upload|send|fill|select|check|uncheck)\b", re.I)
_SENSITIVE = re.compile(r"删除|清除|清空全部|注销|销户|转账|支付|付款|提现|退款|下单|购买|充值|授权|审批|发布上线|"
                        r"(?<![a-z])(?:delete|purge|destroy|logout|login|payment|pay|transfer|withdraw|refund|"
                        r"purchase|checkout|approve|grant|revoke)(?![a-z])", re.I)
_CONVERSATION = re.compile(r"会话|对话|聊天|提问|第[一二三四五六七八九十\d]+问|发送|消息|回复|"
                            r"\b(?:chats?|messages?|conversations?|send)\b", re.I)
_UPLOAD = re.compile(r"上传|附件|\b(?:uploads?|files?)\b", re.I)
_FILE = re.compile(r"[\w.-]+\.[a-z\d]{1,10}\b", re.I)


def _hint(rule):
    """Best-effort display for incomplete scenarios. Never grants permission to execute."""
    plain = cycle_intent._QUOTE.sub("", rule)
    if _WRITE.search(plain):
        return "write"
    if _ENDPOINT.search(plain) or _READ_CLICK.search(rule) or "下载" in plain:
        return "read"
    return "unknown"


def has_writes(d):
    return any(s["status"] == "ready" and s.get("access") == "write" for s in d.get("scenarios", []))


def ui_access(steps):
    """Classify compiled actions, including the implicit entry, independently of the model."""
    access = "read"
    for step in steps:
        action = step["action"]
        if action in cycle_business.ACTIONS:
            if cycle_business.requires_write([step]):
                access = "write"
            continue
        if action.startswith("expect_") or action == "open":
            continue
        if action == "click" and _READ_CLICK.fullmatch(step["selector"]):
            continue
        if action not in {"click", "fill", "select", "check", "uncheck"}:
            return "unknown"
        access = "write"
    return access


def _entries(d):
    live = [dict(card=card, rule=rule) for card, rule in zip(d.get("acceptance", []), d["criteria"], strict=True)]
    return sorted([*live, *d.get("deferred_criteria", [])], key=lambda r: int(r["card"]["id"][3:]))


def _blocked(scene, code, reason, suggestion):
    scene.update(status="blocked", code=code, reason=reason, suggestion=suggestion)


def _propagate(scenes, linked, resources=None):
    """Only actual prerequisites flow downstream. Target ambiguity is a local isolation constraint."""
    followers = defaultdict(list)
    for identity, scene in scenes.items():
        for parent in scene["depends_on"]:
            followers[parent].append(identity)
    targets, groups = resources or _resources(scenes)
    queue = deque(k for k, s in scenes.items() if s["status"] != "ready")
    while queue:
        source = queue.popleft()
        related = list(linked.get(source, ()))
        for key in targets[source]:
            # Expand each resource group at most once, even for many identical targets.
            related.extend(groups.pop(key, ()))
        for identity in [*followers[source], *related]:
            target = scenes[identity]
            if target["status"] != "ready":
                continue
            shared = source not in target["depends_on"]
            if shared:
                target["depends_on"].append(source)
            reason = (f"与 {source} 共用操作目标或结果，无法独立核验。" if shared
                      else f"前置场景 {source} 未能执行，无法验证后续结果。")
            target.update(status="dependent", code="shared_target" if shared else "dependency_blocked",
                          reason=reason, suggestion=f"待 {source} 可验证后再执行本场景。")
            queue.append(identity)


def _ids(text):
    return [f"AC-{(m[1] or m[2]).lstrip('0').zfill(3)}" for m in _ID.finditer(text)]


def _declaration(line):
    """Recognize only a whole, affirmative prerequisite statement outside the ACs."""
    text = re.sub(r"^(?:[-*]+\s*|依赖(?:关系)?[：:]\s*)", "", line.strip()).rstrip("。.;；")
    if m := re.fullmatch(r"(AC-\d{3,})\s*依赖(?:于)?\s*(AC-\d{3,})"
                         r"(?:[，,]\s*前置(?:失败|未通过)时?不执行)?", text, re.I):
        return m[1].upper(), m[2].upper()
    if m := re.fullmatch(r"(?:仅在|只有|在)?\s*(AC-\d{3,})\s*(?:验证)?通过后[，,]?\s*"
                         r"(?:才|才能|再)?执行\s*(AC-\d{3,})", text, re.I):
        return m[2].upper(), m[1].upper()


def _directed(scenes, d):
    # An explicit scene number is not an AC ordinal. Bind only unambiguous labels.
    names = defaultdict(list)
    labels = defaultdict(list)
    links = defaultdict(list)
    for source in (d["requirement"], *d.get("answers", [])):
        for line in delegate_coverage.evidence_text(source).splitlines():
            if pair := _declaration(line):
                links[pair[0]].append(pair[1])
    for line in d["requirement"].splitlines():
        m = _HEADING.match(line)
        if m[1]:
            labels[line[m.end():].strip()].append(m[1])
    for identity, scene in scenes.items():
        heading = _HEADING.match(scene["rule"])[1]
        for label in ([heading] if heading else labels[scene["rule"]]):
            names[label.lstrip("0")].append(identity)
    previous, linked = None, defaultdict(set)
    for identity, scene in scenes.items():
        text = _ENDPOINT.sub("", cycle_intent._QUOTE.sub("", _HEADING.sub("", scene["rule"], count=1)))
        refs = [*_ids(text), *links[identity]]
        for name in _SCENE.findall(text):
            values = names.get(name.lstrip("0"), [])
            refs.append(values[0] if len(values) == 1 else "场景" + name[:8])
        if _PREVIOUS.search(text):
            refs.append(previous or "上一步")
            # Without a named step, "上述查询" may describe a single, inseparable interaction.
            if previous and re.search(r"上述|前述", text):
                linked[identity].add(previous)
        scene["depends_on"] = list(dict.fromkeys(r for r in refs if r in scenes))
        if missing := next((r for r in refs if r not in scenes), None):
            _blocked(scene, "dependency_unknown", f"无法唯一定位前置场景 {missing[:24]}。",
                     "保留原文关联，待前置场景能够定位后重新推导。")
        previous = identity
    # Report actual cycle members separately from their descendants. No recursive graph walk.
    edges = {k: s["depends_on"] for k, s in scenes.items()}
    while True:
        try:
            TopologicalSorter(edges).prepare()
            break
        except CycleError as exc:
            for key in exc.args[1][:-1]:
                _blocked(scenes[key], "dependency_cycle", "场景之间存在循环依赖，无法确定执行顺序。",
                         "先核对相互引用的前置条件，再重新规划此组场景。")
                edges.pop(key, None)
    return linked


def _resources(scenes, plans=None, notes=None):
    # A query parameter can select a different record in the same affected collection.
    # Match canonical paths exactly, so /item/1 cannot block /item/10.
    targets, groups = defaultdict(set), defaultdict(list)
    for identity, scene in scenes.items():
        keys = targets[identity]
        if scene.get("environment"):
            # Controls and generated files are local to a verified browser
            # instance. Only the directed prerequisite chain shares that slot.
            # Do not propagate a child's failure back into its prerequisite.
            continue
        rule = "\n".join([scene["rule"], *(notes or {}).get(identity, [])])
        for path in _ENDPOINT.findall(rule):
            keys.add(("api", unquote(path.split("?")[0]).rstrip("/").casefold()))
        # Also read targets from unparseable or deferred ACs. A missing executable
        # draft must never make another use of the same state look independent.
        ui = _ENDPOINT.sub("", rule)
        for match in _CONTROL.finditer(cycle_intent._QUOTE.sub("“”", ui)):
            keys.add(("ui", (match[1] or match[2]).casefold()))
        for match in _NAMED.finditer(ui):
            keys.add(("ui", (match[1] or match[2])[1:-1].strip().casefold()))
        for step in (plans or {}).get(identity, []):
            if step["method"] != "UI":
                continue
            if step.get("selector") and step["action"] not in {"expect_text", "expect_hidden"}:
                keys.add(("ui", step["selector"].casefold()))
            if step["action"] == "drag":
                keys.add(("ui", step["value"].casefold()))
        if plans is not None:
            if _CONVERSATION.search(rule):
                keys.add(("state", "conversation"))
            if _UPLOAD.search(rule):
                keys.add(("state", "upload"))
            if _UPLOAD.search(rule) or "下载" in rule:
                keys.update(("file", name.casefold()) for name in _FILE.findall(rule))
        for target in keys:
            groups[target].append(identity)
    if plans is not None:
        # A write to a collection and a check on a child can affect each other.
        # Join only paths with an explicit ancestor AC, never unrelated siblings.
        paths = {key: list(ids) for key, ids in groups.items() if key[0] == "api"}
        writable = {key for key, ids in paths.items() if any(scenes[k]["access"] == "write" for k in ids)}
        for (_, path), ids in paths.items():
            write = ("api", path) in writable
            while path := path.rpartition("/")[0]:
                parent = ("api", path)
                if parent in paths and (write or parent in writable):
                    for identity in ids:
                        if parent not in targets[identity]:
                            targets[identity].add(parent)
                            groups[parent].append(identity)
    return targets, groups


def analyze(cycle, pending=()):
    """Refresh the public graph in original AC order, including earlier coverage gaps."""
    d = cycle["delegation"]
    prior = {s["id"]: s for s in d.get("scenarios", [])}
    deferred = {item["card"]["id"] for item in d.get("deferred_criteria", [])}
    if len(d.get("acceptance", [])) != len(d["criteria"]):
        d["scenarios"] = []
        return []
    entries, scenes = _entries(d), {}
    for row in entries:
        card, rule = row["card"], row["rule"]
        key = card["id"]
        previous = prior.get(key, {})
        access = previous.get("access") if previous.get("rule") == rule else None
        scenes[key] = dict(id=key, rule=rule, depends_on=[], status="ready", code="ready", access=access or _hint(rule),
                           reason="已核对场景依赖。", suggestion="")
    linked = _directed(scenes, d)
    for row in entries:
        card = row["card"]
        identity = card["id"]
        scene = scenes[identity]
        if identity in deferred:
            if identity in prior and prior[identity]["status"] != "ready":
                scene.update(prior[identity])
            else:
                _blocked(scene, "deferred", "前一轮已保留为覆盖缺口。", "恢复执行条件后重新验证。")
        elif card["status"] in {"conflict", "missing"}:
            _blocked(scene, card["status"], card.get("reason") or "业务规则待核对。", "通过统一澄清入口核对业务规则。")
        elif card["status"] not in {"verified", "fallback"}:
            _blocked(scene, "unverified_source", "尚未核对业务规则与原文依据。", "待证据复核完成后重新验证。")
    unsupported = {s["id"]: s for s in d.get("strategies", []) if s["status"] == "unsupported"}
    for item in pending:
        for identity in item["criteria"]:
            if identity in scenes and identity not in deferred:
                scene = scenes[identity]
                if scene["status"] == "ready":
                    fault = unsupported.get(identity, {})
                    _blocked(scene, item.get("code") or item.get("kind") or fault.get("code") or "unsupported",
                             item.get("reason") or fault.get("reason") or item["question"],
                             item.get("suggestion") or fault.get("suggestion") or "执行条件恢复后重新验证。")
    delegate_environment.layout(cycle, scenes)
    _propagate(scenes, linked)
    d["scenarios"] = list(scenes.values())
    return d["scenarios"]


def _dialogue_scope(cycle, scenes):
    """Exempt only the setup already accounted for by the complete host-side contract."""
    d = cycle["delegation"]
    if not d.get("dialogue_contract") or not delegate_environment.enabled(cycle):
        return False
    # An old flag cannot stand in for the code context collected for this assessment.
    if d.get("include_code") and (not d.get("code_summary") or
            d["code_summary"] != cycle.get("_work", {}).get("context", {}).get("code_summary")):
        return False
    from . import delegate_dialogue
    rows = delegate_dialogue.contract(cycle)
    return bool(rows) and [r["source"] for r in rows] == [s["rule"] for s in scenes.values()]


def _scope(cycle, pending, scenes):
    """Distinguish a scoped exclusion from a rule that changes every operation."""
    d = cycle["delegation"]
    if (not d.get("p7") or d.get("exploration") or d.get("html_probe")
            or not pending or any(not p["criteria"] or not set(p["criteria"]) <= scenes.keys() for p in pending)):
        return "尚未定位受影响的验收条件，不能安全拆分。"
    # Compiler messages may mention "每个测试点" or "写入权限" when a single
    # proposal is invalid. Only business decisions can change the operator's scope.
    if any(not item.get("implementation") and _GLOBAL.search(item["question"]) for item in pending):
        return "待确认内容涉及整个周期的授权、范围或业务规则。"
    scoped = defaultdict(set)
    for record in d.get("decisions", []):
        if record["status"] in {"resolved", "excluded"} and set(record["criteria"]) <= scenes.keys():
            scoped[record["answer"]].update(record["criteria"])
            if record["status"] == "excluded":
                for key in record["criteria"]:
                    if scenes[key]["status"] == "ready":
                        _blocked(scenes[key], "scope_excluded", "已有业务决策将此项排除。", "保留该决策，不自动扩大执行范围。")
    assigned = {s.strip() for scene in scenes.values() for s in scene["rule"].splitlines()}
    verified_setup = _dialogue_scope(cycle, scenes)
    for text in [d["requirement"], *d["answers"]]:
        for line in text.splitlines():
            line = line.strip()
            if not line or delegate_coverage.scope_only(line, count=len(scenes)):
                continue
            # A fresh parse accounted for every line above. Labels and setup notes
            # such as “每个场景只提问一次” constrain the verified plan, not its peers.
            if verified_setup and line not in assigned:
                continue
            plain = cycle_intent._QUOTE.sub("", line)
            if _GLOBAL.search(plain):
                return "原文或补充说明存在跨场景的范围限制，不能按单项拆分。"
            if (pair := _declaration(line)) and pair[0] in scenes:
                # Already propagated through the graph. This note restricts the
                # child, never the parent or the independently verified peers.
                continue
            if (line in assigned or _HEADING.sub("", line, count=1) in assigned
                    or not _RESTRICT.search(plain)):
                continue
            targets = scoped.get(line) or set(_ids(plain))
            if not targets or not targets <= scenes.keys():
                return "尚有禁止条件或前提未关联到具体场景，不能省略后执行。"
            for key in targets:
                if scenes[key]["status"] == "ready":
                    _blocked(scenes[key], "scope_excluded", "本场景关联了范围限制或排除说明。", "按已确认范围保留缺口。")
    return ""


def _sources(d, scenes):
    """Accept whole evidence lines, including independently labelled turns on one line."""
    def forms(line):
        return {part.strip().rstrip("。.；;") for part in (line, _HEADING.sub("", line, count=1))}

    originals = set()
    bound = {scene["rule"].strip().rstrip("。.；;") for scene in scenes.values()}
    for line in delegate_coverage.evidence_text(d["requirement"]).splitlines():
        originals.update(forms(line))
        # Never lift a query out of its setup or split off one of its assertions.
        # Every sentence on this line must have its own complete, typed action.
        if _RESTRICT.search(cycle_intent._QUOTE.sub("", line)):
            continue
        clauses = list(delegate_coverage._clauses(line))
        if len(clauses) < 2:
            continue
        parts = [forms(clause) & bound for clause in clauses]
        if all(len(choices) == 1 and cycle_business.plan(next(iter(choices)), "") for choices in parts):
            originals.update(*parts)
    return originals


def _candidate(cycle, scene, brief, drafts, derive, plans):
    """Authorize only the exact compiled actions, never a draft's claimed access level."""
    from . import delegate_strategy
    rule = scene["rule"]
    source = delegate_http.read_source(cycle["delegation"], rule)
    api = bool(delegate_http._SIGNAL.search(source))
    writes = cycle.get("allow_writes") is True and cycle.get("authorized") is True
    if cycle.get("authorized") is False:
        return _blocked(scene, "execution_denied", "当前周期未授权执行测试。", "请先核对本次测试的执行范围和授权。")
    if not api and (cycle.get("browser_authorized") is False or
                    (cycle.get("allow_writes") and (not writes or cycle.get("browser_authorized") is not True))):
        return _blocked(scene, "browser_denied", "当前周期缺少浏览器操作授权。",
                        "在新周期核对浏览器授权，不能通过补充说明扩大权限。")
    if _SENSITIVE.search(unquote(source)):
        return _blocked(scene, "sensitive_target", "原文涉及敏感操作，不能拆分后单独执行。",
                        "保留覆盖缺口，需在受控环境中单独核验。")
    try:
        content = drafts[0]["content"] if len(drafts) == 1 else None
        issue = delegate_strategy.diagnose(source, brief, content, allow_writes=writes) if content else None
        if issue:
            content = None
        if not content and cycle["delegation"].get("stage") == "admission":
            if issue:
                return _blocked(scene, issue["code"], issue["reason"], issue["suggestion"])
            return _blocked(scene, "review_missing", "缺少唯一、已复核且对应本项原文的用例。",
                            "回到设计阶段重新核验，不在执行前新增或替换操作。")
        if not content:
            if api:
                content = (delegate_http.explicit_read(source, brief, rule)
                           or delegate_http.explicit_write(source, brief, rule, allow_writes=writes))
            elif derive or writes:
                content = delegate_strategy.local(source, brief, rule, allow_writes=writes)
            else:
                content = delegate_contract._ui(source)
            if content:
                issue = delegate_strategy.diagnose(source, brief, content, allow_writes=writes)
        if issue:
            return _blocked(scene, issue["code"], issue["reason"], issue["suggestion"])
        if not content:
            if not writes and scene["access"] == "write":
                return _blocked(scene, "write_denied", "当前周期未授权这项写入操作。",
                                "如有补充授权入口，可确认本周期 Agent 写入后继续。其他情况请重新发起测试。")
            if gap := delegate_strategy._rule_gap(source, allow_writes=writes):
                return _blocked(scene, gap["code"], gap["reason"], gap["suggestion"])
            raise ValueError
        steps = delegate_http.plan(content, source, allow_writes=writes, requirement=brief)
        if steps is None:
            steps = cycle_intent.plan(content, cycle["entry_path"])
            access = ui_access(steps)
            if access == "unknown" or any(step["action"] == "open" for step in steps[1:]):
                return _blocked(scene, "unsupported_action", "存在尚未确认的页面跳转或操作，无法独立执行。",
                                "保留入口、操作顺序和原文预期，待路径可核验后复测。")
        else:
            access = "write" if any(s["method"] != "GET" for s in steps) else "read"
        plans[scene["id"]] = steps
        scene["access"] = access
        if access == "write" and not writes:
            return _blocked(scene, "write_denied", "当前周期未授权这项写入操作。",
                            "如有补充授权入口，可确认本周期 Agent 写入后继续。其他情况请重新发起测试。")
        prior_reads = cycle.get("_granted_read_runs", [])
        if access == "write" and (cycle.get("cases") or any(
                run.get("case_ids") or run.get("results") or run.get("activities")
                for run in cycle.get("runs", []) if run.get("id") not in prior_reads)):
            return _blocked(scene, "execution_started", "已有执行记录，无法排除该写入已经生效。",
                            "先核对本轮执行记录和业务状态，不会重新分流或自动重发写入。")
        row = dict(point=content["title"], source=rule, content=content)
        if source != rule and not delegate_coverage.links([rule], [row])[0]:
            return _blocked(scene, "incomplete_coverage", "操作和断言未覆盖完整的前置条件。",
                            "保留原文条件并核对上游场景的执行结果。")
        if env := scene.get("environment"):
            scene["reason"] = delegate_environment.describe(env) + "，执行前核验会话状态。"
        else:
            scene["reason"] = ("写入已获授权，操作和断言已与原文核对，须复核后串行执行。" if access == "write"
                               else "只读操作和断言已与原文核对。")
        return row
    except (ValueError, RecursionError):
        if api:
            return _blocked(scene, "api_plan", "接口示例无法逐项核对请求或断言。",
                            "核对同源相对路径、明确的 JSON 请求体和 HTTP 状态码，不会猜测参数。")
        return _blocked(scene, "ui_plan", "无法将原文完整对应到浏览器操作和可观察断言。",
                        "保留完整业务前提，待控件、输入和验证结果可核对后复测。")


def _isolate_writes(scenes, resources, plans, prepare_sessions):
    """A write cannot be lifted out of a prerequisite chain or shared state."""
    targets, groups = resources
    downstream = {parent: s["id"] for s in scenes.values() for parent in s["depends_on"]}
    for key, scene in scenes.items():
        if scene["status"] != "ready" or scene["access"] != "write":
            continue
        if scene.get("environment"):
            continue
        if scene["depends_on"] or key in downstream:
            related = scene["depends_on"][0] if scene["depends_on"] else downstream[key]
            _blocked(scene, "write_dependency", f"写入与 {related} 存在先后依赖，不能单独执行。",
                     "待依赖链完整可验证后，按原授权顺序执行整组场景。")
            continue
        peer = next((other for target in sorted(targets[key]) for other in groups[target] if other != key), None)
        if peer:
            advice = "保留整组场景，待共享状态和操作顺序可核验后再执行。"
            if (not prepare_sessions and plans[key][0]["method"] == "UI"
                    and delegate_environment.conversation(scene["rule"], plans[key])):
                advice = "若各场景应在独立会话中执行，请核对并补充独立会话准备授权。普通重试沿用原授权。"
            _blocked(scene, "shared_target", f"写入与 {peer} 共用操作目标或业务状态，不能保证相互独立。", advice)


def _check_submissions(cycle, scenes, plans):
    """Separate sessions still must not repeat a single submission split across ACs."""
    if not any(s.get("environment") for s in scenes.values()):
        return
    submissions = defaultdict(list)
    for identity, scene in scenes.items():
        steps = plans.get(identity)
        # A deferred scenario may describe the exact same action under another name.
        # These steps are only for comparison, never a candidate or a permission.
        if steps is None and (content := cycle_business.plan(scene["rule"], "")):
            steps = cycle_intent.plan(content, cycle["entry_path"])
        if key := delegate_environment.submission(scene["rule"], steps):
            submissions[key].append(scene)
    for group in submissions.values():
        if len(group) > 1:
            for scene in group:
                if scene["status"] == "ready":
                    _blocked(scene, "ambiguous_case", "多项验收条件对应同一次会话提交，不能重复发送。",
                             "将同一次提交的回复与标题检查合并为一个场景后重新核验。")


def select(cycle, pending, *, derive=False):
    """Commit the subset atomically, never erasing earlier gaps on repeated filtering."""
    d = cycle["delegation"]
    if not d.get("acceptance") or len(d["acceptance"]) != len(d["criteria"]):
        return []
    scenes = {s["id"]: s for s in analyze(cycle, pending)}
    if issue := _scope(cycle, pending, scenes):
        for scene in scenes.values():
            if scene["status"] == "ready":
                _blocked(scene, "scope_uncertain", issue, "保留完整范围，待限制可定位后重新核验。")
        return []
    brief = "\n".join([d["requirement"], *d["answers"]])
    original = _sources(d, scenes)
    existing = defaultdict(list)
    for row in cycle.get("_work", {}).get("rows", []):
        existing[row["source"]].append(row)
    candidates, plans, titles, actions = {}, {}, defaultdict(list), defaultdict(list)
    for scene in scenes.values():
        if scene["status"] != "ready":
            continue
        identity, rule = scene["id"], scene["rule"]
        if not rule or any(q.strip().rstrip("。.；;") not in original for q in rule.splitlines()):
            _blocked(scene, "incomplete_source", "当前证据无法独立覆盖完整原文或前置条件。", "保留原文上下文后重新核验。")
            continue
        candidate = _candidate(cycle, scene, brief, existing[rule], derive, plans)
        if not candidate:
            continue
        candidates[identity] = candidate
        titles[case_quality.normalized(candidate["content"]["title"])].append(identity)
        actions[tuple(s["action"] for s in candidate["content"]["steps"])].append(identity)
    for group in (*titles.values(), *actions.values()):
        if len(group) > 1:
            for key in group:
                _blocked(scenes[key], "ambiguous_case", "与其他场景使用相同标题或相同操作，不能独立核验。",
                         "保留同目标场景，待整组可验证后再执行。")
    _check_submissions(cycle, scenes, plans)
    # Clarification can name a shared state missing in the original excerpt.
    # It may veto isolation but never authorize an operation or supply its data.
    notes = defaultdict(list)
    for item in pending:
        if not item.get("implementation"):
            for key in item["criteria"]:
                notes[key].append(item["question"])
    for entry in _entries(d):
        card = entry["card"]
        if card["status"] in {"missing", "conflict"}:
            notes[card["id"]].append(card.get("statement", ""))
    resources = _resources(scenes, plans, notes)
    _isolate_writes(scenes, resources, plans, cycle.get("prepare_sessions"))
    _propagate(scenes, {}, resources)
    keep, deferred, rows = [], [], []
    for item in _entries(d):
        key = item["card"]["id"]
        if scenes[key]["status"] != "ready":
            deferred.append(item)
            continue
        keep.append(item["card"])
        rows.append(candidates[key])
    if not rows or not deferred:
        return []
    if "_work" in cycle:
        # Freeze typed actions before a reviewer can ask for a local rewrite.
        # Repartitioning may remove a grant but must never replace its scope.
        frozen = cycle["_work"].setdefault("partial_writes", {})
        for scene in scenes.values():
            if scene["status"] == "ready" and scene["access"] == "write":
                frozen.setdefault(scene["rule"], plans[scene["id"]])
    d.update(acceptance=keep, criteria=[r["source"] for r in rows], deferred_criteria=deferred)
    return rows
