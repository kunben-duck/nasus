"""Checkpointed design completion. Only grounded cases may join the ordinary review."""
from __future__ import annotations

from . import (controller_loop, controller_plan, cycle_intent, delegate_checks as checks, delegate_decisions as decisions,
               delegate_dependencies, delegate_environment,
               delegate_http, delegate_preflight, delegate_repair as repair, delegate_store, delegate_strategy as strategy)
from .agent_generation import InvalidResult, ReviewObjection, UnsafeProposal
from .provider import OutputTruncated


def _node(service, cycle, role, label):
    from .delegate_flow import Node
    return Node(service, cycle, role, label)


def _record(d, record):
    rows = d.setdefault("strategies", [])
    rows[:] = [r for r in rows if r["id"] != record["id"]]
    rows.append(record)


def _describe(node, scenarios):
    for item in scenarios:
        if item.get("environment") and item["status"] == "ready":
            node.output(item["id"] + " · " + delegate_environment.describe(item["environment"]))
        if item["status"] != "ready" or item["depends_on"]:
            parents = "、".join(item["depends_on"]) or "无"
            node.output(f"{item['id']} · 前置 {parents} · {item['reason'][:180]}")
    for group in delegate_environment.impacts(scenarios):
        node.output(f"受限根因 · 直接受限 {len(group['roots'])} 项 · 连带影响 {len(group['affected'])} 项 · "
                    + group["reason"][:160])


def dependencies(service, cycle):
    """Resolve business prerequisites independently from the model's execution order."""
    d, work = cycle["delegation"], cycle["_work"]
    node = _node(service, cycle, "analyst", "场景依赖分析")
    scenarios = delegate_dependencies.analyze(cycle)
    _describe(node, scenarios)
    pending = [dict(criteria=[r["id"]], question=r["id"] + " · " + r["reason"])
               for r in scenarios if r["code"] in ("dependency_unknown", "dependency_cycle",
                                                   "ambiguous_session", "setup_excluded")]
    count = sum(bool(r["depends_on"]) for r in scenarios)
    work["requires"] = [node.done(f"核对 {len(scenarios)} 条业务规则，{count} 条有前置依赖")]
    if pending:
        partition(service, cycle, pending)


def stop(d, work, message):
    # A technical gap is input to the controller's recovery decision. It
    # cannot authorize a business action or advance directly to execution.
    d.update(questions=[], issue=message)
    work["design_stop"] = message


def wait_for_sessions(cycle):
    """No model call or UI exploration can replace a missing grant."""
    d = cycle["delegation"]
    writes = cycle["allow_writes"]
    reason = ("多个首问需要分别新建会话，当前未授权独立会话准备。" if writes else
              "当前周期未授权浏览器写入，无法新建会话和发送问题。")
    d["scenarios"] = [
        dict(id=card["id"], rule=rule, depends_on=[], status="blocked", access="write",
             code="shared_target" if writes else "write_denied", reason=reason,
             suggestion="请核对写入和独立会话准备授权，无需修改需求或重试模型。")
        for card, rule in zip(d["acceptance"], d["criteria"], strict=True)
    ]
    stop(d, cycle["_work"], reason)


def _equivalent(cycle, row, draft):
    """Match typed requests or complete ordered UI instructions, never titles or paths alone."""
    if row["source"] != draft["source"] or row["content"]["precondition"].strip():
        return False
    def compile_plan(content):
        source = delegate_http.read_source(cycle["delegation"], row["source"])
        api = delegate_http.plan(content, source, allow_writes=cycle["allow_writes"],
                                 requirement=delegate_store.execution_basis(cycle))
        return api if api is not None else cycle_intent.plan(content, cycle["entry_path"])
    try:
        return compile_plan(row["content"]) == compile_plan(draft["content"])
    except ValueError:
        return False


