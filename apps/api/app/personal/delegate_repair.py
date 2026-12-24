"""Local planning and bounded repairs before a delegated cycle can publish anything."""
from __future__ import annotations

import re

from . import (case_quality, cycle_intent, delegate_checks as checks, delegate_coverage, delegate_evidence,
               delegate_http, planning, provider)
from .design import Case

# Per clarified brief. Each format failure gets one retry at most, and a
# targeted repair goes through the whole review again, never straight to admission.
MAX_FORMAT_RETRIES = 3
MAX_REPAIR_POINTS = 3
SEMANTIC_BATCH = 8
RETRY_OUTPUT_LIMIT = 8192


def note(d, node, text):
    d["repairs"].append(text)
    node.output(text)


def _retry_key(d, work):
    stage = d["stage"]
    if review := work.get("clarify"):
        return "clarify:" + review["remaining"][0]["id"]
    if pending := work.get("strategy", {}).get("remaining"):
        return "strategy:" + pending[0]["id"]
    if work.get("semantic", {}).get("remaining"):
        return "semantic:" + work["semantic"]["remaining"][0]
    if stage == "review" and "review_parts" in work:
        parts = work["review_parts"]
        prefix = "review:single" if parts.get("single_left") else "review"
        return f"{prefix}:{parts['cursor']}:{int(bool(work.get('repaired')))}"
    if stage == "generation" and work.get("repair"):
        return f"repair:{work['repair_index']}" if work.get("repair_index") else "repair"
    if stage == "admission":
        return f"admission:{len(work['plans'])}"
    if stage == "generation" and work.get("field_split") and work.get("single_left"):
        return f"generation:single:{work['cursor']}"
    return f"generation:{work['cursor']}" if stage == "generation" else stage


def _budget(key):
    # Preserve the original shared design budget, with separate bounded
    # allowances for additional batches, the targeted batch and UI compilation.
    if key.startswith(("review:", "repair:", "strategy:", "generation:single:")):
        return key
    if key == "repair" or key.startswith("admission:"):
        return key.partition(":")[0]
    if key.startswith("generation:") and key != "generation:0":
        return "additional"
    return "design"


def retry_available(d, work):
    if not d.get("p6"):
        return False
    tried = work.get("retried", [])
    key = _retry_key(d, work)
    return key not in tried and sum(_budget(prior) == _budget(key) for prior in tried) < MAX_FORMAT_RETRIES


def compact_retry(d, work, error=None):
    """Change only the unfinished request. Keep global review and targeted repairs intact."""
    stage = d["stage"]
    split = False
    if work.get("clarify"):
        hint = "仅返回本批问题的复核结果，每项保留编号、证据和简短理由。"
    elif design := work.get("strategy"):
        if len(design["remaining"]) > 1 and not design.get("single"):
            design["single"] = split = True
        hint = "每个验收编号只给出一项设计，保留操作和逐字原文断言。"
    elif pending := work.get("semantic"):
        if len(pending["remaining"]) > 1 and not pending.get("single_left"):
            pending["single_left"] = min(SEMANTIC_BATCH, len(pending["remaining"]))
            split = True
        hint = "按编号逐项核对，简述理由，保留必要的原文证据和冲突。"
    elif stage == "generation":
        if not work.get("repair") and not work.get("single_left"):
            size = min(planning.BATCH_SIZE, len(work["points"]) - work["cursor"])
            if size > 1:
                work["single_left"] = size
                split = True
        hint = "每点优先生成一条完整用例，保留全部必要步骤和原文断言。"
    else:
        hint = {
            "analysis": "摘要和风险各用短句，逐项保留原文依据和必须澄清的问题。",
            "planning": "优先引用已复核的条件编号，简写标题和理由，保留全部场景。",
            "review": "逐条复核所有用例，只列出问题与修正项，摘要用一句话。",
            "admission": "仅返回完整 steps，保留全部原操作、输入和断言。",
        }[stage]
    feedback = "上次输出被截断。请返回紧凑的完整 JSON，不输出解释或缩进。" + hint
    if work.get("repair_feedback"):
        feedback += "\n" + work["repair_feedback"]
    work["feedback"] = feedback
    if split:
        return "将未完成的本批拆为逐项处理，保留已完成结果"
    # A smaller gateway or context limit cannot be fixed by requesting more tokens.
    if error and error.used == error.limit and error.limit < RETRY_OUTPUT_LIMIT:
        work["output_limit"] = RETRY_OUTPUT_LIMIT
        return f"改用紧凑格式，本次重试的输出上限提高到 {RETRY_OUTPUT_LIMIT} Token"
    return "保留完整范围，改用紧凑格式重新请求"


