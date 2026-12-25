"""Persisted single-user workflow. Model calls run outside SQLite transactions."""
from __future__ import annotations

import hashlib
import json
import logging
from contextlib import suppress
from threading import Event, Thread
from typing import Literal

from pydantic import Field

from . import model_logs, provider
from .case_quality import check_batch, group_readback
from .design import Contract, Design, PROMPT_VERSION, Requirement, Review
from .planning import (BATCH_SIZE, PROMPTS, Outline, receive_batch, receive_outline,
                       schedule_batch, set_outline)
from .storage import (Conflict, Workspace, encode, enqueue, input_digest, insert_case,
                      new_id, one, project_id, transition)

# On normal shutdown finish persisting the current provider response, but do
# not dispatch the next batch. A forced interruption still requires review.
SHUTDOWN_GRACE = 45


class Start(Contract):
    project: str = Field(min_length=1, max_length=80)
    requirement: Requirement
    model_id: str | None = None
    mode: Literal["auto", "staged"] = "auto"
    source_id: str | None = None


class DocumentDraft(Contract):
    source_id: str = Field(min_length=1, max_length=100)
    requirement: Requirement


class ImportDocuments(Contract):
    project: str = Field(min_length=1, max_length=80)
    documents: list[DocumentDraft] = Field(min_length=2, max_length=20)


class Action(Contract):
    action: Literal["answer", "start", "retry", "cancel", "save_scope", "confirm_scope", "revise_scope"]
    revision: int
    answer: Requirement | None = None
    model_id: str | None = None
    scope: Outline | None = None


def is_generator(db, model_id):
    return one(db, """SELECT COALESCE(generator,(SELECT id FROM models WHERE active=1))
                      FROM agent_settings""")[0] == model_id


def require_generator(db, model_id):
    if not model_id or not is_generator(db, model_id):
        raise Conflict("用例生成模型已变化，请刷新后重试。")


def submit(db, identifier, command):
    if isinstance(command, ImportDocuments):
        if len({doc.source_id for doc in command.documents}) != len(command.documents):
            raise Conflict("请勿重复选择同一份需求文档。")
        pins = []
        for document in command.documents:
            draft = Start(project=command.project, **document.model_dump())
            saved = submit(db, None, draft)
            pins.append({"design_id": saved["id"], "design_revision": 1})
        return {"requirements": pins}
    if isinstance(command, Start):
        project = project_id(db, command.project)
        if command.source_id:
            one(db, "SELECT id FROM sources WHERE id=? AND kind='document'", command.source_id)
        identifier = new_id()
        db.execute("""INSERT INTO designs(id,project_id,requirement,status,mode,source_id)
                      VALUES(?,?,?,'draft',?,?)""",
                   (identifier, project, command.requirement, command.mode, command.source_id))
        if command.model_id is None:
            return {"id": identifier}
    item = one(db, "SELECT * FROM designs WHERE id=?", identifier)
    status = item["status"]
    history = json.loads(item["dialogue"])
    if isinstance(command, Action):
        if command.revision != item["revision"]:
            raise Conflict("需求状态已更新，请刷新后再操作。")
        if command.action == "cancel" and status in ("queued", "unlocking", "sending"):
            db.execute("""UPDATE jobs SET state='cancelled'
                          WHERE design_id=? AND state IN ('queued','sending','received')""", (identifier,))
            transition(db, identifier, "cancelled")
            return {"id": identifier}
        if command.action == "revise_scope":
            if (status not in ("failed", "cancelled", "paused") or not item["scope_confirmed"]
                    or db.execute("SELECT 1 FROM points WHERE design_id=?", (identifier,)).fetchone()):
                raise Conflict("当前任务已有结果或正在生成，无法修改范围。")
            db.execute("UPDATE designs SET scope_confirmed=0, mode='staged' WHERE id=?", (identifier,))
            transition(db, identifier, "scope")
            return {"id": identifier}
        if command.action in ("save_scope", "confirm_scope") and status == "scope" and command.scope:
            confirm = command.action == "confirm_scope"
            set_outline(db, identifier, command.scope, confirm)
            if not confirm:
                return {"id": identifier}
            require_generator(db, command.model_id)
            return {"id": identifier, "job_id": schedule_batch(db, identifier, command.model_id)}
        if command.action == "answer" and status == "waiting" and command.answer:
            history[-1]["answer"] = command.answer
            db.execute("UPDATE designs SET dialogue=? WHERE id=?", (encode(history), identifier))
        elif not (command.action == "retry" and status in ("failed", "unknown", "cancelled", "paused")
                  or command.action == "start" and status == "draft"):
            raise Conflict("此操作不适用于当前需求。")
    model_id = command.model_id
    if not model_id:
        raise Conflict("请先选择测试通过的模型。")
    if status == "waiting":
        previous = one(db, "SELECT model_id FROM jobs WHERE design_id=? ORDER BY rowid DESC", identifier)
        if previous["model_id"] != model_id:
            raise Conflict("请按原模型继续澄清。")
    else:
        require_generator(db, model_id)
    inputs = {"requirement": item["requirement"], "clarifications": history}
    phase = "review"
    if status in ("failed", "unknown", "cancelled", "paused"):
        last = one(db, "SELECT * FROM jobs WHERE design_id=? ORDER BY rowid DESC", identifier)
        if last["input_digest"] and last["input_digest"] != input_digest(
                db, identifier, last["model_id"], last["phase"], last["input"]):
            raise Conflict("原输入或范围已失效，请按新需求重新生成。")
        phase, inputs = last["phase"], json.loads(last["input"])
    return {"id": identifier, "job_id": enqueue(db, identifier, phase, model_id, inputs)}


