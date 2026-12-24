"""Checkpointed design completion. Only grounded cases may join the ordinary review."""
from __future__ import annotations

import re

from . import (controller_plan, cycle_intent, delegate_checks as checks, delegate_decisions as decisions,
               delegate_http, delegate_preflight, delegate_repair as repair, delegate_store, delegate_strategy as strategy)


def _node(service, cycle, role, label):
    from .delegate_flow import Node
    return Node(service, cycle, role, label)


def _record(d, record):
    rows = d.setdefault("strategies", [])
    rows[:] = [r for r in rows if r["id"] != record["id"]]
    rows.append(record)


def stop(d, work, message):
    # This is not a business question. A manual retry starts a fresh review;
    # it cannot advance an incomplete checkpoint straight into execution.
    d.update(questions=[], issue=message)
    work["design_stop"] = message


def _equivalent(cycle, row, draft):
    """Match typed requests or complete ordered UI instructions, never titles or paths alone."""
    if row["source"] != draft["source"] or row["content"]["precondition"].strip():
        return False
    def compile_read(content):
        api = delegate_http.plan(content, row["source"], requirement=delegate_store.requirement(cycle))
        return api if api is not None else cycle_intent.plan(content, cycle["entry_path"])
    try:
        return compile_read(row["content"]) == compile_read(draft["content"])
    except ValueError:
        return False


def partition(service, cycle, pending, *, admission=False):
    """Isolate only provably independent reads, never a model-selected subset."""
    d, work = cycle["delegation"], cycle["_work"]
    node = _node(service, cycle, "controller", "独立场景分流")
    d["deferred_questions"] = [item["question"] for item in pending]
    previous = d.get("deferred_criteria", [])
    original = d["criteria"], d["acceptance"]
    subset = [] if previous else decisions.independent_subset(cycle, pending, derive=True)
    if not subset:
        message = "执行能力受限，未找到可安全分离的独立只读场景。" + pending[0]["question"][:180]
        work["requires"] = [node.done(message)]
        stop(d, work, message)
        return
    d.pop("pending_decisions", None)
    d["questions"] = []
    work.pop("cache", None)
    if admission:
        # Only retain exactly the reviewed cases. Never add a replacement
        # after the coverage review or reuse an unrelated compiled plan.
        keep = []
        try:
            for draft in subset:
                matches = [r for r in work["rows"] if _equivalent(cycle, r, draft)]
                if len(matches) != 1:
                    raise checks.NeedsInput("剩余场景与已复核用例不完全一致，未执行。")
                keep.append(matches[0])
            checks.validate_batch(cycle, keep)
        except checks.NeedsInput as error:
            d["criteria"], d["acceptance"] = original
            d.pop("deferred_criteria", None)
            work["requires"] = [node.done(str(error))]
            stop(d, work, str(error))
            return
        work.update(rows=keep, compiled=[], plans=[])
        work.pop("schedule", None)
        d.update(points=[r["point"] for r in keep], reused=sum(bool(r.get("case_id")) for r in keep))
        d["generated"] = len(keep) - d["reused"]
    else:
        repair.plan_independent(d, work, subset)
        d["stage"] = "review"
    text = f"保留 {len(subset)} 项独立只读检查，{len(d['deferred_criteria'])} 项未执行，报告不能准出。"
    repair.note(d, node, text)
    work["requires"] = [node.done("继续核验剩余独立场景")]
    if "_skills" in cycle:
        controller_plan.change(cycle, text)


def admission_gap(service, cycle, row, error):
    """A compiler limitation is not a request to supply a new business rule."""
    d = cycle["delegation"]
    ids = [card["id"] for card, rule in zip(d.get("acceptance", []), d["criteria"]) if rule == row["source"]]
    if len(ids) != 1 or d.get("deferred_criteria") or d.get("exploration") or d.get("html_probe"):
        raise error
    reason = "当前执行器无法核验该操作与断言。" + str(error)[:160]
    prior = next((s for s in d.get("strategies", []) if s["id"] == ids[0]), {})
    _record(d, dict(id=ids[0], source=prior.get("source", "local"), status="unsupported", reason=reason))
    partition(service, cycle, [dict(criteria=ids, question=ids[0] + " · " + reason)], admission=True)