def format_retry(d, work, error):
    """Schedule for the next checkpoint, so pause/restart and stale checks still apply."""
    if error.unknown or not retry_available(d, work):
        return False
    work.setdefault("retried", []).append(_retry_key(d, work))
    if isinstance(error, provider.OutputTruncated):
        return True
    # A malformed response to a targeted request must not erase the original
    # reviewer's instruction for this group.
    feedback = str(error)
    if work.get("repair"):
        feedback += "\n" + work.get("repair_feedback", "")
    work["feedback"] = feedback[:300]
    return True


def _reuse(work, rows, points):
    """Only reuse exact point groups after fresh analysis and planning."""
    cache = work.pop("cache", None)
    if not cache or cache["context"] != work["context"]:
        return points
    pending = []
    for point in points:
        matches = [row for row in cache["rows"] if row["point"] == point["title"]
                   and row["source"] == point["source"] and not (row.get("case_id") or row.get("based_on"))]
        if matches:
            rows.extend(matches)
        else:
            pending.append(point)
    return pending


def _literal_row(context, title, rule, draft_content):
    """Reuse only a pinned case with the same operation group and full assertion."""
    from . import cycle_business
    draft = dict(point=title, source=rule, content=draft_content)
    exact = cycle_business.draft(rule) is not None
    for ref in context["history"]:
        content = ref["content"]
        if (not ref.get("confirmed") or content["precondition"].strip() or len(content["steps"]) != 1
                or content["steps"][0]["action"] != draft_content["steps"][0]["action"]):
            continue
        candidate = dict(source=rule, content=content)
        if ((not exact or content["steps"] == draft_content["steps"])
                and not case_quality.evidence_issues(candidate) and delegate_coverage.links([rule], [candidate])[0]):
            return dict(**candidate, point=content["title"], case_id=ref["case_id"],
                        revision=ref["revision"], design_revision=ref["design_revision"])
        # Changed contract. Keep its provenance without modifying the old case.
        draft.setdefault("based_on", dict(case_id=ref["case_id"], revision=ref["revision"]))
    return draft


def plan_independent(d, work, drafts):
    from . import delegate_dependencies
    if d.get("deferred_criteria") and delegate_dependencies.has_writes(d):
        # Review the exact recovered scope. Do not substitute other historical actions.
        _prepared(d, work, drafts, [])
        return
    rows = [_literal_row(work["context"], row["point"], row["source"], row["content"])
            if len(row["content"]["steps"]) == 1 else row for row in drafts]
    _prepared(d, work, rows, [])


def explicit_ui_plan(d):
    """Plan locally only if every line is a complete action group or an explanatory reply."""
    if not d.get("p6") or d["questions"] or not d["criteria"]:
        return None
    notes = set(delegate_coverage.scope_notes(d["answers"]))
    lines = [line.strip() for text in [d["requirement"], *d["answers"]] if text not in notes
             for line in text.splitlines() if line.strip()]
    # Semantic review may have linked a separate action and result. Compare all
    # physical lines, but keep the reviewed grouping in the generated source.
    covered = [line.strip() for rule in d["criteria"] for line in rule.splitlines() if line.strip()]
    if (sorted(line.rstrip("。") for line in lines) != sorted(line.rstrip("。") for line in covered)
            or not all(delegate_coverage.ui_step(rule, min_actions=1) for rule in d["criteria"])):
        return None
    # _group_ui matches the entire action group against pinned history. An
    # older case for only the first click is not a candidate for revision.
    return dict(points=[dict(title=r, source=r) for r in d["criteria"]], reuse=[], revisions=[], questions=[])


