"""A single task ledger, shared by the controller and every delegated model."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager

from .agent_signals import AgentPause
from .storage import encode, new_id, one
from .provider import ModelError


def check_current(db, task):
    current = one(db, "SELECT attempt,status FROM agent_tasks WHERE id=?", task["id"])
    if current["attempt"] != task["attempt"] or current["status"] != "running":
        raise AgentPause("stopped", "本次执行已停止。")
    revoked = db.execute("""SELECT 1 FROM agent_sources s JOIN code_roots r ON s.root_id=r.id
        WHERE s.task_id=? AND (r.active=0 OR r.project_id<>?)""", (task["id"], task["project_id"])).fetchone()
    if revoked:
        raise AgentPause("failed", "任务引用的代码目录已撤销，不能继续发送旧上下文。请新建任务。")


def _fingerprint(body):
    payload = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def reserve(db, task, role, body):
    check_current(db, task)
    tid, turn = task["id"], task["turn_id"]
    # Explicitly requesting a non-streamed reply must still match pre-upgrade receipts.
    if body.get("stream") is False:
        body = {k: v for k, v in body.items() if k != "stream"}
    digest = _fingerprint(body)
    # Only for lookup: interrupted tasks may have durable receipts hashed with
    # the former per-role output cap. Never add it to the outgoing request.
    legacy = digest
    if "max_tokens" not in body:
        legacy = _fingerprint({**body, "max_tokens": 5600 if role == "generator" else 4096})
    # A crash can occur after recording the provider response but before saving the graph.
    prior = db.execute("""SELECT response FROM agent_calls WHERE task_id=? AND turn_id=? AND role=?
                       AND model_id=? AND fingerprint IN (?,?) AND attempt<>? AND state='settled'
                       AND response IS NOT NULL ORDER BY rowid DESC LIMIT 1""",
                       (tid, turn, role, task[role], digest, legacy, task["attempt"])).fetchone()
    if prior:
        return None, json.loads(prior["response"])
    # Count the call immediately. Only add tokens reported by the provider.
    cid = new_id()
    db.execute("""INSERT INTO agent_calls(id,task_id,turn_id,attempt,role,model_id,state,tokens,fingerprint)
               VALUES(?,?,?,?,?,?,'reserved',0,?)""",
               (cid, tid, turn, task["attempt"], role, task[role], digest))
    return cid, None


@contextmanager
def charge(ws, task, role, body):
    with ws.transaction(write=True) as db:
        cid, replay = reserve(db, task, role, body)

    def settle(usage, served_model):
        # Store only the message fields needed to finish this turn after interruption.
        response = getattr(settle, "response", None)
        saved = None
        if response and isinstance(response.get("choices"), list) and response["choices"]:
            choice = response["choices"][0]
            if isinstance(choice, dict) and isinstance(choice.get("message"), dict):
                msg = {k: v for k, v in choice["message"].items() if k in ("role", "content", "tool_calls")}
                saved = encode({"choices": [{"message": msg, "finish_reason": choice.get("finish_reason")}]})
        total = usage.get("total_tokens")
        if not total and {"prompt_tokens", "completion_tokens"} <= usage.keys():
            total = usage["prompt_tokens"] + usage["completion_tokens"]
        with ws.transaction(write=True) as db:
            db.execute("""UPDATE agent_calls SET state='settled',tokens=COALESCE(?,tokens),
                          usage=?,served_model=?,response=? WHERE id=? AND state='reserved'""",
                       (total or None, encode(usage), served_model[:160], saved, cid))

    settle.replay = replay
    try:
        yield settle
    except Exception as exc:
        if cid:
            with ws.transaction(write=True) as db:
                if isinstance(exc, ModelError) and not exc.unknown:
                    db.execute("""UPDATE agent_calls SET state='settled',tokens=0
                                  WHERE id=? AND state='reserved'""", (cid,))
                else:
                    db.execute("UPDATE agent_calls SET state='unknown' WHERE id=? AND state='reserved'", (cid,))
        raise
