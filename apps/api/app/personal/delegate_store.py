"""Project-scoped, explicit delegation. The owning cycle is the durable task."""
from __future__ import annotations

import json
import re

from . import cycle_events, cycle_runner, cycle_store as store, delegate_scope
from .storage import Conflict, one

_TEMPLATE = ("environment", "build_path", "build_field", "auto_regress", "auto_bug",
             "parallel_review", "model_planning", "explore")


def defaults(db, project):
    """Only the newest launch can supply defaults. Later runs never renew consent."""
    row = db.execute("""SELECT json_extract(data,'$._template') FROM test_cycles
        WHERE project_id=? AND json_type(data,'$.delegation')='object'
        ORDER BY rowid DESC LIMIT 1""", (project,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def preparing(cycle):
    return "delegation" in cycle and cycle["delegation"]["stage"] != "execution"


def upgrade_blocker(cycle):
    """Offer retry for the retired local rule without inventing a user answer or auto-resuming."""
    d = cycle["delegation"]
    if (cycle["status"] == "blocked" and d["stage"] == "analysis" and not d.get("unknown")
            and "自主纠错上限" in d.get("issue", "") and len(d.get("questions", [])) == 1
            and re.fullmatch(r"AC-[0-9]{3} 条件描述与证据的否定限制不符，请核对原意。", d["questions"][0])):
        d.update(questions=[], issue="旧版因否定表达差异暂停。授权重试后将按原需求重新评估并复核语义。")
        cycle["_work"].pop("repair", None)


def _validate_input(text):
    try:
        cycle_runner._check_input(text)
    except ValueError:
        raise Conflict("需求或补充信息中可能含凭据，请移除后再交给 nasus。") from None
    if not text.strip() or len(text) > 24000:
        raise Conflict("请提供有效需求，需求及全部澄清合计不超过 24000 字。")


def _initial():
    return dict(stage="analysis", summary="", risks=[], criteria=[], acceptance=[], unknown=False, questions=[], points=[],
                review="", history_count=0, code_summary="", reused=0, generated=0, issue="")


def start(db, cycle, command):
    if not command.browser_authorized:
        raise Conflict("全程测试需要授权隔离浏览器操作和本机画面记录。")
    pid = cycle["project_id"]
    text = delegate_scope.requirement(db, pid, command.design_id, command.design_revision)
    _validate_input(text)
    # These nodes use schema-checked JSON only. No chat tools or native tool probe.
    models = one(db, """SELECT coalesce(analyst,active.id),coalesce(generator,active.id)
        FROM agent_settings LEFT JOIN models active ON active.active=1""")
    if not all(models):
        raise Conflict("请先在模型设置中配置分析和用例生成模型，可共用启用模型。")
    cycle.update(browser_authorized=True, _model=models[0], _generator=models[1], _work={},
                 delegation=dict(_initial(), repairs=[], repair_calls=0,
                                 design_id=command.design_id, design_revision=command.design_revision,
                                 requirement=text, answers=[], include_code=command.include_code))
    cycle["title"] = command.title.strip() or "全程测试 · " + " ".join(text.split())[:70]
    if command.remember:
        cycle["_template"] = {name: cycle[name] for name in _TEMPLATE}
        cycle["_template"].update(url=command.url.strip(), include_code=command.include_code,
                                  login_required=bool(command.login_id))
    store.queue(cycle, "initial", cycle["build"], "已授权 nasus 全程测试 · 需求 v" + str(command.design_revision))
    store.record(cycle, "仅纳入本需求复核通过的用例 · 隔离浏览器与同源接口 · " +
                 ("允许写入" if command.allow_writes else "只读请求") + " · 最终由人工准出")


def requirement(cycle):
    data = cycle["delegation"]
    return "\n".join([data["requirement"], *data["answers"]])


def stale(db, cycle):
    d = cycle["delegation"]
    try:
        text = delegate_scope.requirement(db, cycle["project_id"], d["design_id"], d["design_revision"])
        if text != d["requirement"]:
            return "需求原文已变更，请新建全程测试。"
        if preparing(cycle) and (context := cycle["_work"].get("context")):
            delegate_scope.validate(db, cycle["project_id"], context)
    except Conflict as exc:
        return str(exc)
    return ""


def continue_design(cycle, command):
    """Only explicit clarification/retry can restart a blocked design, never a P4 run action."""
    if cycle["status"] != "blocked" or cycle.get("_active"):
        raise Conflict("任务尚未到达可继续的设计阶段。")
    d = cycle["delegation"]
    if command.action == "clarify" and d["questions"] and command.note.strip():
        d["answers"].append(command.note.strip())
        _validate_input(requirement(cycle))
        # Only user answers are evidence. Never append model questions as requirements.
        d.update(_initial())
        cycle["_work"] = {}
        note = "已补充需求，将重新评估并复核覆盖"
    elif command.action == "retry" and not d["questions"]:
        d["issue"] = ""
        d["unknown"] = False
        cycle["_work"]["explicit_retry"] = True
        note = "已确认重试，从未完成的设计节点继续"
    else:
        raise Conflict("请核对待答问题或从未完成的节点重试。")
    cycle.update(status="queued", _active=False)
    store.record(cycle, note, run_id=cycle["runs"][-1]["id"])


def block(db, cycle, message, *, questions=(), unknown=False):
    d = cycle["delegation"]
    d.update(issue=message, questions=list(questions), unknown=unknown)
    cycle.update(status="stale" if cycle["stale_reason"] else "blocked", _active=False)
    rid = cycle["runs"][-1]["id"]
    kind = "activity.unknown" if unknown else "activity.blocked"
    cycle_events.finish_open(db, cycle["id"], rid, kind, message)
    store.record(cycle, message, run_id=rid)
    store.save(db, cycle)