def _group_ui(d, work, rows, points, node, *, literal):
    """Keep a chain in one browser context. It still goes through both reviews and admission."""
    # A standalone click with its own assertion must not be merged into an
    # older case whose first click matches but whose remaining actions differ.
    from . import delegate_acceptance
    grouped = delegate_acceptance.sources(d) if d.get("p7") else {}
    sequences = [(rule, step) for rule in d["criteria"]
                 if (step := delegate_coverage.ui_step(rule, min_actions=1 if literal or rule in grouped else 2))]
    if not sequences:
        return rows, points
    independent = {c.strip(" 。") for c in d["criteria"]}
    notes = delegate_coverage.scope_fragments(d["answers"])

    def keep(item):
        source = item["source"].strip(" 。")
        if source in notes:
            return False
        return source in independent or not any(delegate_coverage.fragment_of(source, rule) for rule, _ in sequences)

    rows = [r for r in rows if keep(r)]
    points = [p for p in points if keep(p)]
    for rule, step in sequences:
        exact = [p for p in points if p["source"].strip(" 。") == rule.strip(" 。")]
        points = [p for p in points if p not in exact]
        if any(r["source"].strip(" 。") == rule.strip(" 。") for r in rows):
            continue
        title = exact[0]["title"] if exact else rule
        content = dict(title=title, precondition="", steps=[step])
        rows.append(_literal_row(work["context"], title, rule, content))
        note(d, node, "已按原文将操作与对应断言合为一条用例 · " + title[:120])
    return rows, points


def plan(d, work, brief, plan, node, *, literal=False):
    """Reconcile new points and approved reuse with the independent checklist."""
    rows = checks.historical(plan, work["context"])
    points = list(plan["points"])
    if d.get("p6") and not plan["questions"]:
        from . import cycle_business, delegate_strategy
        rows, points = _group_ui(d, work, rows, points, node, literal=literal)
        # A title alone does not prove that a terse business trigger is executable.
        inferred = {r for r in d["criteria"] if delegate_strategy.needs_design(r)}
        # A historical generic click or a static text check cannot substitute for
        # a file, a round-trip response or a comparison with the original state.
        dynamic = {r for r in inferred if cycle_business.draft(r)}
        rows = [r for r in rows if r["source"] not in dynamic]
        points = [p for p in points if p["source"] not in inferred]
        gaps = []
        for i, rule in enumerate(d["criteria"], 1):
            if checks.covers(rule, [*rows, *points]):
                continue
            if len(rule) > 2000:
                raise checks.NeedsInput("有未覆盖的验收条件，请拆分需求或明确测试范围。")
            title = f"补充验证 · 条件 {i}"
            read = delegate_http.explicit_read(delegate_http.read_source(d, rule), brief, title)
            if read:
                # Still needs evidence, reviewer approval, and the same plan
                # validation as every model-generated or reused case.
                row = _literal_row(work["context"], title, rule, read)
                rows.append(row)
                action = "已复用匹配的已确认用例" if row.get("case_id") else "已按原文明示的 GET 请求与断言补齐用例"
                note(d, node, f"条件 {i} 漏测，{action}。")
            else:
                card = d["acceptance"][i - 1] if d.get("p7") else dict(id=f"AC-{i:03d}", statement=rule)
                gaps.append(dict(id=card["id"], rule=rule, statement=card["statement"]))
        if gaps:
            work["strategy"] = dict(remaining=gaps, unresolved=[], objections=[], revisited=[])
            note(d, node, "单独推导未覆盖条件的操作与断言 · " + "、".join(g["id"] for g in gaps))
    _prepared(d, work, rows, points, node)


def _prepared(d, work, rows, points, node=None):
    d["points"] = [p["title"] for p in points] + [r["point"] for r in rows]
    pending = _reuse(work, rows, points)
    if len(pending) < len(points):
        note(d, node, f"澄清后保留 {len(points) - len(pending)} 个未变化测试点的草稿，将重新复核。")
    d["reused"] = sum(bool(r.get("case_id")) for r in rows)
    d["generated"] = len(rows) - d["reused"]
    work.update(points=pending, rows=rows, cursor=0)


def _reference(expected, card, cards, source):
    """Only a complete, unique identifier or reviewed label can name the bound rule."""
    if re.fullmatch(r"AC-[0-9]+", expected):
        return expected == card["id"]
    # Labels with their own concrete values or negation must pass the real
    # assertion comparison instead of relying on a reviewer's interpretation.
    if (delegate_evidence.anchors_changed(expected, []) or cycle_intent._NEGATIVE.search(source)
            or cycle_intent._NEGATIVE.search(expected) or re.search(r"[不未否]|拒绝|禁止", expected)):
        return False
    return (card["status"] == "verified" and card["statement"] == expected
            and sum(c["statement"] == expected for c in cards) == 1)