def _finish(service, cycle, d, work):
    pending = work.pop("strategy")["unresolved"]
    if pending:
        partition(service, cycle, pending)
        return
    checks.coverage(d["criteria"], [*work["rows"], *work["points"]])
    d["stage"] = "generation" if work["points"] else "review"


def reviewed(work):
    """New evidence may support one more design pass, never an unbounded review loop."""
    job = work["strategy"]
    job["remaining"] = job["objections"]
    job["revisited"] = [item["id"] for item in job["remaining"]]
    job["objections"] = []


def advance(service, cycle, d, work, brief):
    job = work["strategy"]
    if "_skills" in cycle:
        controller_plan.require(cycle, "case-generation")
    if "observations" not in job:
        ui = [item["rule"] for item in job["remaining"]
              if not re.search(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/", item["rule"], re.I)]
        job["observations"] = []
        if ui and cycle.get("browser_authorized") and "ui-automation" in cycle.get("_skills", {}):
            browser = _node(service, cycle, "analyst", "前置浏览器探索")
            job["observations"] = delegate_preflight.inspect(service, cycle, ui, browser)
            work["requires"] = [browser.done(f"获得 {len(job['observations'])} 条控件线索，未执行测试操作")]
            return
    items = job["remaining"][:1 if job.get("single") else 5]
    designer = _node(service, cycle, "generator", "自主测试设计与策略推导")
    designer.output("根据已复核原文、业务决策和控件线索推导 " + "、".join(i["id"] for i in items))
    proposed, remaining = {}, []
    for item in items:
        content = strategy.local(item["rule"], brief, "补充验证 · " + item["id"])
        if content:
            proposed[item["id"]] = dict(id=item["id"], verdict="designed", source="local",
                                        reason="从原文推导操作与可观察结果。", content=content)
        else:
            remaining.append(item)
    if remaining:
        replies = designer.call(strategy.design, brief, remaining, decisions.active(d),
                                job["observations"], generator=True)
        proposed.update({r["id"]: dict(r, source="model") for r in replies})
    for item in items:
        identity = item["id"]
        result = proposed[identity]
        verdict, reason = result["verdict"], result["reason"]
        record = dict(id=identity, source=result["source"], reason=reason)
        if verdict == "designed":
            content = result["content"]
            action = "；".join(s["action"] for s in content["steps"])
            expected = "；".join(s["expected"] for s in content["steps"])
            row = repair._literal_row(work["context"], content["title"], item["rule"], content) \
                if len(content["steps"]) == 1 else dict(point=content["title"], source=item["rule"], content=content)
            work["rows"].append(row)
            d["points"].append(row["point"])
            d["reused" if row.get("case_id") else "generated"] += 1
            record.update(status="designed", action=action, expected=expected)
            designer.output(f"{identity} · 操作 {action[:160]} · 断言 {expected[:160]}，等待复核")
        elif verdict in ("missing", "conflict") and identity not in job["revisited"]:
            job["objections"].append(dict(item, kind=verdict, reason=reason))
            record.update(status="pending")
            designer.output(f"{identity} · 转交独立澄清复核 · {reason[:160]}")
        else:
            if verdict != "unsupported":
                reason = "已有业务依据，但仍无法形成可验证的操作与断言。"
            record.update(status="unsupported", reason=reason)
            job["unresolved"].append(dict(criteria=[identity], question=identity + " · " + reason))
            designer.output(f"{identity} · 执行能力受限 · {reason[:160]}")
        _record(d, record)
    del job["remaining"][:len(items)]
    work["requires"] = [designer.done(f"已核对 {len(items)} 项，剩余 {len(job['remaining'])} 项")]
    if job["remaining"]:
        return
    if job["objections"]:
        questions = [i["id"] + (" 需求冲突 · " if i["kind"] == "conflict" else " 业务信息缺失 · ")
                     + i["reason"] for i in job["objections"]]
        decisions.queue(d, work, questions, resume="strategy")
    else:
        _finish(service, cycle, d, work)
