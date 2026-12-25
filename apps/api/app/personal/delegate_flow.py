"""Checkpointed delegated design, verification and atomic handoff to execution."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from . import (agent_service, controller_actions, controller_loop, controller_plan, cycle_execution as execution, cycle_intent,
               cycle_store as store,
               delegate_acceptance as acceptance, delegate_assertions, delegate_batch, delegate_checks as checks, delegate_clarify,
               delegate_contract, delegate_coverage, delegate_decision_review, delegate_decisions as decisions, delegate_grant,
               delegate_dependencies, delegate_design as design, delegate_dialogue, delegate_environment,
               delegate_explore, delegate_html, delegate_strategy,
               delegate_model as model, delegate_planning,
               delegate_recovery, delegate_repair as repair, delegate_resume, delegate_scope as scope,
               delegate_store as state, model_diagnostics, node_output, planning, provider)
from .agent_generation import InvalidResult, PlanFormatError, ReviewObjection, UnboundPoints, UnsafeProposal
from .storage import Conflict, new_id


class Node:
    """The same run and dependency graph continue into execution and sign-off."""
    def __init__(self, service, cycle, role, title):
        self.service = service
        self.cycle = cycle
        self.ref = (new_id(), role, title)
        with service.ws.transaction(write=True) as db:
            execution._start(db, cycle, self.ref, cycle["_work"].get("requires", []), title)

    def output(self, text, kind="progress"):
        with self.service.ws.transaction(write=True) as db:
            execution.event(db, self.cycle, *self.ref, kind, text)

    def diagnostic(self, path, category, action, reason):
        model_diagnostics.write(self.service, self.cycle, self.ref, path, category, action, reason)

    def recovered(self, work):
        field = work.pop("field_retry", None)
        if field and field["scope"] == repair._retry_key(self.cycle["delegation"], work):
            self.diagnostic(field["path"], field["category"], "recovered",
                            "重新生成的结果已通过本节点校验，继续按原范围复核。")

    def discarded(self, work, error):
        """Record a literal rebuild separately from a successful model correction."""
        prior = work.pop("field_retry", {})
        if path := error.path or prior.get("path"):
            category = error.category if error.path else prior["category"]
            self.diagnostic(path, category, "isolated", "已丢弃无效回复，按原文重新推导并核验。")

    def call(self, function, *args, generator=False, controller=False):
        ref = self.cycle["_controller" if controller else "_generator" if generator else "_model"]
        with self.service.ws.transaction() as db:
            config = agent_service.load_model(db, ref)
        try:
            key = self.service.ws.model_keys.get(ref)
        except provider.ModelError as exc:
            if function in (model.schedule, model.route) and not exc.unknown:
                return None
            raise
        if not key and not config.is_local:
            if function in (model.schedule, model.route):
                return None
            raise Conflict("请在模型设置中检查凭据。")

        def emit(**fields):
            if fields["kind"] == "progress":
                self.output(fields["text"])
        recorder = node_output.Recorder(self.ref[0], emit)
        recorder.protect(key)
        with (recorder.bind(), model_diagnostics.bind(self.diagnostic),
              execution.model_scope(self.service.ws, self.cycle, self.ref, ref)):
            try:
                work = self.cycle["_work"]
                kwargs = {"feedback": work.pop("feedback", "")}
                if limit := work.pop("output_limit", None):
                    kwargs["output_limit"] = limit
                if function is delegate_strategy.design:
                    kwargs["allow_writes"] = self.cycle["allow_writes"]
                if function is model.review and self.cycle["delegation"].get("dialogue_contract"):
                    kwargs["fresh_dialogues"] = True
                    if self.cycle["delegation"].get("include_code"):
                        kwargs["code_summary"] = work["context"]["code_summary"]
                if function is model.review and (work.get("review_parts")
                                                  or self.cycle["delegation"].get("deferred_criteria")):
                    kwargs["partitioned"] = True
                if function is model.quality:
                    kwargs["propose"] = True
                    if delta := work.get("incremental"):
                        kwargs["delta"] = decisions.target(delta)
                if function in (model.quality, model.semantic, model.plan, model.generate, model.review):
                    kwargs["memory"] = decisions.active(self.cycle["delegation"])
                if function in (model.quality, model.semantic, model.plan, model.review):
                    kwargs["clarifications"] = self.cycle["delegation"].get("clarifications")
                result = function(config, key, *args, **kwargs)
                self.recovered(work)
                return result
            except provider.OutputTruncated as exc:
                exc.node = self.ref[2]
                self.output(str(exc), "activity.failed")
                self.cycle["_work"]["requires"] = [self.ref[0]]
                raise
            except InvalidResult as exc:
                text = recorder.safe(str(exc))[:300]
                self.output(text, "activity.failed")
                self.cycle["_work"]["requires"] = [self.ref[0]]
                failure = type(exc)(text, unknown=exc.unknown, path=exc.path, category=exc.category)
                failure.origin = self.ref
                raise failure from None
            except provider.ModelError as exc:
                raise provider.ModelError(recorder.safe(str(exc))[:300], unknown=exc.unknown) from None

    def done(self, text):
        self.output(text, "activity.completed")
        return self.ref[0]


def _decide(service, cycle, d, work, brief):
    """One independent, resumable batch per durable checkpoint."""
    review = work["clarify"]
    reviewer = Node(service, cycle, "reviewer", "独立澄清复核")
    items = review["remaining"][:5]
    reviewer.output("逐题查阅需求和已确认决策 · " + "、".join(item["id"] for item in items))
    resolved, remaining = {}, []
    for item in items:
        if choice := decisions.local(d, item):
            resolved[item["id"]] = choice
        else:
            remaining.append(item)
    if remaining:
        results = reviewer.call(delegate_decision_review.review, brief, remaining, decisions.active(d),
                                decisions.conditions(d.get("acceptance", [])))
        resolved.update({r["id"]: r for r in results})
    for item in items:
        decisions.apply(d, review["pending"], item, resolved[item["id"]], reviewer)
    del review["remaining"][:len(items)]
    pending = review["pending"]
    work["requires"] = [reviewer.done(f"本批已核对 {len(items)} 项，累计待确认 {len(pending)} 项")]
    if review["remaining"]:
        return
    work.pop("clarify")
    resume = review["resume"]
    if pending:
        d["pending_decisions"] = pending
        d["questions"] = [item["question"] for item in pending]
        if d["clarification_rounds"] < decisions.MAX_ROUNDS:
            return
        blocked = pending + work.get("strategy", {}).get("unresolved", [])
        blocked.extend(dict(gap, implementation=True) for gap in review.get("gaps", []))
        d["deferred_questions"] = [item["question"] for item in blocked]
        subset = [] if review.get("fixes") else decisions.independent_subset(cycle, blocked, derive=True)
        if not subset:
            return
        d["questions"] = []
        d.pop("pending_decisions")
        work.pop("strategy", None)
        limited = Node(service, cycle, "controller", "独立场景分流")
        repair.note(d, limited, f"已达到两轮澄清，仅保留 {len(subset)} 项独立检查，存在覆盖缺口，不能准出。")
        work["requires"] = [limited.done("待核对场景不执行，计入报告")]
        if resume == "analysis":
            work["independent"] = subset
        else:
            # Rebuild a fresh, literal subset. Do not publish the disputed model plan
            # or take the reviewer's approval for granted after changing its scope.
            work.pop("cache", None)
            repair.plan_independent(d, work, subset)
            d["stage"] = "review"
            return
    if resume == "isolated_review":
        design.partition(service, cycle, review["gaps"])
    elif resume == "strategy":
        design.reviewed(work)
    elif resume == "exploration":
        # Do not guess the URL or convert an inaccessible page to a business failure.
        design.stop(d, work, "已核对入口目标，但当前无法唯一定位链接，未执行。")
    elif resume == "analysis":
        # A question about a shared outcome may have been resolved from
        # existing evidence. Bind it to the affected actions only now.
        delegate_assertions.bind(d, resolved=True)
        if not d["criteria"] or not acceptance.valid(d):
            raise checks.NeedsInput("仍缺少可验证的操作或预期，请核对原文。")
        work["quality"].update(questions=[], criteria=d["criteria"])
        d["stage"] = "planning"
    elif resume == "planning":
        planner = Node(service, cycle, "generator", "沿用已核对的测试设计")
        plan = review["plan"]
        plan["questions"] = []
        repair.plan(d, work, brief, plan, planner, literal=review["literal"])
        work["requires"] = [planner.done(f"已复核 {len(d['points'])} 个测试点")]
        if not d["questions"] and not work.get("strategy"):
            d["stage"] = "generation" if work["points"] else "review"
    elif review["fixes"]:
        if "case-repair" not in cycle.get("_skills", {}):
            raise checks.RequiresNewCycle("用例复核未通过，请启用用例修正并重新授权。")
        node = Node(service, cycle, "reviewer", "核对仍需纠正的用例")
        controller_plan.invoke(cycle, "case-repair", d, work, review["fixes"], node)
    else:
        d["stage"] = "admission"


def _analysis(service, cycle, d, work, brief):
    if work.get("semantic"):
        return _semantic(service, cycle, d, work, brief)
    # Rebind all turns together if a clarification changes their shared title
    # rule. Do not splice new evidence into the old, separately counted ACs.
    dialogues = delegate_dialogue.contract(cycle)
    if dialogues:
        work.pop("incremental", None)
    delta = work.get("incremental")
    quality = Node(service, cycle, "analyst", "增量需求分析" if delta else "需求质量与风险评估")
    if delta:
        quality.output("按逐题决策重新分析 " + "、".join(delta["affected"]) + "，保留其他已复核的条件。")
    context = Node(service, cycle, "analyst", "历史覆盖与代码影响" if d["include_code"] else "历史用例覆盖")

    def collect():
        with service.ws.transaction() as db:
            evidence = scope.context(db, cycle["project_id"], brief, d["include_code"], cycle=cycle)
        context.output(f"找到 {len(evidence['history'])} 条相关已确认用例。" + evidence["code_summary"])
        context.done("已核对项目内可用依据")
        return evidence

    restored = False
    if not delta and (topic := delegate_explore.supported(cycle)):
        controller_plan.require(cycle, "ui-automation")
        if cycle.get("build_path"):
            from .cycle_service import check_build
            _, error = execution._verify(service, cycle, check_build, work.get("requires", []), "探索前检查构建")
            if error:
                raise Conflict(error)
        evidence = collect()
        quality.output(f"只读探索已授权的入口，查找与“{topic}”相关的可见同源链接。")
        links = delegate_explore.inspect(service, cycle)
        if not links:
            message = f"已检查授权入口，未能唯一识别可安全验证的“{topic}”链接。请提供链接名称和预期页面。"
            d.update(exploration_unresolved=True, questions=[message], summary=message)
            work.update(requires=[quality.done(message), context.ref[0]], context=evidence)
            decisions.queue(d, work, [message], resume="exploration")
            return
        d["exploration"] = dict(links=links, entry=cycle["entry_path"])
        _, drafts, cards = delegate_explore.design(d)
        summary = f"只读探索发现 {len(links)} 个匹配入口。每条从授权页重新开始，核对实际跳转与声明的目标路径。"
        for item in links:
            quality.output(f"发现链接 · {item['name']} → {item['path']}")
        d.update(stage="planning", summary=summary, criteria=[r["source"] for r in drafts], acceptance=cards,
                 p7=True, history_count=len(evidence["history"]), risks=["只验证入口导航，不提交表单，不判定后续业务成功。"])
        work.update(context=evidence, requires=[quality.done(summary), context.ref[0]])
        controller_plan.change(cycle, summary)
        return
    probe = not delta and delegate_html.probe(cycle)
    if probe:
        evidence = collect()
        d["html_probe"] = True
        assessment = dict(criteria=[probe["source"]], questions=[], risks=[],
                          summary="已识别单次匿名 GET。检查 HTTP 200、text/html 媒体类型和正文中的 HTML 标记。")
        repair.note(d, quality, "本机按原文核对可用性。超时 5 秒，不跟随重定向，不重试。仅保留脱敏的开头片段。")
    elif dialogues:
        controller_plan.require(cycle, "ui-automation")
        evidence = collect()
        work["independent"] = dialogues
        d["dialogue_contract"] = True
        assessment = dict(criteria=[row["source"] for row in dialogues], questions=[], risks=[],
                          summary=f"已按首问合并 {len(dialogues)} 个独立对话场景，每个场景只发送一次。")
        quality.output("按授权分别准备空白会话，核对本次提问收到的新回复。")
        if d["answers"]:
            repair.note(d, quality, "已将共用标题规则绑定到各首问。按补充要求核对空标题和回复稳定时的主题，"
                                    "不再强制原指定词，不刷新或重开。无法在本机确认主题关联时保留为未验证。")
    elif not delta and (rules := delegate_dialogue.pending_rules(cycle)):
        evidence = collect()
        work["needs_sessions"] = True
        assessment = dict(criteria=rules, questions=[], risks=[],
                          summary=f"已识别 {len(rules)} 个独立首问场景，发送问题前需要核对写入和独立会话授权。")
    elif not delta and (query := delegate_contract.visible_query(cycle)):
        evidence = collect()
        work["independent"] = [query]
        assessment = dict(criteria=[query["source"]], questions=[], risks=[],
                          summary="按原文从当前授权入口直接点击查询类控件，只核对操作后页面上的指定文案。")
        quality.output("使用入口初始状态，不追加原文未要求的数据准备或输入。")
    elif not delta and (drafts := delegate_contract.independent(cycle)):
        evidence = collect()
        rules = [draft["source"] for draft in drafts]
        work["independent"] = drafts
        assessment = dict(criteria=rules, questions=[], risks=[],
                          summary=f"已从原文识别 {len(rules)} 项独立的只读接口和页面检查。接口按状态码和字段判定，页面按可观察结果判定。")
        quality.output("各项独立执行，直接与原文预期比较。未要求准备数据或推断页面与接口的映射关系。")
    elif not delta and (rules := delegate_coverage.explicit_navigation(cycle)):
        evidence = collect()
        assessment = dict(criteria=rules, questions=[], risks=[],
                          summary=f"识别到 {len(rules)} 条独立的只读场景。每条从同一授权入口开始，按原文核对页面或控件值。")
        quality.output("同名链接按各自完整操作与预期分别验证，实际控件无法唯一定位时记为未验证。")
    elif not delta and (echo := delegate_coverage.explicit_echo(cycle)):
        evidence = collect()
        assessment = dict(criteria=[echo], questions=[], risks=[],
                          summary="按原文依次操作，在最后一次输入或选择后直接核对同一控件的值。未要求提交或刷新。")
        quality.output("由浏览器定位实际控件，无法唯一识别时标记为未验证。")
    else:
        if reason := delegate_html.incompatible(cycle):
            raise checks.RequiresNewCycle(reason)
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="nasus-coverage") as pool:
            history = pool.submit(collect)
            try:
                assessment = quality.call(model.quality, brief)
            except InvalidResult as exc:
                if not _can_restore(cycle, work, exc):
                    raise
                assessment = acceptance.fallback(brief, d["answers"])
                if not assessment:
                    raise
                restored = True
                quality.discarded(work, exc)
                quality = Node(service, cycle, "analyst", "从需求原文恢复验收条件")
                repair.note(d, quality, "需求评估格式纠错未通过，已按原文恢复，后续仍须独立复核。")
            evidence = history.result()
    if delta and (restored or assessment.pop("full_analysis", False)
                  or len(assessment["criteria"]) != len(delta["affected"])):
        work.pop("incremental")
        work.update(requires=[quality.done("补充影响范围有变化，重新核对完整需求。"), context.ref[0]])
        return
    try:
        if d.get("dialogue_contract") and d["answers"]:
            records, ids = acceptance.bound_turns(brief, d["answers"], assessment["criteria"]), []
        else:
            records, ids = acceptance.prepare(brief, assessment["criteria"], d["answers"], retry=_can_retry(cycle, work))
    except InvalidResult as exc:
        quality.output(str(exc), "activity.failed")
        work["requires"] = [quality.ref[0], context.ref[0]]
        raise
    if delta:
        merged = decisions.merge(delta, records, ids)
        if merged is None:
            work.pop("incremental")
            work["requires"] = [quality.done("增量结果重复引用未变更条件，重新核对完整需求。"), context.ref[0]]
            return
        records, ids = merged
        assessment["risks"] = list(dict.fromkeys([*assessment["risks"], *delta["risks"]]))[:24]
        work.pop("incremental")
        quality.output(f"已合并 {len(records)} 项，沿用 {len(records)-len(delta['affected'])} 项已复核结论。")
    if restored:
        for record in records:
            record.update(status="fallback", reason="需求评估格式不完整，已从原文恢复可验证的条件。")
    quality.output(f"已定位 {sum(len(r['evidence']) for r in records)} 段原文，{len(ids)} 项待语义复核。")
    work.update(context=evidence, requires=[quality.done(assessment["summary"]), context.ref[0]])
    work["semantic"] = dict(assessment=assessment, records=records, remaining=ids)
    if not ids:
        _semantic(service, cycle, d, work, brief)


def _can_retry(cycle, work):
    return (("_skills" not in cycle or "case-repair" in cycle["_skills"])
            and repair.retry_available(cycle["delegation"], work))


def _can_restore(cycle, work, error):
    # A second malformed answer never withdraws a prior objection or makes
    # an unverified instruction eligible for a literal reconstruction.
    prior = work.get("field_retry", {})
    return (not error.unknown and not isinstance(error, (ReviewObjection, UnsafeProposal))
            and not prior.get("objection") and not prior.get("proposal") and not _can_retry(cycle, work))


def _semantic(service, cycle, d, work, brief):
    # Persist before every model call, including across a pause or restart.
    pending = work["semantic"]
    assessment, records = pending["assessment"], pending["records"]
    size = 1 if pending.get("single_left") else repair.SEMANTIC_BATCH
    ids = pending["remaining"][:size]
    reviewer = Node(service, cycle, "reviewer", "验收条件语义复核")
    if ids:
        reviewer.output("独立核对条件、限制和多段原文 · " + "、".join(ids))
        try:
            result = reviewer.call(model.semantic, brief, acceptance.items(records, ids), assessment["questions"])
        except InvalidResult as exc:
            if not _can_restore(cycle, work, exc):
                raise
            reviewer.discarded(work, exc)
            reviewer = Node(service, cycle, "reviewer", "语义复核 · 原文回退")
            result = dict(reviews=[dict(id=i, verdict="rewrite", reason="复核格式不完整。", evidence=[])
                                   for i in ids], resolved_questions=[])
        verdicts = {r["id"]: r for r in result["reviews"]}
        for card in records:
            if card["id"] not in verdicts:
                continue
            decision = verdicts[card["id"]]
            if (decision["verdict"] == "missing" and delegate_strategy.technical(decision["reason"])
                    and card["evidence"] and not card.get("suggested") and not decision["evidence"]):
                # Only a request for test mechanics. Revert to exact, already located evidence;
                # action and assertion still have to be derived and independently checked.
                decision = dict(decision, verdict="rewrite", reason="测试步骤由 nasus 推导。")
            acceptance.decide(brief, d["answers"], card, decision)
            text = dict(verified="语义一致", fallback="已按原文纠正", conflict="需求冲突",
                        missing="需补充业务信息", unbound="已丢弃无依据的描述，按原文重新核对")[card["status"]]
            message = f"{card['id']} · {text} · {len(card['evidence'])} 段原文"
            if card["status"] in ("fallback", "unbound"):
                repair.note(d, reviewer, message)
            else:
                reviewer.output(message)
        # A separate missing item cannot undo another item's resolution.
        # finalize() reinstates every explicit missing/conflict with its own evidence.
        assessment["questions"] = [q for i, q in enumerate(assessment["questions"], 1)
                                   if i not in result["resolved_questions"]]
        del pending["remaining"][:len(ids)]
        if pending.get("single_left"):
            pending["single_left"] -= len(ids)
        if pending["remaining"]:
            work["requires"] = [reviewer.done(f"本批已核对 {len(ids)} 项，保留已完成结果")]
            return
    else:
        reviewer.output("逐项核对完整原文、操作、预期与适用范围。")
    rules, cards = acceptance.finalize(brief, d["answers"], records, assessment["questions"],
                                       probe=d.get("html_probe", False))
    if any(card not in records for card in cards):
        repair.note(d, reviewer, "已按完整场景合并操作与预期，从需求原文补回遗漏条件。")
    assessment["criteria"] = rules
    d.update(**assessment, history_count=len(work["context"]["history"]), code_summary=work["context"]["code_summary"],
             p7=True, acceptance=cards)
    d["questions"] = assessment["questions"] = delegate_clarify.pending(d, d["questions"], brief, reviewer)
    if delegate_assertions.bind(d):
        assessment["criteria"] = rules = d["criteria"]
        cards = d["acceptance"]
    work.pop("semantic")
    work.update(quality=assessment, requires=[reviewer.done(f"已核对 {len(cards)} 项验收条件和原文依据")])
    if d["questions"]:
        decisions.queue(d, work, d["questions"], resume="analysis")
    elif not rules:
        design.stop(d, work, "当前未提取到可核验的原文依据，未执行。可重新分析需求。")
    else:
        d["stage"] = "planning"
        if work.get("needs_sessions"):
            design.wait_for_sessions(cycle)


def _planning(service, cycle, d, work, brief):
    if (d.get("p7") and d["criteria"] and not d.get("scenarios") and not d.get("exploration")
            and not d.get("html_probe") and not work.get("strategy")):
        design.dependencies(service, cycle)
        if d["stage"] != "planning" or work.get("design_stop"):
            return
    batched = (d.get("p7") and (work.get("planning_jobs") or len(d["criteria"]) > delegate_planning.BATCH_SIZE)
               and not any(k in d for k in ("exploration", "html_probe")) and not work.get("independent")
               and (work.get("planning_jobs") or repair.explicit_ui_plan(d) is None))
    if batched:
        if work["quality"]["criteria"] != d["criteria"] or not acceptance.valid(d):
            raise Conflict("验收条件与已复核的原文关联发生变化，未生成测试点。")
        if not delegate_planning.advance(service, cycle, brief):
            return
        work["requires"] = [job["requires"][0] if job["status"] == "fallback" else job["activity_id"]
                            for job in work["planning_jobs"]]
    planner = Node(service, cycle, "generator", "分批设计合并与覆盖核对" if batched else "测试点设计与历史复用")
    if "exploration" in d:
        _, rows, _ = delegate_explore.design(d)
        delegate_explore.verify(cycle, rows)
        d.update(points=[r["point"] for r in rows], generated=len(rows), stage="review")
        work.update(rows=rows, requires=[planner.done("按探索快照逐条生成独立的入口导航用例")])
        return
    if d.get("html_probe"):
        row = delegate_html.probe(cycle)
        if not row:
            raise Conflict("只读请求的范围已发生变化，请重新核对任务。")
        d.update(points=[row["point"]], generated=1, stage="review")
        work.update(rows=[row], requires=[planner.done("按原文生成单次只读请求与完整断言")])
        return
    if drafts := work.pop("independent", None):
        if [row["source"] for row in drafts] != d["criteria"]:
            raise Conflict("当前验收条件已变化，请重新核对测试范围。")
        repair.plan_independent(d, work, drafts)
        planner.output("逐项核对原文中的操作、断言和可复用的历史用例。")
    else:
        plan = delegate_planning.merge(d, work, planner) if batched else repair.explicit_ui_plan(d)
        literal = not batched and plan is not None
        if plan is None:
            if d.get("p7") and (work["quality"]["criteria"] != d["criteria"] or not acceptance.valid(d)):
                raise Conflict("验收条件与已复核的原文关联发生变化，未生成测试点。")
            reviewed = [dict(id=c["id"], statement=c["statement"], index=i)
                        for i, c in enumerate(d.get("acceptance", [])) if d.get("p7")]
            try:
                plan = planner.call(model.plan, brief, work["context"]["history"],
                                    dict(quality=work["quality"], code=d["code_summary"],
                                         reviewed_conditions=reviewed, evidence_groups=list(acceptance.sources(d))),
                                    generator=True)
            except UnsafeProposal as exc:
                if (exc.unknown or _can_retry(cycle, work) or not reviewed or d["questions"] or work.get("no_plan_isolation")
                        or "case-repair" not in cycle.get("_skills", {})):
                    raise
                controller_plan.require(cycle, "case-repair")
                work.pop("field_retry", None)
                control = Node(service, cycle, "controller", "分离受限的测试点设计")
                control.diagnostic(exc.path, exc.category, "isolated", "已丢弃不合规建议，按验收编号分别核验。")
                work["requires"] = [control.done("仅处理未完成的验收条件，保留原授权")]
                delegate_planning.split_failed(cycle, exc)
                return
            except (UnboundPoints, PlanFormatError) as exc:
                if (exc.unknown or _can_retry(cycle, work) or not reviewed or d["questions"] or work.get("no_plan_fallback")
                        or cycle.get("allow_writes") or "case-repair" not in cycle.get("_skills", {})):
                    raise
                controller_plan.require(cycle, "case-repair")
                # Discard the entire proposal, including titles. The normal coverage
                # pass rebuilds each missing point from the frozen checklist only.
                planner.discarded(work, exc)
                planner = Node(service, cycle, "generator", "按已复核的原文重新规划")
                reason = "测试点格式纠错后仍未通过" if isinstance(exc, PlanFormatError) else "测试点依据纠错后仍无法定位"
                message = reason + "，已丢弃该批建议，按已复核的验收条件重新规划。"
                repair.note(d, planner, message)
                controller_plan.change(cycle, message)
                plan = dict(points=[], reuse=[], revisions=[], questions=[])
                literal = True
        elif literal:
            work.pop("feedback", None)
            planner.output("已逐项识别完整页面操作和断言，按整组操作比对历史用例。")
        d["questions"] = plan["questions"] = delegate_clarify.pending(d, plan["questions"], brief, planner)
        if plan["questions"]:
            work["requires"] = [planner.done("已保留设计草稿，先独立核对待确认事项")]
            decisions.queue(d, work, d["questions"], resume="planning", plan=plan, literal=literal)
            return
        repair.plan(d, work, brief, plan, planner, literal=literal)
    if cycle.get("batch_id") and work["points"] and not d["questions"]:
        with service.ws.transaction() as db:
            shared = delegate_batch.draft_reads(db, cycle, brief)
        if shared:
            d["generated"] = len(work["rows"]) - d["reused"]
            planner.output(f"本批已有 {shared} 条匹配的只读接口用例，沿用草稿并独立复核。")
    if d["points"]:
        planner.output("、".join(d["points"])[:1500])
    work["requires"] = [planner.done(f"规划 {len(d['points'])} 个测试点 · 复用 {d['reused']} 条")]
    if not d["questions"] and not work.get("strategy"):
        d["stage"] = "generation" if work["points"] else "review"


def _generation(service, cycle, d, work, brief):
    start = work["cursor"]
    size = 1 if work.get("single_left") else planning.BATCH_SIZE
    points = work.get("repair") or work["points"][start:start + size]
    label = "局部重新生成" if work.get("repair") else f"用例生成 · 第 {start // planning.BATCH_SIZE + 1} 批"
    if work.get("single_left"):
        label += f" · 测试点 {start + 1}"
    batch = Node(service, cycle, "generator", label)
    replacing = {(p["title"], p["source"]) for p in work.get("repair", [])}
    previous = [r["content"]["title"] for r in work["rows"] if (r["point"], r["source"]) not in replacing]
    context = dict(requirement=brief, history=work["context"]["history"], previous=previous)
    if (not cycle.get("allow_writes") and d.get("p7") and not d["questions"]
            and "case-repair" in cycle.get("_skills", {}) and acceptance.valid(d)):
        controller_plan.require(cycle, "case-repair")
        context.update(repair_sources=d["criteria"], repair_cards=d["acceptance"],
                       targeted=bool(work.get("repair")), corrections=[])
    try:
        result = batch.call(model.generate, points, context, generator=True)
    except InvalidResult as exc:
        return delegate_recovery.generation(cycle, batch, exc, points)
    for message in context.get("corrections", []):
        repair.note(d, batch, message)
    rows = repair.merge(work, points, result)
    if not work.pop("repair", None):
        work["cursor"] += len(points)
        if work.get("single_left"):
            work["single_left"] -= len(points)
    d["generated"] = len(work["rows"]) - d["reused"]
    for row in rows:
        batch.output("已起草 · " + row["content"]["title"])
    work["requires"] = [batch.done(f"本批 {len(rows)} 条，等待独立复核")]
    if work.get("repair_queue"):
        work["repair_index"] += 1
        repair.next_repair(work)
        return
    delegate_recovery.finish_generation(service, cycle)


def _review(service, cycle, d, work, brief):
    def correct(issues, node):
        if "_skills" in cycle:
            if "case-repair" not in cycle["_skills"]:
                raise checks.RequiresNewCycle("用例复核未通过，本轮未启用「用例修正」。请核对项目技能并重新授权。")
            controller_plan.invoke(cycle, "case-repair", d, work, issues, node)
        else:
            repair.target(d, work, issues, node)
        if d["questions"] and not d.get("pending_decisions") and d.get("p7"):
            design.quality_gaps(service, cycle, issues)

    rows = work["rows"]
    if parts := work.get("review_parts"):
        offset = parts["cursor"]
        size = 1 if parts.get("single_left") else model.REVIEW_SIZE
        subset = rows[offset:offset + size]
        reviewer = Node(service, cycle, "reviewer", f"独立用例复核 · 第 {offset + 1} 至 {offset + len(subset)} 条")
        try:
            result = reviewer.call(model.review, brief, subset)
        except InvalidResult as exc:
            delegate_recovery.review(cycle, reviewer, exc, subset)
        else:
            for fix in result.get("repairs", []):
                fix["row"] += offset
            parts["reports"].append(result)
            parts["cursor"] += len(subset)
            if parts.get("single_left"):
                parts["single_left"] -= 1
            prior = reviewer.done(result["summary"])
            work["requires"] = [prior]
        if not delegate_recovery.finish_review(service, cycle):
            return
        reports = work.pop("review_parts")["reports"]
        reviewer = Node(service, cycle, "reviewer", "合并全量覆盖复核结论")
        report = dict(summary="\n".join(r["summary"] for r in reports),
                      issues=list(dict.fromkeys(q for r in reports for q in r["issues"])),
                      repairs=[f for r in reports for f in r.get("repairs", [])])
    else:
        if d.get("p6"):
            validator = Node(service, cycle, "analyst", "逐项核对验收条件与断言")
            if "case-repair" in cycle.get("_skills", {}):
                controller_plan.require(cycle, "case-repair")
                if count := repair.split_read_assertions(rows, brief):
                    message = f"已按原文拆分 {count} 条 GET 请求和响应断言，保留请求与预期值，重新核对覆盖。"
                    repair.note(d, validator, message)
                    controller_plan.change(cycle, message)
            issues = repair.local_issues(d, rows)
            if issues:
                correct(issues, validator)
                return
            work["requires"] = [validator.done(f"{len(d['criteria'])} 项验收条件已有对应断言")]
        else:
            checks.validate_batch(cycle, rows)
        validator = Node(service, cycle, "analyst", "操作依据与授权核对")

        def local():
            for i, row in enumerate(rows, 1):
                validator.output(f"核对第 {i}/{len(rows)} 条 · {row['point']}")
                # No browser or business request in this phase.
                checks.check_source(cycle, row)
            return validator.done("原文、数据和断言依据已核对")

        # Only an entirely read-only, locally proven subset can use abbreviated review.
        local_subset = d.get("deferred_criteria") and not delegate_dependencies.has_writes(d)
        if len(rows) > model.REVIEW_SIZE and not local_subset and "exploration" not in d:
            work["requires"] = [local()]
            work["review_parts"] = dict(cursor=0, reports=[])
            return
        reviewer = Node(service, cycle, "reviewer", "独立用例质量与覆盖复核")
        if local_subset:
            checks.validate_batch(cycle, rows)
            prior = local()
            report = dict(summary="仅复核已确认的独立只读检查，未确认项保留为覆盖缺口。", issues=[])
        elif "exploration" in d:
            delegate_explore.verify(cycle, rows)
            checks.validate_batch(cycle, rows)
            prior = local()
            report = dict(summary="本机已逐条比对链接名称、同源路径与导航断言，未增加输入或提交操作。", issues=[])
        elif query := delegate_contract.visible_query(cycle):
            if (len(rows) != 1 or rows[0]["source"] != query["source"]
                    or rows[0]["content"]["steps"] != query["content"]["steps"]
                    or rows[0]["content"]["precondition"].strip()):
                raise Conflict("单步查询与原文的操作或文案不一致，未执行。")
            checks.validate_batch(cycle, rows)
            prior = local()
            report = dict(summary="本机已核对单次点击与可见文案，未增加输入、前置条件或其他操作。", issues=[])
        elif d.get("html_probe"):
            prior = local()
            if len(rows) != 1 or rows[0] != delegate_html.probe(cycle):
                raise Conflict("可用性检查的请求或预期与原文不符。")
            report = dict(summary="本机已复核单次请求、授权入口、响应断言与证据范围。", issues=[])
        else:
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="nasus-evidence") as pool:
                validation = pool.submit(local)
                try:
                    report = reviewer.call(model.review, brief, rows)
                except InvalidResult as exc:
                    validation.result()
                    delegate_recovery.review(cycle, reviewer, exc, rows)
                    delegate_recovery.finish_review(service, cycle)
                    return
                prior = validation.result()
    questions = report["issues"]
    if questions and not report.get("repairs") and "case-repair" in cycle.get("_skills", {}):
        remaining = delegate_clarify.navigation_questions(cycle, rows, questions)
        if remaining != questions:
            controller_plan.require(cycle, "case-repair")
            note = "已对照每条原文核对独立导航场景。各自从授权入口开始，页面文案只核对可见文字，不限定标题或区域。"
            repair.note(d, reviewer, note)
            controller_plan.change(cycle, note)
            if not remaining:
                report["summary"] = note
            questions = remaining
    d.update(review=report["summary"], questions=delegate_clarify.pending(d, questions, brief, reviewer))
    if d["questions"]:
        work.update(requires=[prior, reviewer.done(d["review"])], plans=[])
        fixes = [(item["row"] - 1, item["reason"]) for item in report.get("repairs", [])]
        if fixes:
            work["rejected"] = [(rows[i]["point"], rows[i]["source"]) for i, _ in fixes]
        decisions.queue(d, work, d["questions"], resume="review", fixes=fixes)
        return
    if report.get("repairs"):
        if d.get("p6"):
            issues = [(item["row"] - 1, item["reason"]) for item in report["repairs"]]
            correct(issues, reviewer)
            return
        d["questions"].extend(item["reason"] for item in report["repairs"])
    work.update(requires=[prior, reviewer.done(d["review"])], plans=[])
    if not d["questions"]:
        d["stage"] = "admission"


def _compile(service, cycle, d, work, brief):
    index = len(work["plans"])
    row = work["rows"][index]
    node = Node(service, cycle, "analyst", f"执行计划核验 · {index + 1}/{len(work['rows'])}")
    try:
        with (model_diagnostics.bind(node.diagnostic),
              execution.model_scope(service.ws, cycle, node.ref, cycle.get("_model", ""))):
            plan = checks.compile_case(service.ws, cycle, row, node.output, feedback=work.pop("feedback", ""),
                                       output_limit=work.pop("output_limit", None))
        try:
            env = delegate_environment.expected(cycle, dict(plan, basis=row["source"]))
        except Conflict as exc:
            raise checks.NeedsInput(str(exc)) from None
        if env:
            if sum(r["source"] == row["source"] for r in work["rows"]) != 1:
                raise checks.NeedsInput("同一会话步骤对应多条用例，无法唯一绑定测试实例。")
            node.output("环境准备计划 · " + delegate_environment.describe(env))
            plan["environment"] = env
        node.recovered(work)
    except checks.NeedsInput as exc:
        work["requires"] = [node.done("未能编译该用例，核对其余场景是否独立")]
        return design.admission_gap(service, cycle, row, exc)
    except checks.RequiresNewCycle as exc:
        if len(d["criteria"]) < 2:
            raise
        work["requires"] = [node.done("不扩大本轮授权，单独核对其余独立场景")]
        return design.admission_gap(service, cycle, row, exc)
    except (InvalidResult, provider.OutputTruncated) as exc:
        if isinstance(exc, provider.OutputTruncated):
            exc.node = node.ref[2]
        else:
            exc.origin = node.ref
        node.output(str(exc), "activity.failed")
        work["requires"] = [node.ref[0]]
        if (not exc.unknown and len(d["criteria"]) > 1 and not _can_retry(cycle, work)
                and "case-repair" in cycle.get("_skills", {})):
            if getattr(exc, "path", ""):
                node.diagnostic(exc.path, exc.category, "isolated", "本项计划无法验证，已停止该项操作。")
            work.pop("field_retry", None)
            return design.admission_gap(service, cycle, row, exc)
        raise
    if "_skills" in cycle:
        try:
            controller_plan.require(cycle, controller_plan.action(plan))
        except Conflict as exc:
            # A missing or changed grant invalidates the frozen plan as a whole.
            raise checks.RequiresNewCycle(str(exc)) from None
    try:
        access = controller_actions.partial_access(cycle, row["source"], plan["steps"])
    except Conflict as exc:
        work["requires"] = [node.done("操作范围发生变化，重新核对其余场景")]
        return design.admission_gap(service, cycle, row, checks.NeedsInput(str(exc)))
    if plan["auto_ui"]:
        from . import cycle_business, cycle_ui
        if cycle_business.dynamic(plan["steps"]):
            node.output("按原文核验浏览器步骤 · " + " → ".join(cycle_ui.LABELS[s["action"]] for s in plan["steps"]))
            if any(s["action"] == "upload" for s in plan["steps"]):
                node.output("执行时生成合成测试文件，仅使用需求中的文件名，不读取本机文件。")
        if d.get("deferred_criteria") and not plan.get("environment"):
            node.output("独立场景 · " + ("已复核 Agent 写入授权，串行执行" if access else "Agent 仅执行只读操作"))
    work["plans"].append(plan)
    label = "浏览器" if plan["auto_ui"] else "接口"
    work.setdefault("compiled", []).append(node.done(f"{label} · {len(plan['steps'])} 步 · " + row["point"]))
    if ("_skills" in cycle and "exploration" not in d and cycle["model_planning"] and not controller_plan.serial(cycle)
            and len(work["plans"]) == len(work["rows"]) > 1):
        _schedule(service, cycle, work)


def _schedule(service, cycle, work):
    node = Node(service, cycle, "controller", "主控安排独立用例顺序")
    items = [dict(number=i, title=row["content"]["title"][:120], steps=len(compiled["steps"]),
                  skill=controller_plan.action(compiled))
             for i, (row, compiled) in enumerate(zip(work["rows"], work["plans"], strict=True), 1)]
    try:
        schedule = node.call(model.schedule, items, controller=True)
    except (UnsafeProposal, ReviewObjection) as exc:
        # This final scheduling node covers every case. An attempted execution
        # or unresolved objection here cannot be attributed to one scenario.
        node.diagnostic(exc.path, exc.category, "blocked", "全局排程包含额外指令或异议，本轮未启动执行。")
        raise provider.ModelError(str(exc), unknown=exc.unknown) from None
    except InvalidResult as exc:
        if exc.unknown:
            raise
        if exc.path:
            node.diagnostic(exc.path, exc.category, "isolated", "已丢弃排序建议，按本机核验的范围调度。")
        schedule = None
    if schedule:
        work["schedule"] = schedule
        text = "执行顺序 " + " → ".join(map(str, schedule["order"])) + f" · 最大并行 {schedule['parallelism']} 条"
    else:
        text = "主控模型不可用或未返回有效的完整排序，沿用本机调度，不增加或删减用例"
        controller_plan.change(cycle, text)
    work["compiled"].append(node.done(text))


_HANDLERS = {"analysis": _analysis, "planning": _planning, "generation": _generation,
             "review": _review, "admission": _compile}


def _publish(db, cycle):
    """No user input, model call or browser I/O while publishing and binding the complete scope."""
    d, work = cycle["delegation"], cycle["_work"]
    run = cycle["runs"][-1]
    node = (new_id(), "reviewer", "复核通过 · 自动纳入")
    execution._start(db, cycle, node, work["compiled"], "固定需求、用例和执行计划版本")
    scope.validate(db, cycle["project_id"], work["context"])
    if not d.get("batched_planning") and len(work["rows"]) > 50:
        raise checks.RequiresNewCycle("原周期只授权纳入 50 条用例。请新建全程测试以授权完整范围。")
    if not acceptance.valid(d):
        raise Conflict("验收条件与已复核的原文关联发生变化，未纳入执行。")
    if d.get("deferred_criteria"):
        for row, plan in zip(work["rows"], work["plans"], strict=True):
            controller_actions.partial_access(cycle, row["source"], plan["steps"])
    basis = state.execution_basis(cycle)
    delegate_grant.pin_reads(cycle)
    origins = delegate_batch.bind(db, cycle) if cycle.get("batch_id") else {}
    publication = run["id"] if run.get("read_source_run") else cycle["id"]
    refs = scope.publish(db, cycle["project_id"], d["design_id"], d["design_revision"],
                         basis, work["rows"], publication, acceptance.sources(d))
    if d.get("p6"):
        repair.bind(d, work["rows"], refs)
    store.bind(db, cycle, refs, browser_authorized=cycle["browser_authorized"])
    for index, (case, row, plan) in enumerate(zip(cycle["cases"], work["rows"], work["plans"], strict=True)):
        if case["content"] != row["content"]:
            raise Conflict("纳入内容已变化，请重新核对。")
        case.update(plan, basis=row["source"], reused=bool(row.get("case_id")))
        if case.get("environment") != delegate_environment.expected(cycle, case):
            raise Conflict("环境准备计划与已核验场景不一致，未执行。")
        if owner := origins.get(case["case_id"]):
            case["batch_source_cycle_id"] = owner
        if "exploration" in d:
            path = d["exploration"]["links"][index]["path"]
            if (not case["auto_ui"] or plan["steps"] != cycle_intent.plan(row["content"], cycle["entry_path"])
                    or plan["steps"][-1]["path"] != path):
                raise Conflict("导航计划与探索时的路径不一致，未执行。")
            case["explored_path"] = path
        if row.get("based_on"):
            case["based_on"] = row["based_on"]
        payload = dict(**case["content"], id=case["case_id"], number=case["number"], point=row["point"],
                       version=case["revision"], state="confirmed")
        label = "复用历史用例" if case["reused"] else "nasus 自动纳入"
        execution.event(db, cycle, *node, "case.updated", "复用本批其他需求的用例设计" if owner else label, payload)
    if origins:
        controller_plan.change(cycle, f"复用本批其他需求的 {len(origins)} 条用例设计，独立执行并收集证据")
    run.update(case_ids=[r.case_id for r in refs], admission=node[0])
    if "_skills" in cycle:
        controller_plan.bind(cycle)
    delegate_grant.restore_reads(cycle)
    d["stage"] = "execution"
    cycle.pop("_work")
    text = f"本需求共 {len(refs)} 条用例 · 新增 {d['generated']} 条 · 复用 {d['reused']} 条"
    execution.event(db, cycle, *node, "activity.completed", text)
    store.record(cycle, text, run_id=run["id"])


def _tick(service, snapshot):
    with service.ws.transaction(write=True) as db:
        if not execution._checkpoint(db, snapshot):
            return None
        cycle = execution._current(db, snapshot)
        if reason := store.stale(db, cycle):
            cycle["stale_reason"] = reason
            state.block(db, cycle, reason)
            return None
        if service.stop.is_set():
            cycle.update(status="queued", _active=False)
            store.save(db, cycle)
            return None
        if cycle.get("login_required"):
            # A memory-only check. Never start or repeat a model call when
            # the authorizing window was closed or rebound between nodes.
            service.logins.require(cycle["project_id"], cycle["origin"], cycle["_login_id"])
        if cycle.get("_pending_write_grant"):
            delegate_grant.checkpoint(db, cycle)
            store.save(db, cycle)
        d, work = cycle["delegation"], cycle["_work"]
        decision = controller_loop.decide(cycle)
        controller_loop.record(cycle, decision.action, decision.reason, decision.target)
        if decision.operation == "recover":
            if work.get("needs_sessions"):
                controller_loop.record(cycle, "等待操作授权", work["design_stop"])
                state.block(db, cycle, work["design_stop"])
                return None
            if delegate_resume.recover(cycle):
                store.save(db, cycle, bump=False)
                return cycle
            d["recovery_exhausted"] = True
            controller_loop.record(cycle, "保留覆盖缺口", "现有证据和权限无法支持新的修复方案，停止重复设计")
            state.block(db, cycle, work["design_stop"])
            return None
        if decision.operation == "publish":
            _publish(db, cycle)
            store.save(db, cycle)
            return cycle
        # Persist the request boundary before any model I/O. An unclean restart
        # must not silently resubmit an in-flight, potentially billable request.
        stage = d["stage"]
        skill = controller_plan.begin_step(cycle) if "_skills" in cycle else None
        work["in_flight"] = True
        store.save(db, cycle, bump=False)
    try:
        args = (service, cycle, d, work, state.requirement(cycle))
        if decision.operation == "clarify":
            _decide(*args)
        elif decision.operation == "choose":
            controller_loop.choose(Node(service, cycle, "controller", "主控选择设计方案"), cycle)
        elif decision.operation == "observe":
            design.observe(service, cycle)
        elif decision.operation == "strategy":
            design.advance(*args)
        elif skill:
            controller_plan.invoke(cycle, skill, *args)
        else:
            _HANDLERS[stage](*args)
        if skill and not work.get("clarify") and decision.operation not in ("choose", "observe"):
            controller_plan.complete_step(cycle, stage)
        if d["questions"] and not d.get("pending_decisions"):
            # Local case-repair diagnostics cannot manufacture business questions.
            design.stop(d, work, "测试设计未通过质量检查。" + d["questions"][0])
    except (InvalidResult, provider.OutputTruncated) as exc:
        if skill:
            if "case-repair" not in cycle["_skills"]:
                raise
            controller_plan.require(cycle, "case-repair")
        if (stage == "planning" and not work.get("strategy") and not work.get("clarify")
                and isinstance(exc, InvalidResult) and not isinstance(exc, (PlanFormatError, UnboundPoints))):
            work["no_plan_fallback"] = True
            if not isinstance(exc, UnsafeProposal):
                work["no_plan_isolation"] = True
        if not repair.format_retry(d, work, exc):
            raise
        if isinstance(exc, provider.OutputTruncated):
            reason = note = f"{exc.node}的模型输出被截断，" + repair.compact_retry(d, work, exc)
        else:
            reason = "输出格式有误，仅重试当前节点，保留已完成的结果"
            note = work["feedback"]
        if skill:
            controller_plan.change(cycle, reason)
        controller_loop.record(cycle, "自动纠错", reason)
        retry = Node(service, cycle, "controller", "自动纠错")
        if isinstance(exc, InvalidResult) and exc.path:
            work["field_retry"] = dict(path=exc.path, category=exc.category, scope=repair._retry_key(d, work),
                                       objection=isinstance(exc, ReviewObjection), proposal=isinstance(exc, UnsafeProposal))
            model_diagnostics.write(service, cycle, getattr(exc, "origin", retry.ref), exc.path,
                                    exc.category, "retry", "已丢弃本次回复，仅重新请求未通过校验的节点。")
        repair.note(d, retry, f"自动纠错 · {note}")
        work["requires"] = [retry.done("仅重试当前节点，保留已完成的结果")]
    with service.ws.transaction(write=True) as db:
        current = execution._current(db, cycle)
        work["in_flight"] = False
        if (current["status"] == "running" and not service.stop.is_set()
                and not controller_loop.advanced(current, d, work)):
            design.stop(d, work, "本次处理未增加有效证据或推进任务，已停止重复调用。")
        current.update(delegation=d, _work=work)
        if skill:
            current["runs"][-1]["plan"] = controller_plan.plan(cycle)
        if d["questions"]:
            controller_loop.record(current, "等待业务决策", "现有证据仍无法确定业务规则", f"{len(d['questions'])} 项")
            state.block(db, current, delegate_clarify.reason(d, d["questions"]), questions=d["questions"])
            return None
        store.save(db, current, bump=False)
    return current


def advance(service, snapshot):
    """Advance completed checkpoints until a business decision or execution handoff."""
    cycle = snapshot
    try:
        while cycle and state.preparing(cycle):
            cycle = _tick(service, cycle)
        return cycle
    except (Conflict, provider.ModelError) as exc:
        unknown = isinstance(exc, provider.ModelError) and exc.unknown
        if isinstance(exc, InvalidResult) and exc.path and hasattr(exc, "origin") and not unknown:
            model_diagnostics.write(service, snapshot, exc.origin, exc.path, exc.category,
                                    "blocked", "校验未通过，已暂停当前节点。")
        message = "模型响应未知，可能已计费。未自动重试。" if unknown else str(exc)[:400]
        if isinstance(exc, provider.OutputTruncated) and exc.node:
            message = f"{exc.node} · {message}"
        with service.ws.transaction(write=True) as db:
            current = execution._current(db, snapshot)
            current["stale_reason"] = store.stale(db, current)
            if isinstance(exc, checks.RequiresNewCycle):
                current["delegation"]["requires_new_cycle"] = True
            state.block(db, current, current["stale_reason"] or message, unknown=unknown,
                        questions=[message] if isinstance(exc, checks.RequiresNewCycle) else [])
        return None
