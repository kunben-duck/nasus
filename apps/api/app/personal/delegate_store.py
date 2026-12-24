"""Project-scoped, explicit delegation. The owning cycle is the durable task."""
from __future__ import annotations

import json
import re

from . import (controller_plan, cycle_events, cycle_runner, cycle_store as store,
               delegate_contract, delegate_coverage, delegate_decisions as decisions, delegate_explore, delegate_html,
               delegate_scope, preparation_report, skill_registry)
from .storage import Conflict, one

_TEMPLATE = ("environment", "build_path", "build_field", "auto_regress", "auto_bug",
             "parallel_review", "model_planning")


def defaults(db, project):
    """Only the newest launch can supply defaults. Later runs never renew consent."""
    row = db.execute("""SELECT json_extract(data,'$._template') FROM test_cycles
        WHERE project_id=? AND json_type(data,'$.delegation')='object'
        ORDER BY rowid DESC LIMIT 1""", (project,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def preparing(cycle):
    return "delegation" in cycle and cycle["delegation"]["stage"] != "execution"


def _validate_input(text):
    try:
        cycle_runner._check_input(text)
    except ValueError:
        raise Conflict("需求或补充信息中可能含凭据，请移除后再交给 nasus。") from None
    if not text.strip() or len(text) > 24000:
        raise Conflict("请提供有效需求，需求及全部澄清合计不超过 24000 字。")


def _initial():
    return dict(stage="analysis", summary="", risks=[], criteria=[], acceptance=[], strategies=[], response_unknown=False,
                questions=[], points=[], planning_batches=[], scenarios=[],
                review="", history_count=0, code_summary="", reused=0, generated=0, issue="")


def _reset(d):
    d.update(_initial())
    d.pop("dialogue_contract", None)
    d.pop("assertion_version", None)
    d.pop("recovery_exhausted", None)


def authorization(cycle):
    """Consent is scoped to the target and requirement, independent of the current plan.

    A login handle can be renewed and a regression has its own build binding.
    Neither a model proposal nor a preparation checkpoint can change this scope.
    """
    d = cycle["delegation"]
    keys = ("id", "project_id", "origin", "entry_path", "build_path", "build_field",
            "authorized", "browser_authorized", "allow_writes", "prepare_sessions",
            "login_required", "model_planning", "parallel_review", "auto_regress", "auto_bug")
    scope = dict({k: cycle.get(k) for k in keys}, design_id=d["design_id"],
                 design_revision=d["design_revision"], include_code=d["include_code"])
    if cycle.get("ui_agent"):
        scope.update(ui_agent=True, controller=cycle.get("_controller"))
        if cycle.get("ui_vision"):
            scope["ui_vision"] = True
    if cycle.get("browser_origins"):
        scope["browser_origins"] = list(cycle["browser_origins"])
    return scope


def start(db, cycle, command):
    if command.prepare_sessions and not command.allow_writes:
        raise Conflict("新建测试会话和发送准备消息需要先授权写入。")
    if not command.browser_authorized:
        raise Conflict("全程测试需要授权隔离浏览器操作和本机画面记录。")
    pid = cycle["project_id"]
    text = delegate_scope.requirement(db, pid, command.design_id, command.design_revision)
    _validate_input(text)
    # These nodes use schema-checked JSON only. No chat tools or native tool probe.
    models = one(db, """SELECT coalesce(analyst,active.id),coalesce(generator,active.id),
        coalesce(controller,active.id,analyst)
        FROM agent_settings LEFT JOIN models active ON active.active=1""")
    if not all(models):
        raise Conflict("请先在模型设置中配置分析和用例生成模型，可共用启用模型。")
    cycle.update(browser_authorized=True, _model=models[0], _generator=models[1], _work={},
                 _controller=models[2], _skills=skill_registry.snapshot(db, pid),
                 delegation=dict(_initial(), p6=True, batched_planning=True, repairs=[], coverage=[], decisions=[], clarification_rounds=0,
                                 agent_actions=[],
                                 design_id=command.design_id, design_revision=command.design_revision,
                                 requirement=text, answers=[], include_code=command.include_code))
    if command.ui_agent and "ui-automation" not in cycle["_skills"]:
        raise Conflict("使用主控模型操作页面前，请在项目中启用浏览器自动化。")
    cycle["_authorization"] = authorization(cycle)
    cycle["title"] = command.title.strip() or "全程测试 · " + " ".join(text.split())[:70]
    if command.remember:
        cycle["_template"] = {name: cycle[name] for name in _TEMPLATE}
        cycle["_template"].update(url=command.url.strip(), include_code=command.include_code,
                                  login_required=bool(command.login_id))
    store.queue(cycle, "initial", cycle["build"], "已授权 nasus 全程测试 · 需求 v" + str(command.design_revision))
    store.record(cycle, "仅纳入本需求复核通过的用例 · 隔离浏览器与同源接口 · " +
                 ("允许 Agent 写入" if command.allow_writes else "Agent 仅做只读操作") + " · 最终由人工准出")
    if command.prepare_sessions:
        store.record(cycle, "已授权按需新建独立测试会话，并在需要已有会话时发送合成测试消息。")


def requirement(cycle):
    data = cycle["delegation"]
    return "\n".join([data["requirement"], *data["answers"]])


def execution_basis(cycle):
    if "exploration" in cycle["delegation"]:
        from . import delegate_explore
        return delegate_explore.verify(cycle, cycle["_work"]["rows"])
    return requirement(cycle)


def stale(db, cycle):
    d = cycle["delegation"]
    if "_authorization" in cycle and not cycle_runner._same(cycle["_authorization"], authorization(cycle)):
        return "目标或权限与本周期的授权记录不一致，已停止执行。"
    try:
        text = delegate_scope.requirement(db, cycle["project_id"], d["design_id"], d["design_revision"])
        if text != d["requirement"]:
            return "需求原文已变更，请新建全程测试。"
        if preparing(cycle) and (context := cycle["_work"].get("context")):
            delegate_scope.validate(db, cycle["project_id"], context)
    except Conflict as exc:
        return str(exc)
    return ""


def can_continue(cycle):
    """Old blocked tasks can opt in to a newly supported, fully local check."""
    d = cycle["delegation"]
    return (cycle["status"] == "blocked" and not cycle.get("_active") and preparing(cycle)
            and not d.get("requires_new_cycle") and not d.get("pending_decisions")
            and not any(c["status"] in ("conflict", "missing") for c in d.get("acceptance", []))
            and bool(d["questions"]) and not cycle["cases"] and not cycle["runs"][-1]["results"]
            and (delegate_html.probe(cycle) is not None or
                 (d["stage"] in ("analysis", "planning", "admission") and delegate_contract.visible_query(cycle) is not None) or
                 (d["stage"] == "analysis" and not d.get("exploration_unresolved") and delegate_explore.supported(cycle)) or
                 (d["stage"] in ("analysis", "planning") and bool(delegate_contract.independent(cycle))) or
                 (d["stage"] == "analysis" and (delegate_coverage.explicit_echo(cycle) is not None
                                                or bool(delegate_coverage.explicit_navigation(cycle))))))


def design_gap(d):
    """Recognize the exact local coverage prompt produced before P14."""
    return d["stage"] == "planning" and bool(d["questions"]) and all(
        re.fullmatch(r"第 \d+ 条验收条件缺少可执行步骤，请明确操作与预期。", q) for q in d["questions"])


def can_recheck(cycle):
    """Offer one user-authorized re-evaluation of a pre-decision checkpoint."""
    d = cycle["delegation"]
    return (cycle["status"] == "blocked" and not cycle.get("_active") and preparing(cycle)
            and d.get("p6") and (design_gap(d) or ("decisions" not in d and bool(d.get("clarifications"))))
            and bool(d["questions"]) and not d.get("requires_new_cycle") and not d.get("response_unknown")
            and not cycle["cases"] and not cycle["runs"][-1]["results"])


def continue_design(cycle, command):
    """Only explicit clarification/retry can restart a blocked design, never a P4 run action."""
    if cycle["status"] != "blocked" or cycle.get("_active"):
        raise Conflict("任务尚未到达可继续的设计阶段。")
    d = cycle["delegation"]
    if d.get("requires_new_cycle"):
        raise Conflict(d["issue"])
    previous = cycle["_work"]
    if command.action == "continue_design" and not command.note.strip() and can_continue(cycle):
        cycle["_work"] = {}
        _reset(d)
        note = "沿用原需求和全部补充，本机重新核对操作和断言"
    elif command.action == "continue_design" and not command.note.strip() and can_recheck(cycle):
        redesign = design_gap(d)
        decisions.hydrate(d)
        cycle["_work"] = dict(requires=previous.get("requires", []))
        _reset(d)
        for field in ("html_probe", "exploration", "exploration_unresolved", "pending_decisions",
                      "deferred_questions", "deferred_criteria"):
            d.pop(field, None)
        note = ("按已有需求和补充重新推导测试设计" if redesign else "已导入旧版澄清记录，按已有回答重新核对业务规则")
    elif command.action == "clarify" and d["questions"] and (command.note.strip() or command.replies):
        delta = decisions.submit(d, command)
        _validate_input(requirement(cycle))
        # Only user answers are evidence. Never append model questions as requirements.
        # Replan against the full reply. Keep drafts only as candidates, never
        # reuse the prior review, compiled plan or any authorizations from text.
        old = cycle["_work"]
        cycle["_work"] = {}
        if old.get("requires"):
            cycle["_work"]["requires"] = old["requires"]
        if delta:
            cycle["_work"]["incremental"] = delta
        if d.get("p6") and d["stage"] in ("review", "admission") and old.get("rows"):
            rejected = {tuple(pair) for pair in old.get("rejected", [])}
            if d["stage"] == "admission" and len(old["plans"]) < len(old["rows"]):
                failed = old["rows"][len(old["plans"])]
                rejected.add((failed["point"], failed["source"]))
            changed = {rule for rule, card in zip(d["criteria"], d.get("acceptance", []))
                       if delta and card["id"] in delta["affected"]}
            rows = [r for r in old["rows"] if (r["point"], r["source"]) not in rejected
                    and not any(rule in r["source"] or r["source"] in rule for rule in changed)]
            cycle["_work"]["cache"] = {"rows": rows, "context": old["context"]}
        _reset(d)
        d.pop("deferred_criteria", None)
        d.pop("deferred_questions", None)
        d.pop("html_probe", None)
        d.pop("exploration", None)
        d.pop("exploration_unresolved", None)
        note = ("已逐题保存业务决策，增量核对 " + "、".join(delta["affected"]) if delta
                else "已补充需求，将重新评估并复核覆盖")
    elif command.action == "retry" and not d["questions"]:
        if d.get("recovery_exhausted"):
            raise Conflict("相同依据下可用的恢复方案已用尽，保留已完成的工作。请查看受限原因。")
        if (cycle["cases"] or cycle["runs"][-1]["results"] or cycle["runs"][-1].get("activities")):
            raise Conflict("已有执行记录，不能通过测试准备重试重新提交操作。")
        # Older versions saved only this exact error, without usage or a retry strategy.
        legacy_cut = d["issue"] == "模型输出被截断，请检查模型和网关的输出限制。" and not d.get("response_unknown")
        d["issue"] = ""
        if cycle["runs"][-1].pop("exploration_network", None):
            cycle["runs"][-1]["native_page_network"] = True
        note = "已确认重试，从未完成的设计节点继续"
        work = cycle["_work"]
        if work.get("design_stop"):
            # Preserve even an older failed strategy. The controller evaluates
            # possible repairs at a fresh checkpoint before any model request.
            note = "沿用本周期授权和已复核的验收条件，仅恢复受限场景"
        # An increased limit was for one automatic attempt only. In particular,
        # a gateway that rejected it must not be sent the same override on resume.
        work.pop("output_limit", None)
        if (not work.get("design_stop") and d.get("p6") and not d.get("p7")
                and d["stage"] in ("planning", "generation", "review", "admission")
                and not cycle["cases"] and not cycle["runs"][-1]["results"] and "quality" in work):
            rules = delegate_coverage.checklist(requirement(cycle), d["criteria"], answers=d["answers"])
            if rules != d["criteria"] and any(delegate_coverage.ui_step(rule) for rule in rules):
                # An older checkpoint may still contain a separate point for each
                # setup action or a scope-only reply. Discard its downstream drafts.
                d.update(stage="planning", criteria=rules, points=[], reused=0, generated=0, review="", coverage=[])
                cycle["_work"] = dict(context=work["context"], requires=work["requires"],
                                      quality={**work["quality"], "criteria": rules})
                note = "已按原需求与补充重新核对连续操作，从测试点设计继续"
                d["repairs"].append(note)
        if legacy_cut and not work.get("design_stop") and cycle["_work"] is previous:
            from . import delegate_repair
            note += "，" + delegate_repair.compact_retry(d, work)
    else:
        raise Conflict("请核对待答问题或从未完成的节点重试。")
    cycle.setdefault("_authorization", authorization(cycle))
    d["response_unknown"] = False
    cycle.update(status="queued", _active=False)
    if "_skills" in cycle:
        if cycle["_work"] is previous:
            for task in controller_plan.plan(cycle)["tasks"]:
                if task["status"] == "blocked":
                    task.update(status="pending", reason="")
            controller_plan.change(cycle, note)
        else:
            controller_plan.reset(cycle, note)
    store.record(cycle, note, run_id=cycle["runs"][-1]["id"])


def block(db, cycle, message, *, questions=(), unknown=False):
    controller_plan.blocked(cycle, message)
    d = cycle["delegation"]
    if unknown:
        for item in [*d.get("planning_batches", []), *cycle.get("_work", {}).get("planning_jobs", [])]:
            if item["status"] == "running":
                item.update(status="blocked", issue="本批模型响应未知，未自动重发。")
    d.update(issue=message, questions=list(questions), response_unknown=unknown)
    cycle.update(status="stale" if cycle["stale_reason"] else "blocked", _active=False)
    if (questions and "decisions" in d and not d.get("pending_decisions")
            and not d.get("requires_new_cycle") and not can_continue(cycle)):
        # Local admission and browser diagnostics have no model-originated choices.
        items = decisions.candidates(d, questions)
        d["pending_decisions"] = [decisions.waiting(item) for item in items]
        d["questions"] = [item["question"] for item in items]
        if d["clarification_rounds"] >= decisions.MAX_ROUNDS:
            d["deferred_questions"] = list(d["questions"])
    rid = cycle["runs"][-1]["id"]
    kind = "activity.unknown" if unknown else "activity.blocked"
    cycle_events.finish_open(db, cycle["id"], rid, kind, message)
    if preparation_report.stopped(cycle):
        # Freeze before a retry or grant clears the rejected strategies. No run.report or release decision.
        cycle["_preparation_report"] = preparation_report.build(cycle, store.now())
        store.record(cycle, "已生成测试准备诊断报告 · 本轮未执行用例", run_id=rid)
    store.record(cycle, message, run_id=rid)
    store.save(db, cycle)
