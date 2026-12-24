"""Bind one explicit chat proposal to a cycle or a batch, exactly once."""
from __future__ import annotations

import json
import re

from pydantic import Field

from . import node_store
from .design import Contract
from .storage import Conflict, encode, one


class ChatLink(Contract):
    task_id: str = Field(min_length=1, max_length=100)
    turn_id: str = Field(min_length=1, max_length=100)


_STAGES = {"analysis": "评估需求", "planning": "规划测试点", "generation": "生成用例",
           "review": "复核覆盖与断言", "admission": "核对执行计划", "execution": "执行用例"}
_STATES = {"queued": "已排队", "paused": "已暂停", "waiting_login": "等待重新登录并授权",
           "waiting_fix": "等待修复", "awaiting_issue": "等待确认缺陷", "blocked": "测试受阻",
           "awaiting_signoff": "待人工签署", "returned": "已退回补测", "released": "已人工签署",
           "stale": "测试依据已变更，请重新核对范围"}
_KINDS = {"initial": "初测", "retry": "重试", "regression": "回归", "supplement": "补测"}


def _read(db, project, link):
    row = one(db, """SELECT json_extract(w.progress,'$.test_proposal')
        FROM agent_tasks t JOIN agent_work w ON w.task_id=t.id
        JOIN agent_messages m ON m.task_id=w.task_id AND m.turn_id=w.turn_id AND m.role='assistant'
        WHERE t.project_id=? AND t.id=? AND w.turn_id=?""",
              project, link["task_id"], link["turn_id"])
    return json.loads(row[0]) if row[0] else {}


def _proposal(db, cycle):
    proposal = _read(db, cycle["project_id"], cycle["chat"])
    expected = cycle["delegation"]
    if "requirements" in proposal or any(proposal.get(k) != expected[k] for k in ("design_id", "design_revision")):
        raise Conflict("对话中的全程测试提案与当前需求版本不符，请重新发起。")
    if proposal.get("cycle_id") not in (None, cycle["id"]):
        raise Conflict("这条消息已启动全程测试，请刷新对话查看原任务。")
    return proposal


def _snapshot(cycle):
    """Only bounded counts and system labels enter task history or later chat context."""
    d, run = cycle["delegation"], cycle["runs"][-1]
    status, stage = cycle["status"], d["stage"]
    report = run["report"]
    result = {k: report[k] for k in ("total", "passed", "failed", "unverified", "eligible")} if report else None
    label = _STAGES[stage] if status == "running" else _STATES[status]
    # Only plain version numbers may leave the cycle. Arbitrary environment
    # labels, URLs and build endpoint responses stay on the local card.
    version = run["build"] if re.fullmatch(r"[vV]?\d{1,8}(?:[.-]\d{1,8}){0,4}", run["build"]) else ""
    build = f" · 构建 {version}" if version else ""
    parts = [f"全程测试 · 第 {len(cycle['runs'])} 轮{_KINDS[run['kind']]}{build} · {label}"]
    if run.get("plan"):
        parts.append(f"主控计划第 {run['plan']['revision']} 版")
    if result:
        parts.append(f"通过 {result['passed']}/{result['total']}，失败 {result['failed']}，未验证 {result['unverified']}")
        for kind, name in (("failed", "失败"), ("unverified", "未验证")):
            indices = [str(i) for i, c in enumerate(report.get("coverage", []), 1) if c["status"] == kind]
            if indices:
                parts.append(f"验收条件 {'、'.join(indices)} {name}")
        issues = cycle["issues"]
        if issues:
            count = sum(i["state"] != "closed" for i in issues)
            parts.append(f"未关闭缺陷 {count} 条，已关闭 {len(issues) - count} 条")
        if status == "waiting_fix" and cycle["auto_regress"]:
            parts.append("正在等待新构建，发现后会自动回归")
    elif stage == "execution":
        parts.append(f"已返回 {len(run['results'])}/{len(cycle['cases'])} 条用例结果")
    elif d["criteria"]:
        parts.append(f"{len(d['criteria'])} 项验收条件，已准备 {d['generated'] + d['reused']} 条用例")
    if status == "stale":
        parts.append("已有结果仅供历史参考")
        if cycle["auto_regress"]:
            parts.append("自动回归已停止，请新建测试周期并重新授权")
    elif d.get("requires_new_cycle"):
        parts.append("原授权范围不适用，请核对需求和测试环境后重新发起")
    elif d.get("can_redesign"):
        parts.append("可在原消息中选择“重新推导测试设计”")
    elif d.get("recovery_exhausted"):
        parts.append("已保留验收条件和进度。现有依据下已停止重复设计，请查看受限原因")
    elif d.get("deferred_questions"):
        parts.append(f"有 {len(d['deferred_questions'])} 项尚未验证，存在覆盖缺口，暂不能准出")
    elif d.get("can_recheck"):
        parts.append("可在原消息中选择“复核已有回答”")
    elif d.get("can_continue"):
        parts.append("已有信息足够，请在原消息中选择“按已有信息继续”")
    elif d["questions"]:
        if d["answers"]:
            parts.append(f"已收到 {len(d['answers'])} 次补充")
        parts.append(f"请在原消息中补充 {len(d['questions'])} 项信息")
    elif status == "blocked":
        from . import browser_scope
        if info := browser_scope.options(cycle):
            count = len(info["pending_origins"])
            parts.append((f"发现 {count} 个待授权的浏览器服务" if count else "浏览器服务访问受阻")
                         + "，请在周期详情核对授权后从受阻用例继续，已完成的用例会保留")
        else:
            parts.append("请在原消息中核对原因后再继续")
    return dict(cycle_id=cycle["id"], run_id=run["id"], status=status, stage=stage,
                report=result, summary="。".join(parts) + "。")