def apply_reply(db, job):
    identifier = job["design_id"]
    inputs = json.loads(job["input"])
    if job["phase"] == "review":
        review = Review.model_validate_json(job["reply"])
        review.verify_sources(inputs)
        history = inputs["clarifications"]
        if review.questions:
            history.append({"questions": review.questions})
        db.execute("UPDATE designs SET dialogue=?, criteria=? WHERE id=?",
                   (encode(history), encode(review.criteria), identifier))
        if review.questions:
            transition(db, identifier, "waiting")
        else:
            inputs["criteria"] = {str(i): c for i, c in enumerate(review.criteria, 1)}
            mode = one(db, "SELECT mode FROM designs WHERE id=?", identifier)["mode"]
            phase = "outline" if mode == "staged" or len(review.criteria) > BATCH_SIZE else "generate"
            enqueue(db, identifier, phase, job["model_id"], inputs)
    elif job["phase"] == "outline":
        receive_outline(db, job)
    elif job["phase"] == "batch":
        receive_batch(db, job)
    else:
        design = Design.model_validate_json(job["reply"])
        design.validate_coverage(len(inputs["criteria"]))
        for point in design.points:
            point.cases = [group_readback(c) for c in point.cases]
        check_batch(c for p in design.points for c in p.cases)
        for point in design.points:
            pid = new_id()
            db.execute("INSERT INTO points VALUES(?,?,?,?,?)",
                       (pid, identifier, job["id"], point.title, encode(point.criteria)))
            for case in point.cases:
                insert_case(db, pid, case)
        transition(db, identifier, "ready")