def partition(service, cycle, pending, *, admission=False):
    """Retain independent scenarios within the original grant and review scope."""
    d, work = cycle["delegation"], cycle["_work"]
    node = _node(service, cycle, "controller", "独立场景分流")
    d["deferred_questions"] = list(dict.fromkeys([*d.get("deferred_questions", []),
                                                  *(item["question"] for item in pending)]))
    previous = d.get("deferred_criteria", [])
    original = d["criteria"], d["acceptance"]
    subset = decisions.independent_subset(cycle, [dict(p, implementation=True) for p in pending], derive=True)
    _describe(node, d.get("scenarios", []))
    if not subset:
        count = sum(s["status"] != "ready" for s in d.get("scenarios", []))
        message = "执行能力受限，当前没有可独立执行的场景。" + (
            f"共 {count} 项受限，请逐项查看原因和建议。" if count > 1 else pending[0]["question"][:240])
        work["requires"] = [node.done(message)]
        stop(d, work, message)
        return
    d.pop("pending_decisions", None)
    d["questions"] = []
    work.pop("cache", None)
    for key in ("repair", "repair_feedback", "repair_queue", "review_parts", "single_left", "feedback", "output_limit"):
        work.pop(key, None)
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
            survivors = {id(r) for r in keep}
            keep = [r for r in work["rows"] if id(r) in survivors]
            checks.validate_batch(cycle, keep)
        except checks.NeedsInput as error:
            d["criteria"], d["acceptance"] = original
            if previous:
                d["deferred_criteria"] = previous
            else:
                d.pop("deferred_criteria", None)
            work["requires"] = [node.done(str(error))]
            stop(d, work, str(error))
            return
        # Preserve the already compiled prefix of the exact, reviewed survivors.
        compiled = {id(r): (plan, ref) for r, plan, ref in
                    zip(work["rows"], work.get("plans", []), work.get("compiled", []))}
        work.update(rows=keep, compiled=[], plans=[])
        for row in keep:
            if id(row) not in compiled:
                break
            plan, ref = compiled[id(row)]
            work["plans"].append(plan)
            work["compiled"].append(ref)
        work.pop("schedule", None)
        d.update(points=[r["point"] for r in keep], reused=sum(bool(r.get("case_id")) for r in keep))
        d["generated"] = len(keep) - d["reused"]
    else:
        repair.plan_independent(d, work, subset)
        d["stage"] = "review"
    writes = sum(r["status"] == "ready" and r.get("access") == "write" for r in d.get("scenarios", []))
    text = (f"保留 {len(subset)} 项独立检查，其中 {writes} 项涉及已授权写入。"
            f"{len(d['deferred_criteria'])} 项未执行，报告不能准出。")
    repair.note(d, node, text)
    work["requires"] = [node.done("继续核验剩余独立场景")]
    if "_skills" in cycle:
        controller_plan.change(cycle, text)


def admission_gap(service, cycle, row, error):
    """A compiler limitation is not a request to supply a new business rule."""
    d = cycle["delegation"]
    ids = [card["id"] for card, rule in zip(d.get("acceptance", []), d["criteria"]) if rule == row["source"]]
    if len(ids) != 1 or d.get("exploration") or d.get("html_probe"):
        raise error
    reason = "执行计划核验失败 · " + str(error)[:240]
    prior = next((s for s in d.get("strategies", []) if s["id"] == ids[0]), {})
    _record(d, dict(prior, id=ids[0], source=prior.get("source", "local"), status="unsupported",
                    reason=reason, code="plan_validation", activity_id=cycle["_work"]["requires"][-1],
                    suggestion="查看执行计划核验节点，核对操作支持范围和本轮授权。"))
    partition(service, cycle, [dict(criteria=ids, question=ids[0] + " · " + reason,
                                    code="plan_validation", reason=reason)], admission=True)


def quality_gaps(service, cycle, issues):
    """Isolate rejected case groups only when the reviewer identified exact bindings."""
    d, work = cycle["delegation"], cycle["_work"]
    if d.get("exploration") or d.get("html_probe") or len(d["criteria"]) < 2:
        return
    cards = dict(zip(d["criteria"], d["acceptance"], strict=True))
    pending = {}
    for index, reason in issues:
        card = cards.get(work["rows"][index]["source"])
        if not card:
            return  # A compound objection cannot be assigned to an arbitrary rule.
        key = card["id"]
        pending[key] = dict(criteria=[key], code="case_quality", reason=reason[:240],
                            question=f"{key} · 用例复核未通过 · {reason[:240]}")
    if pending:
        partition(service, cycle, list(pending.values()))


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


def observe(service, cycle):
    job = cycle["_work"]["strategy"]
    controller_plan.require(cycle, "case-generation")
    browser = _node(service, cycle, "analyst", "前置浏览器探索")
    job["observations"] = delegate_preflight.inspect(service, cycle, controller_loop.ui_rules(job), browser)
    job["inspected"] = True
    cycle["_work"]["requires"] = [browser.done(f"获得 {len(job['observations'])} 条控件线索，未执行测试操作")]