def _read_matches(content, source, brief, canonical, status_only):
    """Compare the complete typed request, including JSON types and the original path."""
    step, = content["steps"]
    expected = step["expected"]
    # The reviewer already requested a new draft for this point. If the model
    # still returned just the correct status, restore the omitted explicit field.
    if status_only:
        request, = delegate_http.plan(canonical, source, requirement=brief)
        return bool(request["field"]) and request["status"] == int(status_only[1])
    # Normalize just the order of two complete clauses, then run the standard
    # request validator. No string replacement inside JSON values.
    if match := re.fullmatch(r"(.+?)(?:[，,]|且|并且)\s*(HTTP\s+[2-4][0-9]{2})[。.]?", expected, re.I):
        step["expected"] = f"{match[2]}，{match[1]}"
    return bool(delegate_http.plan(content, source, requirement=brief))


_ENVIRONMENT = re.compile(
    r"(?:无|无特殊(?:要求|前置条件)|(?:系统)?已授权(?:访问)?(?:测试)?入口|"
    r"(?:被测|目标|测试)?(?:环境|服务|系统|接口)(?:已启动|已就绪|可用|正常运行|可正常访问|可访问)|"
    r"已打开(?:授权|测试)?入口(?:页面)?)[。.]?")


def restore_expectation(context, case, source, label):
    """Rebuild a single grounded read-only assertion before the ordinary evidence check."""
    rules, cards = context["repair_sources"], context["repair_cards"]
    if len(case.steps) != 1 or rules.count(source) != 1:
        return
    step, = case.steps
    if condition := case.precondition.strip():
        # A model sometimes echoes the authorization or assumes the service is
        # available. Never delete a user condition or a real setup operation.
        brief = context["requirement"]
        if (not _ENVIRONMENT.fullmatch(condition) or condition.rstrip("。.") in brief
                or source not in brief.splitlines()):
            return
        read = delegate_http.explicit_read(source, brief, case.title)
        if not read or read["steps"][0]["action"] != step.action:
            return
        case.precondition = ""
        context["corrections"].append(f"{label}，已去除模型附加的环境说明，按原文核对 GET 请求。")
    status_only = context["targeted"] and re.fullmatch(r"HTTP\s+([2-4][0-9]{2})[。.]?", step.expected, re.I)
    if not status_only and (case_quality.quoted(step.expected, source)
                            or delegate_evidence.locate(source, step.expected)):
        return  # Preserve literal excerpts and the existing typography-only repair.
    card = cards[rules.index(source)]
    reference = _reference(step.expected, card, cards, source)
    brief = context["requirement"]
    try:
        if read := delegate_http.explicit_read(source, brief, case.title):
            original, = read["steps"]
            if step.action != original["action"]:
                return
            if not reference and not _read_matches(case.model_dump(), source, brief, read, status_only):
                return
        elif original := delegate_coverage.ui_step(source, min_actions=1):
            if step.action != original["action"]:
                return
            if not reference and (cycle_intent.plan(case.model_dump(), "/")
                                  != cycle_intent.plan(dict(steps=[original]), "/")):
                return
        else:
            return
    except (ValueError, RecursionError):
        return  # Any discrepancy must face the unchanged strict quotation check.
    if not case_quality.quoted(original["expected"], source) or step.expected == original["expected"]:
        return
    step.expected = original["expected"]
    context["corrections"].append(f"{label}，第 1 步已按 {card['id']} 的原文恢复完整预期，等待整体复核。")


def split_read_assertions(rows, brief):
    """Fix one unambiguous formatting error without inferring missing assertions."""
    count = 0
    for row in rows:
        content = row["content"]
        if row.get("case_id") or row.get("based_on") or len(content["steps"]) != 1:
            continue
        step = content["steps"][0]
        if step["expected"].strip().rstrip("。.") != row["source"].strip().rstrip("。."):
            continue
        canonical = delegate_http.explicit_read(row["source"], brief, content["title"])
        if not canonical or canonical["steps"][0]["action"] != step["action"]:
            continue
        content["steps"] = canonical["steps"]
        count += 1
    return count


