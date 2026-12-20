"""Task-owned output and explicit, revision-checked user decisions."""
from __future__ import annotations

import json
from typing import Literal

from pydantic import Field

from .design import Case, Contract, Requirement, Text
from .storage import Conflict, encode, insert_case, new_id, one, transition

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE agent_work (
    turn_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks,
    inputs TEXT NOT NULL, progress TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX agent_work_task ON agent_work(task_id);
CREATE TABLE agent_items (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks,
    turn_id TEXT NOT NULL REFERENCES agent_work, kind TEXT NOT NULL, body TEXT NOT NULL
);
CREATE INDEX agent_items_task ON agent_items(task_id, kind);
CREATE TABLE agent_decisions (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks,
    revision INTEGER NOT NULL, command TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(task_id,revision)
);
PRAGMA user_version=5;
COMMIT;
"""

LABELS = {"answer": "已补充业务规则", "scope": "已确认测试范围", "edit": "已保存草稿修改",
          "confirm": "已确认用例", "reject": "已拒绝草稿", "select": "已更新本任务的回归选择",
          "accept_change": "已确认重新分析变化的代码"}


class Comparison(Contract):
    root_id: str | None = None
    report_id: str | None = None
    kind: Literal["workspace", "branch", "commit", "snapshot"] = "workspace"
    base: str = Field(default="", max_length=512)
    target: str = Field(default="", max_length=512)
    direct: bool = False


class Point(Contract):
    title: Text
    source: Text
    included: bool


class Decision(Contract):
    revision: int = Field(ge=1)
    action: Literal["answer", "scope", "edit", "confirm", "reject", "select", "accept_change"]
    target: str
    answer: Requirement | None = None
    points: list[Point] | None = Field(default=None, max_length=48)
    content: Case | None = None
    selected: list[str] | None = Field(default=None, max_length=3000)


def record_input(db, tid, turn, command):
    pid = one(db, "SELECT project_id FROM agent_tasks WHERE id=?", tid)[0]
    inputs = command.model_dump(exclude_none=True, include={"intent", "source_id", "design_id", "comparison"})
    inputs["requirement"] = command.message
    if command.source_id and command.design_id:
        raise Conflict("请选择一份文档或已有需求。")
    if command.source_id:
        one(db, "SELECT id FROM sources WHERE id=? AND kind='document'", command.source_id)
    if command.design_id:
        record = one(db, "SELECT * FROM designs WHERE id=? AND project_id=? AND mode!='imported'",
                     command.design_id, pid)
        inputs.update(requirement=record["requirement"], design_revision=record["revision"],
                      source_id=record["source_id"], clarifications=json.loads(record["dialogue"]))
    options = inputs.get("comparison", {})
    if options.get("report_id"):
        root = one(db, """SELECT r.root_id FROM code_reports r JOIN code_roots b ON b.id=r.root_id
                         WHERE r.id=? AND r.state='done' AND b.active=1 AND b.project_id=?""",
                   options["report_id"], pid)[0]
        if options.get("root_id") and options["root_id"] != root:
            raise Conflict("报告与代码目录不匹配。")
        options["root_id"] = root
    if options.get("root_id"):
        one(db, "SELECT id FROM code_roots WHERE id=? AND project_id=? AND active=1", options["root_id"], pid)
    start_work(db, tid, turn, inputs)


def start_work(db, tid, turn, inputs):
    db.execute("INSERT INTO agent_work(turn_id,task_id,inputs) VALUES(?,?,?)", (turn, tid, encode(inputs)))


def work(db, tid, turn):
    row = one(db, "SELECT inputs,progress FROM agent_work WHERE task_id=? AND turn_id=?", tid, turn)
    return json.loads(row["inputs"]), json.loads(row["progress"])


def put(db, task, kind, **body):
    identifier = new_id()
    db.execute("INSERT INTO agent_items VALUES(?,?,?,?,?)",
               (identifier, task["id"], task["turn_id"], kind, encode(body)))
    return identifier


def get(db, tid, kind, identifier):
    row = one(db, "SELECT body,turn_id FROM agent_items WHERE task_id=? AND kind=? AND id=?", tid, kind, identifier)
    return json.loads(row["body"]), row["turn_id"]


def update(db, tid, identifier, body):
    db.execute("UPDATE agent_items SET body=? WHERE task_id=? AND id=?", (encode(body), tid, identifier))


def delivery(db, tid):
    data = {"questions": [], "scopes": [], "drafts": [], "reuse": [], "reports": [], "change_warning": ""}
    for row in db.execute("SELECT * FROM agent_items WHERE task_id=? ORDER BY rowid", (tid,)):
        body = json.loads(row["body"])
        if row["kind"] == "warning":
            data["change_warning"] = body["text"]
            continue
        if row["kind"] == "reports":
            if not db.execute("SELECT 1 FROM code_roots WHERE id=? AND active=1", (body["root_id"],)).fetchone():
                continue
            body = {k: body[k] for k in ("report_id", "root_id", "summary", "recommendations", "gaps",
                                         "selected", "delta") if k in body}
        if row["kind"] == "drafts" and body.get("original") and body["status"] == "draft":
            latest = one(db, "SELECT revision,content FROM revisions WHERE case_id=? ORDER BY revision DESC LIMIT 1",
                         body["case_id"])
            if latest["revision"] != body["revision"]:
                body["conflict"] = json.loads(latest["content"])
        data[row["kind"]].append(dict(body, id=row["id"]))
    return data


def publish(db, task, draft, origin):
    from . import agent_cases
    content = Case.model_validate(draft["content"])
    inputs, _ = work(db, task["id"], origin)
    if inputs.get("design_id"):
        one(db, "SELECT id FROM designs WHERE id=? AND revision=? AND project_id=?",
            inputs["design_id"], inputs["design_revision"], task["project_id"])
    if draft.get("original"):
        draft["revision"] = agent_cases.adopt(db, task["project_id"], draft["case_id"],
                                              draft["revision"], content.model_dump())
        draft["design_id"] = one(db, "SELECT p.design_id FROM points p JOIN cases c ON c.point_id=p.id WHERE c.id=?",
                                 draft["case_id"])[0]
        return
    # Only confirmed output leaves task scope. Sibling drafts remain private.
    existing = db.execute("""SELECT json_extract(body,'$.design_id') FROM agent_items
                      WHERE task_id=? AND turn_id=? AND kind='drafts'
                        AND json_extract(body,'$.original') IS NULL
                        AND json_extract(body,'$.design_id') IS NOT NULL
                      LIMIT 1""", (task["id"], origin)).fetchone()
    design = existing[0] if existing else None
    if not design:
        design = new_id()
        dialogue = inputs.get("clarifications", [])
        if inputs.get("answer"):
            dialogue.append({"questions": [inputs["question"]], "answer": inputs["answer"]})
        db.execute("""INSERT INTO designs(id,project_id,requirement,dialogue,status,source_id)
                      VALUES(?,?,?,?,'confirmed',?)""",
                   (design, task["project_id"], inputs["requirement"], encode(dialogue), inputs.get("source_id")))
    criteria = json.loads(one(db, "SELECT criteria FROM designs WHERE id=? AND project_id=?",
                              design, task["project_id"])[0])
    if draft["source"] not in criteria:
        criteria.append(draft["source"])
        db.execute("UPDATE designs SET criteria=? WHERE id=?", (encode(criteria), design))
    refs = encode([criteria.index(draft["source"]) + 1])
    point = db.execute("SELECT id FROM points WHERE design_id=? AND title=? AND criteria=?",
                       (design, draft["point"], refs)).fetchone()
    pid = point[0] if point else new_id()
    if not point:
        db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,?,?)",
                   (pid, design, draft["point"], refs))
    cid = insert_case(db, pid, content)
    db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=? AND revision=1", (cid,))
    pending = db.execute("""SELECT 1 FROM cases c JOIN points p ON p.id=c.point_id WHERE p.design_id=? AND
        (SELECT confirmed FROM revisions WHERE case_id=c.id ORDER BY revision DESC LIMIT 1)=0 LIMIT 1""",
                         (design,)).fetchone()
    transition(db, design, "ready" if pending else "confirmed")
    draft.update(case_id=cid, revision=1, design_id=design)


def decide(db, task, cmd, turn):
    tid, action = task["id"], cmd.action
    if task["status"] in ("queued", "running"):
        raise Conflict("请等待本轮结束或先停止。")
    db.execute("INSERT INTO agent_decisions(id,task_id,revision,command) VALUES(?,?,?,?)",
               (new_id(), tid, task["revision"], cmd.model_dump_json()))
    if action == "select":
        report = one(db, """SELECT i.id,i.body FROM agent_items i JOIN code_roots r
            ON r.id=json_extract(i.body,'$.root_id') WHERE i.task_id=? AND i.kind='reports'
            AND json_extract(i.body,'$.report_id')=? AND r.active=1 AND r.project_id=? ORDER BY i.rowid DESC LIMIT 1""",
                     tid, cmd.target, task["project_id"])
        data = json.loads(report["body"])
        if cmd.selected is None or set(cmd.selected) - {c["case_id"] for c in data["recommendations"]}:
            raise Conflict("请选择本报告中的用例。")
        from .agent_cases import lookup
        chosen = set(cmd.selected)
        for row in data["recommendations"]:
            if (row["case_id"] in chosen and
                    lookup(db, task["project_id"], row["case_id"])["revision"] != row["revision"]):
                raise Conflict("回归用例已有新版本，请重新分析后选择。")
        data["selected"] = list(dict.fromkeys(cmd.selected))
        update(db, tid, report["id"], data)
        return
    if action in ("confirm", "edit", "reject"):
        item, origin = get(db, tid, "drafts", cmd.target)
        if item["status"] != "draft":
            raise Conflict("这条草稿已处理。")
        if action == "edit":
            if not cmd.content:
                raise Conflict("请提供用例内容。")
            item.setdefault("history", []).append(item["content"])
            item["content"] = cmd.content.model_dump()
        elif action == "confirm":
            publish(db, task, item, origin)
            item["status"] = "confirmed"
        else:
            item["status"] = "rejected"
        update(db, tid, cmd.target, item)
        return
    if task["status"] not in ("ready", "stopped", "failed"):
        raise Conflict("请先处理上轮暂停原因。")
    if action == "accept_change":
        if cmd.target != "change":
            raise Conflict("请核对本次代码变化。")
        warning = one(db, """SELECT * FROM agent_items WHERE task_id=? AND kind='warning'
                          ORDER BY rowid DESC LIMIT 1""", tid)
        inputs, _ = work(db, tid, warning["turn_id"])
        inputs.update(acknowledged=True, intent=json.loads(warning["body"])["intent"])
        db.execute("DELETE FROM agent_items WHERE task_id=? AND kind='warning'", (tid,))
        prompt = "已核对变更，请重新分析。"
    else:
        kind = "questions" if action == "answer" else "scopes"
        item, origin = get(db, tid, kind, cmd.target)
        inputs, _ = work(db, tid, origin)
        inputs.pop("scope_id", None)
        inputs.pop("acknowledged", None)
        inputs["intent"] = "design"
        if action == "answer":
            if not cmd.answer or item["answer"]:
                raise Conflict("请回答尚未解决的问题。")
            item["answer"] = cmd.answer
            inputs.update(answer=cmd.answer, question=item["text"])
            prompt = item["text"] + "\n我的补充：" + cmd.answer
        else:
            points = cmd.points or []
            if (item["confirmed"] or not any(p.included for p in points)
                    or [p.source for p in points] != [p["source"] for p in item["points"]]):
                raise Conflict("范围已变更，请至少保留一个测试点且不能更改需求依据。")
            item.update(confirmed=True, points=[p.model_dump() for p in points])
            inputs.update(scope_id=cmd.target)
            prompt = "已确认范围，请只为勾选项生成用例。"
        update(db, tid, cmd.target, item)
    start_work(db, tid, turn, inputs)
    return prompt