def publish(db, cycle):
    """Publish in the cycle transaction, including the first, single-use authorization.

    Conversation turns can advance while a build is being watched. Never use the
    task's current turn, mutate its chat revision, or interrupt the model worker.
    """
    proposal = _proposal(db, cycle)
    snapshot = _snapshot(cycle)
    _record(db, cycle["chat"], proposal, snapshot, "全程测试")


def _batch_snapshot(batch):
    """Include only aggregate counters and system stage labels in chat context."""
    state = batch["status"]
    label = {"running": "进行中", "attention": "有需求待处理", "awaiting_signoff": "待人工签署",
             "released": "已人工签署"}[state]
    parts = [f"批量全程测试 · {label}", f"已出报告 {batch['reported']}/{batch['total']}，受阻 {batch['blocked']}"]
    for i, item in enumerate(batch["items"], 1):
        if item["status"] == "running":
            parts.append(f"第 {i} 项正在{_STAGES.get(item['stage'], '执行')}")
    if batch["case_total"]:
        parts.extend([f"用例通过 {batch['passed']}/{batch['case_total']}，失败 {batch['failed']}，"
                      f"未验证 {batch['unverified']}，复用 {batch['reused']}",
                      f"未关闭缺陷 {batch['open_issues']} 条，已关闭 {batch['closed_issues']} 条"])
    if batch["mixed_builds"]:
        parts.append("各需求的构建标识不同，请核对部署版本并在同一构建上回归")
    if any(item["status"] == "stale" for item in batch["items"]):
        parts.append("部分需求的测试依据已变更，原报告仅供历史参考")
    if batch["blocked"]:
        parts.append("可在批次详情中单独处理受阻需求")
    return dict(batch_id=batch["id"], status="blocked" if state == "attention" else state,
                summary="。".join(parts) + "。")


def publish_batch(db, project, chat, batch):
    proposal = _read(db, project, chat)

    def versions(items):
        return sorted((item["design_id"], item["design_revision"]) for item in items)

    pins = proposal.get("requirements", [])
    if len(pins) < 2 or versions(pins) != versions(batch["items"]):
        raise Conflict("对话中的批量测试提案与当前需求范围或版本不符，请重新发起。")
    if proposal.get("batch_id") not in (None, batch["id"]):
        raise Conflict("这条消息已启动批量测试，请刷新对话查看原批次。")
    _record(db, chat, proposal, _batch_snapshot(batch), "批量全程测试")


