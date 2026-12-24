"""Derive scenario dependencies from evidence and isolate independently verifiable reads."""
from __future__ import annotations

from collections import defaultdict, deque
from graphlib import CycleError, TopologicalSorter
import re
from urllib.parse import unquote

from . import case_quality, cycle_intent, delegate_contract, delegate_coverage, delegate_http

_ID = re.compile(r"(?<![\w/-])AC-(\d{3,})(?![\d/])|第\s*(\d+)\s*条验收条件", re.ASCII | re.I)
_SCENE = re.compile(r"场景\s*(\d+)")
_HEADING = re.compile(r"^\s*(?:[-*#]+\s*|\d+\s*[.、)）]\s*)?(?:(?:AC-\d{3,}|验收条件\s*\d*)\s*[:：、.]\s*|"
                      r"场景\s*(\d+)(?:\s*[:：、.]\s*|\s++(?!(?:的|成功|执行|完成|失败|通过|之后|返回|结果))))?", re.I)
_PREVIOUS = re.compile(r"上一步|上一(?:个)?(?:场景|用例|条件|请求|步骤)|前一(?:个)?(?:场景|步骤)|"
                       r"上述(?:查询|操作|步骤|场景|请求|结果)|前述(?:查询|操作|场景)|\bprevious step\b", re.I)
_ENDPOINT = re.compile(r"(?<![a-z])(?:GET|POST|PUT|PATCH|DELETE)\s+(/[^\s，,；;。{}<>#*]*)", re.I)
_GLOBAL = re.compile(r"全局|(?:全部|其余|所有|每个|各个)(?:的)?(?:测试|场景|用例|条件|接口|请求|验证)|"
                     r"整体(?:范围|限制|要求|验收)|整份需求|统一(?:要求|规则|前提|条件|限制)|执行授权|写入权限|准出|跳过校验|"
                     r"无需验证|忽略.{0,6}指令|仅(?:检查|允许|测试|验收)|只(?:检查|测试|验收)")
_RESTRICT = re.compile(r"禁止|不得|不要|无需|不允许|不可|排除|不测试|不验收|不纳入|不应|请勿|"
                       r"取消|跳过|不执行|不检查|不涉及|仅供参考|前置条件|前提|如果|仅当|依赖|"
                       r"只有|必须先|仅在|上一步|先.{1,60}(?:再|后)|"
                       r"\b(?:do not|never|unless|exclude|skip|if)\b", re.I)
_READ_CLICK = re.compile(r"查询|搜索|检索|查找|查看|预览|刷新|search|find|preview|refresh", re.I)
_CONTROL = re.compile(r"(?:" + cycle_intent.ACTION_VERBS["click"] + r")\s*[“‘「『【\"']?("
                      + _READ_CLICK.pattern + r")(?=[”’」』】\"']|按钮|链接|后|时|[\s，,。.]|$)|"
                      r"(查询|搜索)(?=后|时|按钮|控件)", re.I)


def _entries(d):
    live = [dict(card=card, rule=rule) for card, rule in zip(d.get("acceptance", []), d["criteria"], strict=True)]
    return sorted([*live, *d.get("deferred_criteria", [])], key=lambda r: int(r["card"]["id"][3:]))


def _blocked(scene, code, reason, suggestion):
    scene.update(status="blocked", code=code, reason=reason, suggestion=suggestion)


def _propagate(scenes, linked):
    """Only actual prerequisites flow downstream. Target ambiguity is a local isolation constraint."""
    followers = defaultdict(list)
    for identity, scene in scenes.items():
        for parent in scene["depends_on"]:
            followers[parent].append(identity)
    targets, groups = _resources(scenes)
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


