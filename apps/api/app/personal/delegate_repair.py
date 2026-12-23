"""Local planning and bounded repairs before a delegated cycle can publish anything."""
from __future__ import annotations

import re

from . import case_quality, delegate_checks as checks, delegate_coverage, delegate_http
from .design import Case

# Per clarified brief. Each format failure gets one retry at most, and a
# targeted repair goes through the whole review again, never straight to admission.
MAX_FORMAT_RETRIES = 3
MAX_REPAIR_POINTS = 3


def note(d, node, text):
    d["repairs"].append(text)
    node.output(text)


def _retry_key(d, work):
    stage = d["stage"]
    if work.get("semantic", {}).get("remaining"):
        return "semantic:" + work["semantic"]["remaining"][0]
    return f"generation:{work['cursor']}" if stage == "generation" else stage


def retry_available(d, work):
    tried = work.get("retried", [])
    return (d.get("p6") and not work.get("repair") and _retry_key(d, work) not in tried
            and len(tried) < MAX_FORMAT_RETRIES)


def format_retry(d, work, error):
    """Schedule for the next checkpoint, so pause/restart and stale checks still apply."""
    if error.unknown or not retry_available(d, work):
        return False
    work.setdefault("retried", []).append(_retry_key(d, work))
    work["feedback"] = str(error)[:300]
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
    draft = dict(point=title, source=rule, content=draft_content)
    for ref in context["history"]:
        content = ref["content"]
        if (not ref.get("confirmed") or content["precondition"].strip() or len(content["steps"]) != 1
                or content["steps"][0]["action"] != draft_content["steps"][0]["action"]):
            continue
        candidate = dict(source=rule, content=content)
        if not case_quality.evidence_issues(candidate) and delegate_coverage.links([rule], [candidate])[0]:
            return dict(**candidate, point=content["title"], case_id=ref["case_id"],
                        revision=ref["revision"], design_revision=ref["design_revision"])
        # Changed contract. Keep its provenance without modifying the old case.
        draft.setdefault("based_on", dict(case_id=ref["case_id"], revision=ref["revision"]))
    return draft


def plan_independent(d, work, drafts):
    rows = [_literal_row(work["context"], row["point"], row["source"], row["content"]) for row in drafts]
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
        rows, points = _group_ui(d, work, rows, points, node, literal=literal)
        missing = []
        for i, rule in enumerate(d["criteria"], 1):
            if checks.covers(rule, [*rows, *points]):
                continue
            if len(rows) + len(points) >= 50 or len(rule) > 2000:
                raise checks.NeedsInput("有未覆盖的验收条件，请拆分需求或明确测试范围。")
            title = f"补充验证 · 条件 {i}"
            read = delegate_http.explicit_read(rule, brief, title)
            if read:
                # Still needs evidence, reviewer approval, and the same plan
                # validation as every model-generated or reused case.
                row = _literal_row(work["context"], title, rule, read)
                rows.append(row)
                action = "已复用匹配的已确认用例" if row.get("case_id") else "已按原文明示的 GET 请求与断言补齐用例"
                note(d, node, f"条件 {i} 漏测，{action}。")
            elif re.search(r"点击|填写|输入|选择|打开|勾选|清空|访问|\b(?:click|fill|open|select|GET|POST|PATCH|PUT)\b",
                           rule, re.I):
                points.append(dict(title=title, source=rule))
                note(d, node, f"条件 {i} 未纳入计划，已从需求原文补入测试点。")
            else:
                missing.append(f"第 {i} 条验收条件缺少可执行步骤，请明确操作与预期。")
        d["questions"].extend(missing)
    if len(rows) + len(points) > 50:
        raise checks.NeedsInput("生成范围超过 50 条，请拆分需求或明确本轮范围。")
    _prepared(d, work, rows, points, node)


def _prepared(d, work, rows, points, node=None):
    d["points"] = [p["title"] for p in points] + [r["point"] for r in rows]
    pending = _reuse(work, rows, points)
    if len(pending) < len(points):
        note(d, node, f"澄清后保留 {len(points) - len(pending)} 个未变化测试点的草稿，将重新复核。")
    d["reused"] = sum(bool(r.get("case_id")) for r in rows)
    d["generated"] = len(rows) - d["reused"]
    work.update(points=pending, rows=rows, cursor=0)


def split_read_assertions(rows, brief):
    """Fix one unambiguous formatting error without inferring missing assertions."""
    count = 0
    for row in rows:
        content = row["content"]
        if (row.get("case_id") or row.get("based_on") or content["precondition"].strip()
                or len(content["steps"]) != 1):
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
    """Discard only invalid draft groups. Regenerate at most one short batch."""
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
    elif len(groups) > MAX_REPAIR_POINTS:
        d["questions"].append("需调整的测试点超过单批上限，请核对需求。" + issues[0][1][:200])
    if d["questions"]:
        # The rejected points cannot enter the clarification cache, even if
        # their original titles and source fragments stay exactly the same.
        work["rejected"] = list(groups)
        work["requires"] = [node.done("已标记待重新生成的测试点，等待补充信息")]
        return
    names = [p for p, _ in groups]
    work["repair"] = [dict(title=name, source=source) for name, source in groups]
    work["feedback"] = "仅按原文重新生成以下测试点，保留所有要求。\n" + "\n".join(
        f"第 {i} 点：{reason}" for i, reason in enumerate(groups.values(), 1))
    work["repaired"] = True
    d["stage"] = "generation"
    note(d, node, "局部重新生成 " + "、".join(names)[:200] + "，其余用例保留，随后整体复核。")
    work["requires"] = [node.done("已定位需修正的测试点")]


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
    if len(merged) > 50:
        raise checks.NeedsInput("生成范围超过 50 条，请拆分需求或明确本轮范围。")
    work["rows"] = merged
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