def _record(db, link, proposal, snapshot, label):
    if all(k in proposal and proposal[k] == v for k, v in snapshot.items()):
        return
    tid, turn = link["task_id"], link["turn_id"]
    db.execute("""UPDATE agent_work SET progress=json_set(progress,'$.test_proposal',json(?))
                  WHERE task_id=? AND turn_id=?""", (encode(proposal | snapshot), tid, turn))
    text = snapshot["summary"]
    db.execute("INSERT INTO agent_events(task_id,turn_id,kind,text) VALUES(?,?,'test.progress',?)",
               (tid, turn, text))
    db.execute("UPDATE agent_tasks SET updated_at=CURRENT_TIMESTAMP WHERE id=?", (tid,))
    key = "batch_id" if "batch_id" in snapshot else "run_id"
    run = snapshot[key]
    if snapshot["status"] == "queued" or proposal.get(key) != run:
        kind = "activity.started"
    elif snapshot["status"] == "running":
        kind = "progress"
    elif snapshot["status"] in ("blocked", "stale"):
        kind = "activity.blocked"
    elif snapshot["status"] in ("awaiting_signoff", "released"):
        kind = "activity.completed"
    else:
        kind = "activity.waiting"
    node_store.append(db, dict(id=tid, turn_id=turn, attempt=run), activity_id=run,
                      parent_activity_id=None, role="controller", label=label, kind=kind, text=text)


# This is a read-only question about the current conversation. Scope changes,
# general chat and explicit decisions must keep their own paths.
_QUERY = re.compile(
    r"(?:请|麻烦|帮我|给我|看下|看一下|告诉我|查看|查询|汇报|总结|现在|目前|当前|刚才|这次|上次|最近|最新|的|一下){0,8}"
    r"(?:(?:批量|批次|这批)?(?:全程|自动|本轮|回归)?测试(?:任务|周期)?(?:现在|目前|的|进行|执行|跑得|得|都){0,2}"
    r"(?:进度|进展|状态|结果|报告|情况|结论|怎么样|如何|到哪(?:一步)?|完成|结束|跑完|通过|测完|有问题|发现问题|发现缺陷)"
    r"|(?:回归|执行)(?:进度|结果|报告|状态|情况)|进度|结果|测完|跑完|测得|测到哪(?:一步)?|有哪些缺陷|哪些用例失败)"
    r"(?:怎么样|是什么|如何|到哪一步|到哪|到什么阶段)?[了没吗呢儿里啦吧呀啊？?。！!]*")


def refresh(db, project, proposal):
    """An edit to a requirement or case can invalidate a finished cycle between writes."""
    # A previously passed prerequisite can go stale while its dependent stays
    # queued. In that case no new cycle event will correct the cached status.
    if proposal.get("batch_id") and proposal["status"] != "released":
        from . import cycle_batches
        return proposal | _batch_snapshot(cycle_batches.status(db, project, proposal["batch_id"]))
    if proposal.get("cycle_id") and proposal["status"] not in ("queued", "running", "stale", "released"):
        from . import cycle_store
        current = cycle_store.detail(db, project, proposal["cycle_id"])
        if (current["status"] == "stale" or current["delegation"].get("can_continue")
                or current["delegation"].get("can_recheck")):
            return proposal | _snapshot(current)
    return proposal


def latest(db, task):
    row = db.execute("""SELECT json_extract(progress,'$.test_proposal')
                        FROM agent_work WHERE task_id=? AND json_type(progress,'$.test_proposal')='object'
                        ORDER BY rowid DESC LIMIT 1""", (task["id"],)).fetchone()
    return refresh(db, task["project_id"], json.loads(row[0])) if row else None


def query(db, task, command):
    if (command.intent != "auto" or command.resources or command.design_id or command.source_id
            or command.document_text or command.comparison or command.parallel_review
            or not _QUERY.fullmatch(re.sub(r"\s+", "", command.message))):
        return None
    proposal = latest(db, task)
    if not proposal:
        return None
    if not proposal.get("cycle_id") and not proposal.get("batch_id"):
        return "最近一份全程测试提案仍在等待授权，尚未开始执行。请在原消息中核对需求和测试环境。"
    return proposal["summary"]
