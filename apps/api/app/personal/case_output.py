"""Versioned views of committed test cases, never model JSON or executable code."""
from __future__ import annotations

import json

from . import node_output, node_store
from .agent_budget import check_current
from .storage import new_id, one


def _feature(content):
    """A candidate feature. User text cannot create additional Gherkin steps."""
    def line(value):
        return r"\n".join(value.splitlines()).strip()

    lines = ["Feature: 用例验证", "", "  Scenario: " + line(content["title"])]
    if line(content["precondition"]):
        lines.append("    Given " + line(content["precondition"]))
    for step in content["steps"]:
        lines.append("    When " + line(step["action"]))
        lines.append("    Then " + line(step["expected"]))
    return "\n".join(lines) + "\n"


def _source(db, task, identifier):
    return dict(one(db, """SELECT activity_id, parent_activity_id, role, label FROM agent_output
        WHERE task_id=? AND run_id=? AND activity_id=? AND kind='activity.started' LIMIT 1""",
        task["id"], task["attempt"], identifier))


def _script(db, task, node, case, before):
    data = {"id": case["id"], "title": case["title"], "version": case["version"],
            "language": "gherkin", "before": before, "after": _feature(case)}
    node_store.append(db, task, **node, kind="script.updated", item_id=case["id"],
                      text=f"已生成候选脚本 v{case['version']}，尚未执行", detail=node_output.safe_json(data))


def created(db, task, identifier, kind, body):
    """Commit the visible case in the same transaction as its authoritative draft."""
    source = node_output.current_id()
    if not source:
        return
    reuse = kind == "reuse"
    number = "草稿-" + identifier[:8]
    if reuse or body.get("case_id"):
        # Use the exact approved/imported revision selected by planning. A newer
        # revision may appear before the user accepts a staged proposal.
        ref = one(db, """SELECT c.number, p.title, r.content FROM cases c JOIN points p ON p.id=c.point_id
            JOIN designs d ON d.id=p.design_id JOIN revisions r ON r.case_id=c.id
            WHERE d.project_id=? AND c.id=? AND r.revision=?""",
            task["project_id"], body["case_id"], body["revision"])
        number = ref["number"] or "TC-" + body["case_id"][:12]
    if reuse:
        content = json.loads(ref["content"])
        point = ref["title"]
        version = body["revision"]
    else:
        content = body["content"]
        point = body["point"]
        version = body.get("revision", 0) + 1
    case = dict(id=identifier, number=number, title=content["title"], precondition=content["precondition"],
                steps=content["steps"], point=point, state="reuse" if reuse else "draft", version=version)
    node_store.append(db, task, **_source(db, task, source), kind="case.updated", item_id=identifier,
                      text="已选取可复用用例" if reuse else "已保存用例草稿", detail=node_output.safe_json(case))


def handoff(ws, task, producer, label):
    """Dispatch once per completed group. Never hold a DB lock across node callbacks."""
    if not producer:
        return
    with ws.transaction() as db:
        rows = db.execute("""SELECT e.detail, json_extract(i.body,'$.original') AS prior
              FROM agent_output e JOIN agent_items i
                ON e.item_id=i.id AND e.task_id=i.task_id AND e.turn_id=i.turn_id
              WHERE e.task_id=? AND e.run_id=? AND e.activity_id=? AND e.kind='case.updated'
              ORDER BY e.seq""", (task["id"], task["attempt"], producer)).fetchall()
    if not rows:
        return
    with node_output.activity("script", label, requires=(producer,)) as script:
        with ws.transaction(write=True) as db:
            check_current(db, task)
            node = _source(db, task, script.identifier)
            for row in rows:
                case = json.loads(row["detail"])
                baseline = json.loads(row["prior"]) if row["prior"] else None
                _script(db, task, node, case, _feature(baseline) if baseline else "")


def resume_pending(ws, task):
    """Recover an interruption between committing the cases and handing off their scripts."""
    if not node_output.current_id():
        return
    with ws.transaction() as db:
        rows = db.execute("""SELECT item_id, detail FROM agent_output WHERE seq IN (
            SELECT max(seq) FROM agent_output
            WHERE task_id=? AND turn_id=? AND kind IN ('case.updated','script.updated')
            GROUP BY item_id HAVING sum(kind='script.updated')=0)
            ORDER BY seq""", (task["id"], task["turn_id"])).fetchall()
    pending = [case for row in rows if (case := json.loads(row["detail"]))["state"] != "rejected"]
    if pending:
        # Only repeat the saved, sanitized view in this attempt. Do not duplicate
        # draft records, make model requests or link IDs across attempts.
        with node_output.activity("generator", "恢复未交接的用例") as source:
            for case in pending:
                node_output.structured_event("case.updated", "已接收上次保存的用例", case)
        handoff(ws, task, source.identifier, "恢复候选脚本")


def _start(db, task, role, label, previous):
    # Human decisions have no active model context. Keep them in the source
    # run and create new nodes so replay preserves the original completion.
    node = dict(activity_id=new_id(), parent_activity_id=task["attempt"], role=role, label=label)
    node_store.append(db, task, **node, kind="activity.started", text=label)
    node_store.append(db, task, **node, kind="activity.dependencies", text="关联 1 项前置活动",
                      detail=node_output.safe_json({"requires": [previous]}))
    return node


def _edit(case, item):
    # A human edit can round-trip an unchanged field containing a provider key
    # previously masked by the worker. Do not unlock the key store on review.
    def fields(content):
        yield content["title"]
        yield content["precondition"]
        for step in content["steps"]:
            yield step["action"]
            yield step["expected"]

    previous = item["history"][-1]
    protected = {raw: visible for raw, visible in zip(fields(previous), fields(case))
                 if raw != visible}
    content = item["content"]
    case.update(title=protected.get(content["title"], content["title"]),
                precondition=protected.get(content["precondition"], content["precondition"]),
                steps=[{k: protected.get(v, v) for k, v in step.items()} for step in content["steps"]],
                version=case["version"] + 1)


def decided(db, tid, turn, identifier, item, action, description):
    """Append an immutable review/update, including when a newer turn is open."""
    source = db.execute("""SELECT run_id, activity_id, detail FROM agent_output
        WHERE task_id=? AND turn_id=? AND item_id=? AND kind='case.updated'
        ORDER BY seq DESC LIMIT 1""", (tid, turn, identifier)).fetchone()
    if not source:
        return  # Legacy draft with no node history.
    task = dict(id=tid, turn_id=turn, attempt=source["run_id"])
    review = _start(db, task, "reviewer", "人工复核", source["activity_id"])
    case = json.loads(source["detail"])
    case["state"] = item["status"]
    if action == "edit":
        before = _feature(case)
        _edit(case, item)
    elif action == "confirm" and not item.get("original"):
        case["number"] = "TC-" + item["case_id"][:12]
    node_store.append(db, task, **review, kind="case.updated", item_id=identifier,
                      text=description, detail=node_output.safe_json(case))
    node_store.append(db, task, **review, kind="activity.completed", text=description)
    if action == "edit":
        script = _start(db, task, "script", "更新候选脚本", review["activity_id"])
        _script(db, task, script, case, before)
        node_store.append(db, task, **script, kind="activity.completed", text="已更新候选脚本")