def advance(service, cycle, d, work, brief):
    job = work["strategy"]
    if not job["remaining"]:
        # A failed planning slice can share a wave with genuine business questions.
        # Resume isolation only after those questions have been independently reviewed.
        return _finish(service, cycle, d, work)
    if "_skills" in cycle:
        controller_plan.require(cycle, "case-generation")
    job.setdefault("observations", [])
    retries = job.setdefault("corrections", {})
    fields = job.setdefault("field_retries", {})
    first = job["remaining"][0]["id"]
    correcting = first in retries
    items = []
    for item in job["remaining"][:1 if correcting or first in fields or job.get("single") else 5]:
        if items and (item["id"] in retries or item["id"] in fields):
            break
        items.append(item)
    label = f"执行策略纠错 · {first}" if correcting or first in fields else "自主测试设计与策略推导"
    designer = _node(service, cycle, "generator", label)
    if first in fields:
        controller_plan.require(cycle, "case-repair")
        fault = fields[first]
        hint = f"{first} · 上批 {fault['path']} 未通过校验。仅按本项原文给出策略，不返回执行指令。"
        designer.output(hint)
        work["feedback"] = (hint + "\n" + work.get("feedback", "")).strip()
    if correcting:
        if "_skills" in cycle:
            controller_plan.require(cycle, "case-repair")
        fault = retries[first]
        hint = f"{first} · {fault['reason']} {fault['suggestion']} 只调整测试实现，保留业务前提、操作次数与全部预期。"
        designer.output(hint)
        work["feedback"] = (hint + "\n" + work.get("feedback", "")).strip()
    designer.output("根据已复核原文、业务决策和控件线索推导 " + "、".join(i["id"] for i in items))
    proposed, remaining = {}, []
    for item in items:
        if correcting and retries[item["id"]]["code"] == "expected_evidence":
            # Do not ask the model to paraphrase the same rule again. Provide
            # only this AC's exact results, never a sibling or a previous draft.
            if steps := strategy.source_steps(item["rule"]):
                item = dict(item, expected_quotes=[step["expected"] for step in steps])
        content = None if correcting else strategy.local(
            item["rule"], brief, "补充验证 · " + item["id"], allow_writes=cycle["allow_writes"])
        if content:
            proposed[item["id"]] = dict(id=item["id"], verdict="designed", source="local",
                                        reason="从原文推导操作与可观察结果。", content=content)
        else:
            remaining.append(item)
    if remaining:
        try:
            replies = designer.call(strategy.design, brief, remaining, decisions.active(d),
                                    job["observations"], generator=True)
        except UnsafeProposal as error:
            if error.unknown or job.get("pending_objection") or "case-repair" not in cycle.get("_skills", {}):
                raise
            controller_plan.require(cycle, "case-repair")
            designer = _node(service, cycle, "controller", "核对异常策略字段")
            work.pop("field_retry", None)
            if first not in fields:
                # Array order is not trusted. The rejected response may have
                # reordered IDs. Retry only this request's items, one ID at a time.
                for item in remaining:
                    fields[item["id"]] = dict(path=error.path, category=error.category)
                message = "丢弃未通过校验的策略，仅按原文逐项纠错 · " + "、".join(i["id"] for i in remaining)
                designer.diagnostic(error.path, error.category, "retry", message)
                repair.note(d, designer, f"{error.path} · {message}")
                work["requires"] = [designer.done("保留已核对的策略和浏览器探索结果")]
                return
            reason = f"策略字段 {error.path} 纠错后仍未通过校验，本场景未执行。"
            designer.diagnostic(error.path, error.category, "isolated", f"{first} · {reason}")
            replies = [dict(id=first, verdict="unsupported", code="strategy_field", reason=reason,
                            suggestion="查看策略节点的异常字段，修正模型输出后重新验证。")]
        except (InvalidResult, OutputTruncated) as error:
            if isinstance(error, ReviewObjection):
                job["pending_objection"] = True
            if (error.unknown or job.get("pending_objection") or repair.retry_available(d, work)
                    or "case-repair" not in cycle.get("_skills", {})):
                raise
            # No usable structured response. Subdivide once before attributing
            # a format failure to an individual criterion. Never replay unknown I/O.
            if len(remaining) > 1:
                job["single"] = True
                return
            designer = _node(service, cycle, "controller", "隔离无效的执行策略")
            work.pop("field_retry", None)
            if isinstance(error, InvalidResult) and error.path:
                designer.diagnostic(error.path, error.category, "isolated",
                                    f"{remaining[0]['id']} · 策略字段纠错后仍无法解析，本场景未执行。")
            replies = [dict(id=remaining[0]["id"], verdict="unsupported", code="strategy_format",
                            reason="策略输出仍无法解析 · " + str(error)[:180],
                            suggestion="查看该条件的策略节点，核对模型的结构化输出。")]
        else:
            job.pop("pending_objection", None)
            if first in fields:
                previous = fields[first]
                designer.diagnostic(previous["path"], previous["category"], "recovered",
                                    f"{first} · 字段校验通过，继续核对原文与执行范围。")
        fields.pop(first, None)
        proposed.update({r["id"]: dict(r, source="model") for r in replies})
    del job["remaining"][:len(items)]
    for item in items:
        identity = item["id"]
        result = proposed[identity]
        if (correcting and result["verdict"] == "unsupported" and result.get("retryable")
                and result.get("code") == retries[identity]["code"]):
            # A second identical grounding failure is not helped by a third
            # model request. Try the exact source and run every check again.
            recovered = strategy.recover_literal(item["rule"], brief, identity, result["code"],
                                                 allow_writes=cycle["allow_writes"])
            if recovered:
                result = dict(verdict="designed", content=recovered, source="local",
                              reason="重复纠错仍无法核验，已从本项原文重建操作和断言。")
                designer.output(f"{identity} · {result['reason']}")
        verdict, reason = result["verdict"], result["reason"]
        prior = next((s for s in d.get("strategies", []) if s["id"] == identity), {})
        history = list(prior.get("history", []))
        attempt = prior.get("attempts", 0) + 1
        record = dict(id=identity, source=result["source"], reason=reason, activity_id=designer.ref[0],
                      attempts=attempt, history=history)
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
            if result.get("normalized") or correcting:
                repair.note(d, designer, f"{identity} · 已纠正测试实现，业务规则和原文依据保持不变，转交复核。")
            designer.output(f"{identity} · 操作 {action[:160]} · 断言 {expected[:160]}，等待复核")
        elif verdict in ("missing", "conflict") and identity not in job["revisited"]:
            job["objections"].append(dict(item, kind=verdict, reason=reason))
            record.update(status="pending")
            designer.output(f"{identity} · 转交独立澄清复核 · {reason[:160]}")
        else:
            if verdict != "unsupported":
                reason = "已有业务依据，但仍无法形成可验证的操作与断言。"
            elif not result.get("code"):
                # Prefer a specific local validation failure over a generic model refusal.
                gap = strategy._rule_gap(item["rule"], allow_writes=cycle["allow_writes"])
                if gap:
                    result.update(gap)
                    reason = gap["reason"]
            code = result.get("code", "unsupported")
            suggestion = result.get("suggestion") or "保留原业务规则，待执行能力具备后再验证。"
            fault = dict(code=code, reason=reason, suggestion=suggestion)
            history.append(dict(fault, attempt=attempt, activity_id=designer.ref[0]))
            record.update(fault)
            if (result.get("retryable") and identity not in retries and
                    ("_skills" not in cycle or "case-repair" in cycle["_skills"])):
                retries[identity] = fault
                job["remaining"].append(item)
                record.update(status="retrying")
                repair.note(d, designer, f"{identity} · {reason[:180]} 仅重新推导此场景的测试实现。")
            else:
                record.update(status="unsupported")
                job["unresolved"].append(dict(fault, criteria=[identity], question=identity + " · " + reason))
                designer.output(f"{identity} · 执行能力受限 · {reason[:160]}")
        _record(d, record)
    work["requires"] = [designer.done(f"已核对 {len(items)} 项，剩余 {len(job['remaining'])} 项")]
    if job["remaining"]:
        return
    if job["objections"]:
        questions = [i["id"] + (" 需求冲突 · " if i["kind"] == "conflict" else " 业务信息缺失 · ")
                     + i["reason"] for i in job["objections"]]
        decisions.queue(d, work, questions, resume="strategy")
    else:
        _finish(service, cycle, d, work)