class Workflow:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.wake = Event()
        self.stop = Event()
        self.worker = Thread(target=self._run, name="personal-design", daemon=True)

    def start(self):
        with self.workspace.transaction(write=True) as db:
            for row in db.execute("SELECT id,design_id FROM jobs WHERE state='sending'").fetchall():
                db.execute("""UPDATE jobs SET state='unknown', error='上次调用结果未知，可能已计费。未自动重发。'
                              WHERE id=?""", (row["id"],))
                transition(db, row["design_id"], "unknown")
        self.worker.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.worker.join(timeout=SHUTDOWN_GRACE)

    def dispatch(self, key: str, command: Start | ImportDocuments | Action, identifier=None):
        data = command.model_dump(exclude={"mode", "source_id", "scope"})
        if isinstance(command, Start):
            if command.mode != "auto":
                data["mode"] = command.mode
            if command.source_id:
                data["source_id"] = command.source_id
        elif isinstance(command, Action) and command.scope:
            data["scope"] = command.scope.model_dump()
        digest = hashlib.sha256(encode([identifier, data]).encode()).hexdigest()
        with self.workspace.transaction(write=True) as db:
            previous = db.execute("SELECT * FROM commands WHERE id=?", (key,)).fetchone()
            if previous:
                if previous["fingerprint"] != digest:
                    raise Conflict("本次操作编号已被其他请求使用。")
                return json.loads(previous["result"])
            result = submit(db, identifier, command)
            db.execute("INSERT INTO commands VALUES(?,?,?)", (key, digest, encode(result)))
        self.wake.set()
        return result

    def _run(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                while not self.stop.is_set() and self.process_next():
                    pass
            except Exception:
                # Never retry a possibly sent request, or log the provider payload.
                logging.error("本地任务处理异常，请检查磁盘空间并重新启动应用。")
            self.wake.wait()

    def process_next(self):
        problem = None
        with self.workspace.transaction(write=True) as db:
            job = db.execute("""SELECT j.*, d.project_id FROM jobs j JOIN designs d ON d.id=j.design_id
                                WHERE j.state IN ('queued','received') ORDER BY j.rowid LIMIT 1""").fetchone()
            if not job:
                return False
            model = one(db, "SELECT name,url,model FROM models WHERE id=?", job["model_id"])
            if not self._valid(db, job):
                return True
            if job["state"] == "received":
                # The reply is durable. Save the entire design or none of it.
                db.execute("UPDATE jobs SET state='done' WHERE id=?", (job["id"],))
                db.execute("SAVEPOINT reply")
                try:
                    apply_reply(db, job)
                except (ValueError, Conflict):
                    db.execute("ROLLBACK TO reply")
                    problem = "模型回复结构或条件覆盖不完整，已保留原回复。请检查需求后再试。"
                    self._fail(db, job, problem)
                db.execute("RELEASE reply")
            else:
                transition(db, job["design_id"], "unlocking")

        if job["state"] == "received":
            # A queued reply may be validated after a restart. Address the
            # original job only, after releasing the workspace transaction.
            if problem:
                with suppress(Exception):
                    logs = self.workspace.model_logs
                    rows = logs.list(source="design", task_id=job["design_id"], activity_id=job["id"], limit=1)["items"]
                    if rows and rows[0]["status"] == "success":
                        logs.annotate(rows[0]["id"], dict(status="error", error_code="validation", error=problem))
            return True

        try:
            config = provider.ModelConfig(**dict(model))
            key = self.workspace.model_keys.get(job["model_id"])
            with self.workspace.transaction(write=True) as db:
                current = one(db, "SELECT state FROM jobs WHERE id=?", job["id"])
                if current["state"] != "queued" or self.stop.is_set() or not self._valid(db, job):
                    return True
                db.execute("UPDATE jobs SET state='sending' WHERE id=?", (job["id"],))
                transition(db, job["design_id"], "sending")
            prompt, limit = PROMPTS[job["phase"]]
            labels = {"review": "需求评审", "outline": "规划测试点", "generate": "生成用例", "batch": "分批生成用例"}
            with model_logs.bind(self.workspace, source="design", model_id=job["model_id"],
                                 project_id=job["project_id"], task_id=job["design_id"], activity_id=job["id"],
                                 role="analyst" if job["phase"] == "review" else "generator", label=labels[job["phase"]]):
                reply = provider.request(config, key, prompt, json.loads(job["input"]), limit)
        except Exception as exc:
            error = exc if isinstance(exc, provider.ModelError) else provider.ModelError(
                "请求结果未知，未自动重发。", unknown=True)
            with self.workspace.transaction(write=True) as db:
                if one(db, "SELECT state FROM jobs WHERE id=?", job["id"])["state"] in ("queued", "sending"):
                    self._fail(db, job, str(error), error.unknown)
            return True
        with self.workspace.transaction(write=True) as db:
            # A late response may report usage, but must not undo cancellation.
            db.execute("""UPDATE jobs SET reply=?, usage=?, served_model=?,
                          state=CASE WHEN state='sending' THEN 'received' ELSE state END WHERE id=?""",
                       (reply.content, encode(reply.usage), reply.model, job["id"]))
        return True

    @staticmethod
    def _valid(db, job):
        reason = None
        if job["input_digest"] and job["input_digest"] != input_digest(
                db, job["design_id"], job["model_id"], job["phase"], job["input"]):
            reason = "任务输入或范围已变化，旧任务不能继续。"
        elif job["state"] == "queued":
            if job["version"] != PROMPT_VERSION or not job["input_digest"] or not is_generator(db, job["model_id"]):
                reason = "模型、模板或任务版本发生变化。已暂停，请核对当前模型后继续。"
        if not reason:
            return True
        db.execute("UPDATE jobs SET state='paused',error=? WHERE id=?", (reason, job["id"]))
        transition(db, job["design_id"], "paused")
        return False

    @staticmethod
    def _fail(db, job, message, unknown=False):
        status = "unknown" if unknown else "failed"
        db.execute("UPDATE jobs SET state=?, error=? WHERE id=?", (status, message, job["id"]))
        transition(db, job["design_id"], status)
