"""Persistent personal tasks. LangGraph checkpoints never authorize business writes."""
from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import Field, field_validator

from .design import Contract, Requirement
from . import agent_artifacts as artifacts
from . import chat_cycle, node_store, project_context
from .storage import Conflict, encode, new_id, one, project_id

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE agent_settings (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    controller TEXT REFERENCES models, analyst TEXT REFERENCES models, generator TEXT REFERENCES models,
    max_calls INTEGER NOT NULL, max_tokens INTEGER NOT NULL
);
INSERT INTO agent_settings VALUES(1,NULL,NULL,NULL,0,0);
CREATE TABLE agent_capabilities (
    model_id TEXT PRIMARY KEY REFERENCES models, tools INTEGER NOT NULL, message TEXT NOT NULL,
    checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE agent_tasks (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects, title TEXT NOT NULL,
    mode TEXT NOT NULL, status TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
    controller TEXT NOT NULL REFERENCES models, analyst TEXT NOT NULL REFERENCES models,
    generator TEXT NOT NULL REFERENCES models, max_calls INTEGER NOT NULL, max_tokens INTEGER NOT NULL,
    turn_id TEXT NOT NULL, attempt TEXT NOT NULL, error TEXT, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX agent_project ON agent_tasks(project_id,updated_at);
CREATE INDEX agent_queued ON agent_tasks(status,updated_at);
CREATE TABLE agent_messages (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks, turn_id TEXT NOT NULL,
    role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(task_id,turn_id,role)
);
CREATE TABLE agent_events (
    seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks,
    turn_id TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX agent_event_log ON agent_events(task_id,seq);
CREATE TABLE agent_calls (
    id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks, turn_id TEXT NOT NULL, attempt TEXT NOT NULL,
    role TEXT NOT NULL, model_id TEXT NOT NULL REFERENCES models, state TEXT NOT NULL,
    tokens INTEGER NOT NULL, usage TEXT, served_model TEXT, fingerprint TEXT NOT NULL, response TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX agent_task_usage ON agent_calls(task_id,state);
CREATE TABLE agent_sources (
    task_id TEXT NOT NULL REFERENCES agent_tasks, root_id TEXT NOT NULL REFERENCES code_roots,
    PRIMARY KEY(task_id,root_id)
);
PRAGMA user_version=4;
COMMIT;
"""

ROLES = ("controller", "analyst", "generator")
SUMMARY = "id,project_id,title,mode,status,revision,updated_at"


class Settings(Contract):
    controller: str | None
    analyst: str | None
    generator: str | None
    # Accepted from older clients, but no longer used as task policy.
    max_calls: int | None = None
    max_tokens: int | None = None


class Inputs(Contract):
    message: Requirement
    # Keep default command payloads compatible with pre-upgrade receipts.
    parallel_review: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    intent: Literal["auto", "design", "analyze", "supplement", "delegate"] = "auto"
    comparison: artifacts.Comparison | None = None
    design_id: str | None = None
    source_id: str | None = None
    document_text: Requirement | None = None
    resources: list[project_context.ResourceRef] = Field(default_factory=list, max_length=20)

    @field_validator("resources")
    @classmethod
    def limit_references(cls, refs):
        if len(refs) > 8 and any(ref.kind != "requirement" for ref in refs):
            raise ValueError("混合引用每次最多 8 份。")
        return refs


class Start(Inputs):
    project: str = Field(min_length=1, max_length=80)
    mode: Literal["auto", "staged"] = "auto"
    max_calls: int | None = None
    max_tokens: int | None = None


class Message(Inputs):
    revision: int = Field(ge=1)


class Action(Contract):
    revision: int = Field(ge=1)
    action: Literal["stop", "resume", "retry", "extend"]
    add_calls: int = Field(default=0, ge=0, le=200)
    add_tokens: int = Field(default=0, ge=0, le=2_000_000)


def settings(db):
    row = one(db, "SELECT * FROM agent_settings")
    info = {role: row[role] for role in ROLES}
    info["capabilities"] = {
        r["model_id"]: {"tools": bool(r["tools"]), "message": r["message"], "checked_at": r["checked_at"]}
        for r in db.execute("SELECT * FROM agent_capabilities")
    }
    return info


def save_settings(db, config: Settings):
    for role in ROLES:
        identifier = getattr(config, role)
        if identifier is not None:
            one(db, "SELECT id FROM models WHERE id=?", identifier)
    db.execute("""UPDATE agent_settings SET controller=:controller,analyst=:analyst,generator=:generator,
                  max_calls=0,max_tokens=0""", config.model_dump())
    return settings(db)


def model_map(db, cfg, *, require_tools=True):
    default = db.execute("SELECT id FROM models WHERE active=1").fetchone()
    choices = {role: cfg[role] or (default[0] if default else None) for role in ROLES}
    if not require_tools and not choices["controller"]:
        choices["controller"] = choices["analyst"]
    if not all(choices.values()):
        raise Conflict("请先在模型设置中添加模型。")
    if require_tools:
        _check_tools(choices, cfg)
    return choices


def _check_tools(choices, cfg):
    for role, label in (("controller", "主控"), ("analyst", "分析")):
        cap = cfg["capabilities"].get(choices[role])
        if not cap or not cap["tools"]:
            raise Conflict(f"请在模型设置中完成{label}模型的工具调用测试，或选择已通过测试的模型。")


def summaries(db, project=None):
    where, args = (" WHERE project_id=?", (project,)) if project else ("", ())
    counts = """(SELECT count(*) FROM agent_items i WHERE i.task_id=agent_tasks.id AND (
        i.kind='warning' OR (i.kind='questions' AND json_extract(body,'$.answer')='')
        OR (i.kind='scopes' AND NOT json_extract(body,'$.confirmed')))) AS pending_input,
        (SELECT count(*) FROM agent_items i WHERE i.task_id=agent_tasks.id AND i.kind='drafts'
          AND json_extract(body,'$.status')='draft') AS pending_review,
        (SELECT json_extract(w.progress,'$.test_proposal.status','$.test_proposal.batch_id')
          FROM agent_work w WHERE w.task_id=agent_tasks.id
          AND (json_type(w.progress,'$.test_proposal.cycle_id')='text'
               OR json_type(w.progress,'$.test_proposal.batch_id')='text')
          ORDER BY w.rowid DESC LIMIT 1) AS latest_test"""
    tasks = []
    for row in db.execute(f"""SELECT {SUMMARY},{counts} FROM agent_tasks{where}
                              ORDER BY updated_at DESC,rowid DESC""", args):
        item = dict(row)
        latest = item.pop("latest_test")
        status, batch = json.loads(latest) if latest else (None, None)
        if batch:
            status = chat_cycle.refresh(db, item["project_id"], dict(status=status, batch_id=batch))["status"]
        item["test_status"] = status
        tasks.append(item)
    return tasks


def event(db, task_id, kind, text):
    db.execute("""INSERT INTO agent_events(task_id,turn_id,kind,text)
                  SELECT id,turn_id,?,? FROM agent_tasks WHERE id=?""", (kind, text[:500], task_id))


def state(db, task_id, status, error=None):
    db.execute("""UPDATE agent_tasks SET status=?,error=?,revision=revision+1,
                  updated_at=CURRENT_TIMESTAMP WHERE id=?""", (status, error, task_id))


def budget(db, task_id):
    result = {}
    for prefix in ("used", "reserved"):
        result[prefix + "_calls"] = result[prefix + "_tokens"] = 0
    for r in db.execute("""SELECT state,count(*) AS calls,sum(tokens) AS tokens FROM agent_calls
                            WHERE task_id=? GROUP BY state""", (task_id,)):
        prefix = "used" if r["state"] == "settled" else "reserved"
        result[prefix + "_calls"] += r["calls"]
        result[prefix + "_tokens"] += r["tokens"]
    return result


def events(db, task_id, after=0):
    return [dict(r) for r in db.execute("""SELECT seq,turn_id,kind,text,created_at FROM agent_events
               WHERE task_id=? AND seq>? ORDER BY seq""", (task_id, after))]


def detail(db, task_id):
    result = dict(one(db, f"SELECT {SUMMARY},turn_id,error,controller,analyst,generator FROM agent_tasks WHERE id=?", task_id))
    result["models"] = {role: result.pop(role) for role in ROLES}
    result["budget"] = budget(db, task_id)
    result["usage"] = [dict(r) for r in db.execute("""SELECT turn_id,role,state,tokens,served_model,created_at
                                                 FROM agent_calls WHERE task_id=? ORDER BY rowid""", (task_id,))]
    result["messages"] = []
    for row in db.execute("""SELECT m.id,m.turn_id,m.role,m.content,m.created_at,
            CASE WHEN m.role='user' THEN json_extract(w.inputs,'$.resources') END AS refs,
            CASE WHEN m.role='assistant' THEN json_extract(w.progress,'$.requirement_id') END AS artifact,
            CASE WHEN m.role='assistant' THEN json_extract(w.progress,'$.test_proposal') END AS proposal
            FROM agent_messages m LEFT JOIN agent_work w
            ON w.task_id=m.task_id AND w.turn_id=m.turn_id
            WHERE m.task_id=? ORDER BY m.rowid""", (task_id,)):
        message = dict(row)
        refs = message.pop("refs")
        if refs:
            message["resources"] = [project_context.label(ref) for ref in json.loads(refs)]
        if identifier := message.pop("artifact"):
            message["requirement_id"] = identifier
        if proposal := message.pop("proposal"):
            data = message["test_proposal"] = chat_cycle.refresh(db, result["project_id"], json.loads(proposal))
            if data.get("summary"):
                message["content"] = data["summary"]
        result["messages"].append(message)
    result["events"] = events(db, task_id)
    result["delivery"] = artifacts.delivery(db, task_id)
    return result


def dispatch(db, key, command: Start | Message | Action | artifacts.Decision, task_id=None, project=None):
    payload = command.model_dump()
    if isinstance(command, Inputs) and command.document_text is None:
        payload.pop("document_text")  # Preserve fingerprints issued before separate document attachments.
    if isinstance(command, Inputs) and not command.resources:
        payload.pop("resources")
    data = [project, task_id, type(command).__name__, payload]
    fingerprint = hashlib.sha256(encode(data).encode()).hexdigest()
    command_key = "agent:" + key
    receipt = db.execute("SELECT * FROM commands WHERE id=?", (command_key,)).fetchone()
    if receipt:
        if receipt["fingerprint"] != fingerprint:
            raise Conflict("命令标识已用于不同请求，请刷新。")
        return json.loads(receipt["result"])
    from . import agent_proposal
    turn = new_id()
    delegate = isinstance(command, Inputs) and agent_proposal.requested(command)
    answer = None
    if isinstance(command, Start):
        cfg = settings(db)
        models = model_map(db, cfg, require_tools=not delegate)
        pid = project_id(db, command.project) if project is None else project
        if one(db, "SELECT name FROM projects WHERE id=?", pid)["name"] != command.project.strip():
            raise Conflict("任务与项目不匹配。")
        task_id = new_id()
        db.execute("""INSERT INTO agent_tasks(id,project_id,title,mode,status,controller,analyst,generator,
                      max_calls,max_tokens,turn_id,attempt) VALUES(?,?,?,?,'queued',?,?,?,?,?,?,?)""",
                   (task_id, pid, command.message.splitlines()[0][:80], command.mode, *models.values(),
                    0, 0, turn, new_id()))
    else:
        task = one(db, "SELECT * FROM agent_tasks WHERE id=?", task_id)
        if task["revision"] != command.revision:
            raise Conflict("任务已更新，请刷新后再操作。")
        if isinstance(command, artifacts.Decision):
            message = artifacts.decide(db, task, command, turn)
            if message:
                db.execute("UPDATE agent_tasks SET turn_id=? WHERE id=?", (turn, task_id))
                state(db, task_id, "queued")
                db.execute("INSERT INTO agent_messages(id,task_id,turn_id,role,content) VALUES(?,?,?,'user',?)",
                           (turn, task_id, turn, message))
            else:
                db.execute("UPDATE agent_tasks SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                           (task_id,))
            event(db, task_id, "decision", artifacts.LABELS[command.action])
        elif isinstance(command, Message):
            if task["status"] in ("queued", "running"):
                raise Conflict("请等本轮结束或先停止。")
            delegate = delegate or agent_proposal.continuation(db, task, command)
            if not delegate:
                answer = chat_cycle.query(db, task, command)
                if not answer:
                    _check_tools(task, settings(db))
        else:
            apply_action(db, task, command)
    if isinstance(command, Inputs):
        # A draft in this conversation still has the revision the user selected.
        batch = delegate and len(command.resources) > 1 and all(r.kind == "requirement" for r in command.resources)
        if not batch and len(command.resources) > 8:
            raise Conflict("普通对话每次最多引用 8 份资料。批量测试请只选择需求并发起全程测试。")
        artifacts.record_input(db, task_id, turn, command, batch=batch)
        if isinstance(command, Message):
            db.execute("UPDATE agent_tasks SET turn_id=? WHERE id=?", (turn, task_id))
            state(db, task_id, "queued")
        db.execute("""INSERT INTO agent_messages(id,task_id,turn_id,role,content)
                      VALUES(?,?,?,'user',?)""", (turn, task_id, turn, command.message))
        if delegate:
            answer = agent_proposal.prepare(db, task_id, turn)
        if answer:
            db.execute("""INSERT INTO agent_messages(id,task_id,turn_id,role,content)
                          VALUES(?,?,?,'assistant',?)""", (new_id(), task_id, turn, answer))
            state(db, task_id, "ready")
            event(db, task_id, "ready", answer)
        else:
            event(db, task_id, "queued", "任务已提交")
    result = {"id": task_id, "turn_id": one(db, "SELECT turn_id FROM agent_tasks WHERE id=?", task_id)[0]}
    db.execute("INSERT INTO commands VALUES(?,?,?)", (command_key, fingerprint, encode(result)))
    return result


def apply_action(db, task, command):
    identifier = task["id"]
    action = command.action
    allowed = {"stop": ("queued", "running"), "retry": ("unknown", "failed"),
               "extend": ("budget",), "resume": ("stopped",)}
    if task["status"] not in allowed[action]:
        raise Conflict("当前状态不能执行该操作，请刷新。")
    if action == "stop":
        node_store.finish_open(db, identifier, task["attempt"], "activity.stopped", "任务已停止")
        state(db, identifier, "stopped")
        event(db, identifier, "stopped", "任务已停止，已发出的请求仍会计入用量。")
        return
    if action == "retry" and task["status"] == "failed":
        # A settled provider reply may itself be malformed. A deliberate retry must
        # be able to replace it; retain the charges and the graph's completed nodes.
        db.execute("UPDATE agent_calls SET response=NULL WHERE task_id=? AND turn_id=?",
                   (identifier, task["turn_id"]))
    if action in ("resume", "extend") and db.execute(
            "SELECT 1 FROM agent_calls WHERE task_id=? AND attempt=? AND state!='settled'",
            (identifier, task["attempt"])).fetchone():
        raise Conflict("仍有在途或结果未知的请求，请确认原请求结果后再试。")
    state(db, identifier, "queued")
    event(db, identifier, "queued", {"resume": "继续任务", "retry": "已确认重试", "extend": "继续任务"}[action])