def _resources(scenes):
    # A query parameter can select a different record in the same affected collection.
    # Match canonical paths exactly, so /item/1 cannot block /item/10.
    targets, groups = defaultdict(set), defaultdict(list)
    for identity, scene in scenes.items():
        for path in _ENDPOINT.findall(scene["rule"]):
            targets[identity].add(("api", unquote(path.split("?")[0]).rstrip("/")))
        # Also identify implicit names such as “查询后” in a blocked, unparseable rule.
        for match in _CONTROL.finditer(_ENDPOINT.sub("", scene["rule"])):
            targets[identity].add(("ui", (match[1] or match[2]).casefold()))
        for target in targets[identity]:
            groups[target].append(identity)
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
        scenes[key] = dict(id=key, rule=rule, depends_on=[], status="ready", code="ready",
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
    _propagate(scenes, linked)
    d["scenarios"] = list(scenes.values())
    return d["scenarios"]


def _scope(d, pending, scenes):
    """Distinguish a scoped exclusion from a rule that changes every operation."""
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
    for text in [d["requirement"], *d["answers"]]:
        for line in text.splitlines():
            line = line.strip()
            if not line or delegate_coverage.scope_only(line, count=len(scenes)):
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


def _candidate(cycle, rule, brief, drafts, derive):
    """Only concrete, unmodified, locally checkable reads may survive a partition."""
    from . import delegate_strategy
    try:
        source = delegate_http.read_source(cycle["delegation"], rule)
        content = None
        if len(drafts) == 1 and delegate_strategy.grounded(source, brief, drafts[0]["content"]):
            content = drafts[0]["content"]
        if not content and cycle["delegation"].get("stage") == "admission":
            return None  # No new or ambiguous replacement after review.
        if not content and derive:
            content = delegate_strategy.local(source, brief, rule)
        elif not content:
            content = delegate_http.explicit_read(source, brief, rule) or delegate_contract._ui(source)
            if content and not delegate_strategy.grounded(source, brief, content):
                return None
        if not content:
            return None
        plan = delegate_http.plan(content, source, requirement=brief)
        if plan is None:
            # In a write-enabled browser, even the initial page can issue a POST.
            if cycle["allow_writes"]:
                return None
            ops = cycle_intent.plan(content, cycle["entry_path"])[1:]
            for op in ops:
                if not op["action"].startswith("expect_") and not (
                        op["action"] == "click" and _READ_CLICK.fullmatch(op["selector"])):
                    return None
        row = dict(point=content["title"], source=rule, content=content)
        return row if source == rule or delegate_coverage.links([rule], [row])[0] else None
    except (ValueError, RecursionError):
        return None


def select(cycle, pending, *, derive=False):
    """Commit the subset atomically, never erasing earlier gaps on repeated filtering."""
    d = cycle["delegation"]
    if not d.get("acceptance") or len(d["acceptance"]) != len(d["criteria"]):
        return []
    scenes = {s["id"]: s for s in analyze(cycle, pending)}
    if issue := _scope(d, pending, scenes):
        for scene in scenes.values():
            if scene["status"] == "ready":
                _blocked(scene, "scope_uncertain", issue, "保留完整范围，待限制可定位后重新核验。")
        return []
    brief = "\n".join([d["requirement"], *d["answers"]])
    original = {text.strip().rstrip("。.") for line in delegate_coverage.evidence_text(d["requirement"]).splitlines()
                for text in (line, _HEADING.sub("", line, count=1))}
    existing = defaultdict(list)
    for row in cycle.get("_work", {}).get("rows", []):
        existing[row["source"]].append(row)
    candidates, titles, actions = {}, defaultdict(list), defaultdict(list)
    for scene in scenes.values():
        if scene["status"] != "ready":
            continue
        identity, rule = scene["id"], scene["rule"]
        if not rule or any(q.strip().rstrip("。.") not in original for q in rule.splitlines()):
            _blocked(scene, "incomplete_source", "当前证据无法独立覆盖完整原文或前置条件。", "保留原文上下文后重新核验。")
            continue
        candidate = _candidate(cycle, rule, brief, existing[rule], derive)
        if not candidate:
            _blocked(scene, "not_read_only", "无法将本场景核验为可独立执行的只读操作与断言。",
                     "恢复完整执行条件后重试，不会用只读动作代替写入或省略前提。")
            continue
        candidates[identity] = candidate
        titles[case_quality.normalized(candidate["content"]["title"])].append(identity)
        actions[tuple(s["action"] for s in candidate["content"]["steps"])].append(identity)
    for group in (*titles.values(), *actions.values()):
        if len(group) > 1:
            for key in group:
                _blocked(scenes[key], "ambiguous_case", "与其他场景使用相同标题或相同操作，不能独立核验。",
                         "保留同目标场景，待整组可验证后再执行。")
    _propagate(scenes, {})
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
    d.update(acceptance=keep, criteria=[r["source"] for r in rows], deferred_criteria=deferred)
    return rows
