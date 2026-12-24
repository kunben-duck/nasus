"""Attribute rejected proposals to frozen scopes only. No model data grants access."""
from __future__ import annotations

from . import controller_plan, delegate_decisions, delegate_design, delegate_repair
from .agent_generation import ReviewObjection


def _eligible(cycle, error):
    d = cycle["delegation"]
    return (not error.unknown and not isinstance(error, ReviewObjection)
            and cycle["_work"].get("field_retry", {}).get("category") != "复核意见"
            and d.get("p7") and len(d["criteria"]) > 1 and not d.get("questions")
            and "case-repair" in cycle.get("_skills", {})
            and not delegate_repair.retry_available(d, cycle["_work"]))


def _gap(cycle, source, error, code, label):
    d = cycle["delegation"]
    ids = [c["id"] for c, r in zip(d["acceptance"], d["criteria"], strict=True) if r == source]
    if len(ids) != 1:
        raise error
    reason = label + "纠错后仍未通过 · " + str(error)[:180]
    return dict(criteria=ids, code=code, reason=reason, question=ids[0] + " · " + reason)


def _separate(cycle, node, error, reason):
    controller_plan.require(cycle, "case-repair")
    work = cycle["_work"]
    work.pop("field_retry", None)
    work.pop("feedback", None)
    if error.path:
        node.diagnostic(error.path, error.category, "isolated", reason)
    from .delegate_flow import Node
    control = Node(node.service, cycle, "controller", "局部隔离与恢复")
    delegate_repair.note(cycle["delegation"], control, reason)
    work["requires"] = [control.done("保留已完成结果，不执行未核验的建议")]


def generation(cycle, node, error, points):
    work = cycle["_work"]
    if not _eligible(cycle, error) or work.get("repair_queue") or work.get("repair"):
        raise error
    if len(points) > 1:
        if not error.path:
            raise error
        work.update(single_left=len(points), field_split=True)
        _separate(cycle, node, error, f"仅将未通过的 {len(points)} 个测试点拆开生成，其他批次不重做。")
        return
    gap = _gap(cycle, points[0]["source"], error, "generation_format", "当前测试点生成")
    work.setdefault("generation_gaps", []).append(gap)
    _separate(cycle, node, error, gap["criteria"][0] + " · 本项未纳入，继续处理其余测试点。")
    work["cursor"] += 1
    if work.get("single_left"):
        work["single_left"] -= 1
    finish_generation(node.service, cycle)


def finish_generation(service, cycle):
    work = cycle["_work"]
    if not work.get("single_left"):
        work.pop("field_split", None)
    if work["cursor"] == len(work["points"]):
        if gaps := work.pop("generation_gaps", None):
            delegate_design.partition(service, cycle, gaps)
        else:
            cycle["delegation"]["stage"] = "review"


def review(cycle, node, error, rows):
    """Split the unfinished review only. Do not accept, erase or renumber objections."""
    if not error.path or not _eligible(cycle, error):
        raise error
    work = cycle["_work"]
    parts = work.setdefault("review_parts", dict(cursor=0, reports=[]))
    if len(rows) > 1:
        parts["single_left"] = len(rows)
        _separate(cycle, node, error, f"仅将未通过的 {len(rows)} 条用例拆开复核，已复核结果保留。")
        return
    gap = _gap(cycle, rows[0]["source"], error, "review_format", "本项独立复核")
    parts.setdefault("gaps", []).append(gap)
    _separate(cycle, node, error, gap["criteria"][0] + " · 复核结果无效，保留覆盖缺口。")
    parts["cursor"] += 1
    if parts.get("single_left"):
        parts["single_left"] -= 1


def finish_review(service, cycle):
    d, work = cycle["delegation"], cycle["_work"]
    parts = work["review_parts"]
    if parts["cursor"] < len(work["rows"]):
        return False
    if gaps := parts.get("gaps"):
        # Do not roll back the last successful response when a sibling failed.
        # Keep objections attached to the original criteria, before any renumbering.
        questions = list(dict.fromkeys(q for r in parts["reports"] for q in r["issues"]))
        for report in parts["reports"]:
            for fix in report.get("repairs", []):
                source = work["rows"][fix["row"] - 1]["source"]
                ids = [c["id"] for c, rule in zip(d["acceptance"], d["criteria"], strict=True) if rule == source]
                if len(ids) != 1:
                    delegate_design.stop(d, work, "复核意见无法唯一关联到验收条件，未执行。请重新核对。")
                    return False
                reason = fix["reason"][:240]
                gaps.append(dict(criteria=ids, code="case_quality", reason=reason,
                                 question=ids[0] + " · 用例复核未通过 · " + reason))
        work.pop("review_parts")
        if questions:
            delegate_decisions.queue(d, work, questions, resume="isolated_review", gaps=gaps)
        else:
            delegate_design.partition(service, cycle, gaps)
        return False
    return True