def local_issues(d, rows):
    """Find localized defects before asking the reviewer to check the full scope."""
    checks.coverage(d["criteria"], rows)
    issues = []
    previous = []
    for i, row in enumerate(rows):
        case = Case.model_validate(row["content"])
        try:
            case_quality.check_batch([case], previous)
        except ValueError as exc:
            issues.append((i, str(exc)))
        if errors := case_quality.evidence_issues(row):
            issues.append((i, errors[0]))
        previous.append(case)
    links = delegate_coverage.links(d["criteria"], rows)
    for i, (rule, refs) in enumerate(zip(d["criteria"], links, strict=True), 1):
        if refs:
            continue
        related = [j for j, row in enumerate(rows)
                   if rule.strip(" 。；;.") in row["source"] or row["source"].strip(" 。；;.") in rule]
        if not related:
            raise checks.NeedsInput(f"第 {i} 条验收条件没有对应的断言，请核对操作与预期。")
        issues.extend((j, f"第 {i} 条验收条件缺少对应的操作和具体断言") for j in related)
    return issues


def target(d, work, issues, node):
    """Queue only invalid groups, preserving their review feedback across batches."""
    groups = {}
    historical = False
    for index, reason in issues:
        row = work["rows"][index]
        if row.get("case_id") or row.get("based_on"):
            historical = True
        groups.setdefault((row["point"], row["source"]), reason[:240])
    if historical:
        d["questions"].append("历史用例或修订需要核对。" + issues[0][1][:250])
    elif work.get("repaired"):
        d["questions"].append("局部纠错后仍需核对。" + issues[0][1][:250])
    if d["questions"]:
        # The rejected points cannot enter the clarification cache, even if
        # their original titles and source fragments stay exactly the same.
        work["rejected"] = list(groups)
        work["requires"] = [node.done("未通过用例质量检查，保留问题与原始依据")]
        return
    names = [p for p, _ in groups]
    work["repair_queue"] = [dict(title=title, source=source, reason=reason)
                            for (title, source), reason in groups.items()]
    work["repair_index"] = 0
    next_repair(work)
    work["repaired"] = True
    d["stage"] = "generation"
    note(d, node, "局部重新生成 " + "、".join(names)[:200] + "，其余用例保留，随后整体复核。")
    work["requires"] = [node.done("已定位需修正的测试点")]


def next_repair(work):
    if not work.get("repair_queue"):
        return False
    queue = work["repair_queue"]
    batch = queue[:MAX_REPAIR_POINTS]
    del queue[:len(batch)]
    work["repair"] = [dict(title=item["title"], source=item["source"]) for item in batch]
    work["feedback"] = "仅按原文重新生成以下测试点，保留所有要求。\n" + "\n".join(
        f"第 {i} 点：{item['reason']}" for i, item in enumerate(batch, 1))
    work["repair_feedback"] = work["feedback"]
    return True


def merge(work, points, result):
    replacements = {(p["title"], p["source"]): [
        dict(point=p["title"], source=p["source"], content=case) for case in cases]
        for p, cases in zip(points, result, strict=True)}
    added = [row for group in replacements.values() for row in group]
    merged = []
    for row in work["rows"]:
        key = row["point"], row["source"]
        if work.get("repair") and key in replacements and not (row.get("case_id") or row.get("based_on")):
            merged.extend(replacements[key])
            replacements[key] = []
        else:
            merged.append(row)
    merged.extend(row for group in replacements.values() for row in group)
    work["rows"] = merged
    work.pop("repair_feedback", None)
    return added


def bind(d, rows, refs):
    """Freeze original assertion indices only after all content has passed review."""
    checks_by_rule = delegate_coverage.links(d["criteria"], rows)
    if not checks_by_rule or not all(checks_by_rule):
        raise checks.NeedsInput("验收条件仍有未绑定的断言，不能开始测试。")
    d["coverage"] = [
        dict(criterion=rule, checks=[dict(case_id=refs[item["row"]].case_id, step=item["step"])
                                     for item in matches])
        for rule, matches in zip(d["criteria"], checks_by_rule, strict=True)]
