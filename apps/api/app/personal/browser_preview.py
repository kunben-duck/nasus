"""Local, opt-in browser evidence. The external sink is write-only and cannot control a browser."""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import hmac
from io import BytesIO
import json
import secrets
import sqlite3
from time import time
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from pydantic import Field, StringConstraints, ValidationError

from . import node_output, node_store
from .design import Contract
from .storage import Conflict, encode, new_id, one

TTL = 15 * 60
MAX_FRAMES = 900
MAX_IMAGE = 1024 * 1024
MAX_SESSION = 64 * MAX_IMAGE
MAX_TASK = 256 * MAX_IMAGE
MAX_WORKSPACE = 1024 * MAX_IMAGE

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS browser_sessions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL, run_id TEXT NOT NULL, source TEXT NOT NULL,
    command_key TEXT, expires INTEGER NOT NULL, closed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0, last_index INTEGER NOT NULL DEFAULT 0,
    size INTEGER NOT NULL DEFAULT 0, UNIQUE(task_id,command_key)
);
CREATE UNIQUE INDEX IF NOT EXISTS browser_active ON browser_sessions(task_id) WHERE closed=0;
CREATE TABLE IF NOT EXISTS browser_frames (
    session_id TEXT NOT NULL REFERENCES browser_sessions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL, digest TEXT NOT NULL, mime TEXT, image BLOB,
    PRIMARY KEY(session_id,position)
);
-- Turn changes, retries and stops revoke the writer in the very same transaction.
-- Existing graph cancellation may already have emitted a terminal record.
CREATE TRIGGER IF NOT EXISTS browser_revoke AFTER UPDATE OF status,turn_id,attempt ON agent_tasks
WHEN NEW.status NOT IN ('running','ready') OR NEW.turn_id!=OLD.turn_id OR NEW.attempt!=OLD.attempt
BEGIN
    INSERT INTO agent_output
        (task_id,turn_id,run_id,activity_id,parent_activity_id,role,label,kind,text,item_id,detail)
    SELECT task_id,turn_id,run_id,id,run_id,'browser','浏览器预览','activity.stopped',
           '任务已切换或停止，预览已断开','',json_object('id',id,'source',source)
    FROM browser_sessions AS s WHERE task_id=NEW.id AND closed=0 AND NOT EXISTS (
        SELECT 1 FROM agent_output AS e WHERE e.task_id=s.task_id AND e.run_id=s.run_id
        AND e.activity_id=s.id AND e.kind GLOB 'activity.*' AND e.kind!='activity.started'
    );
    UPDATE browser_sessions SET closed=1 WHERE task_id=NEW.id AND closed=0;
END;
PRAGMA user_version=8;
COMMIT;
"""


class Start(Contract):
    run_id: str = Field(min_length=1, max_length=100)
    source: Literal["tab", "playwright"]


class Frame(Contract):
    index: int = Field(ge=1, le=MAX_FRAMES + 1)
    action: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    assertion: str = Field(default="", max_length=500)
    result: Literal["info", "passed", "failed"] = "info"
    image: str | None = None
    end: bool = False


def _image(value):
    if value is None:
        return None, None
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > MAX_IMAGE:
            raise Conflict("单张截图最多 1 MiB，请缩小画面后再试。")
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG")) as picture:
            if max(picture.size) > 4096 or picture.width * picture.height > 12_000_000:
                raise Conflict("截图最长边不能超过 4096 像素，总像素不能超过 1200 万。")
            if getattr(picture, "n_frames", 1) != 1:
                raise Conflict("只支持单帧截图。")
            picture.load()
            return Image.MIME[picture.format], raw
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise Conflict("需要有效的 PNG 或 JPEG 截图。") from None


def _event(db, row, kind, text, **extra):
    task = dict(id=row["task_id"], turn_id=row["turn_id"], attempt=row["run_id"])
    payload = dict(id=row["id"], source=row["source"], **extra)
    detail = node_output.safe_json(payload)
    node_store.append(db, task, activity_id=row["id"], parent_activity_id=row["run_id"],
                      role="browser", label="浏览器预览", kind=kind,
                      text=json.loads(detail).get("action", text), detail=detail)


def _close(db, row, kind, text):
    db.execute("UPDATE browser_sessions SET closed=1 WHERE id=?", (row["id"],))
    _event(db, row, kind, text)


def _reap(db, *, restart=False):
    rows = db.execute("SELECT * FROM browser_sessions WHERE closed=0 AND (expires<=? OR ?)",
                      (int(time()), restart)).fetchall()
    for row in rows:
        _close(db, row, "activity.stopped", "应用已退出，预览已断开" if restart else "预览连接已到期")


@asynccontextmanager
async def lifecycle(ws):
    def sweep(restart=False):
        with ws.transaction() as db:
            if not db.execute("SELECT 1 FROM browser_sessions WHERE closed=0 AND (expires<=? OR ?) LIMIT 1",
                              (int(time()), restart)).fetchone():
                return
        with ws.transaction(write=True) as db:
            _reap(db, restart=restart)

    async def worker():
        while True:
            await asyncio.sleep(10)
            try:
                await run_in_threadpool(sweep)
            except sqlite3.OperationalError:
                # Writes also check the deadline. A busy cleanup can wait a tick.
                continue

    await run_in_threadpool(sweep, True)
    job = asyncio.create_task(worker())
    try:
        yield
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        await run_in_threadpool(sweep, True)


def _start(ws, task_id, command, key):
    with ws.transaction(write=True) as db:
        _reap(db)
        task = one(db, "SELECT * FROM agent_tasks WHERE id=?", task_id)
        if (task["status"] not in ("running", "ready") or task["attempt"] != command.run_id or
                not db.execute("""SELECT 1 FROM agent_output WHERE task_id=? AND turn_id=? AND run_id=?
                                AND activity_id=? AND kind='activity.started' AND role='controller'""",
                               (task_id, task["turn_id"], command.run_id, command.run_id)).fetchone()):
            raise Conflict("只能给当前已启动的运行连接浏览器。")
        if key:
            prior = db.execute("SELECT * FROM browser_sessions WHERE task_id=? AND command_key=?",
                               (task_id, key)).fetchone()
            if prior:
                if prior["closed"] or prior["run_id"] != command.run_id or prior["source"] != command.source:
                    raise Conflict("请刷新当前运行后重新连接。")
                return prior["id"]
        if db.execute("SELECT 1 FROM browser_sessions WHERE task_id=? AND closed=0", (task_id,)).fetchone():
            raise Conflict("此任务已有浏览器正在连接，请先断开。")
        sid = new_id()
        db.execute("""INSERT INTO browser_sessions(id,task_id,turn_id,run_id,source,command_key,expires)
                      VALUES(?,?,?,?,?,?,?)""",
                   (sid, task_id, task["turn_id"], command.run_id, command.source, key, int(time()) + TTL))
        row = one(db, "SELECT * FROM browser_sessions WHERE id=?", sid)
        _event(db, row, "activity.started", "已开启标签页预览" if command.source == "tab" else "等待 Playwright 发送步骤")
        return sid


def _append(ws, task_id, sid, data, external, credential):
    try:
        frame = Frame.model_validate_json(data)
    except ValidationError:
        raise Conflict("请检查帧序号、操作（1 至 240 字）、断言（最多 500 字）和结果。") from None
    mime, raw = _image(frame.image)
    size = len(raw) if raw else 0
    digest = hashlib.sha256(encode(frame.model_dump()).encode()).hexdigest()
    with ws.transaction(write=True) as db:
        row = one(db, "SELECT * FROM browser_sessions WHERE task_id=? AND id=?", task_id, sid)
        if external and row["source"] != "playwright":
            raise HTTPException(403, "此预览未授权外部写入")
        if row["expires"] <= int(time()):
            raise Conflict("预览已到期，请重新连接。")
        if row["closed"] and not (frame.end and frame.index == row["last_index"]):
            raise Conflict("预览已结束或任务已切换，请重新连接。")
        if frame.index <= row["last_index"]:
            saved = one(db, "SELECT digest FROM browser_frames WHERE session_id=? AND position=?", sid, frame.index)
            if saved["digest"] == digest:
                return {"ok": True}
            raise Conflict("该帧已有不同内容，无法覆盖。")
        if frame.index != row["last_index"] + 1:
            raise Conflict("请按顺序发送浏览器步骤。")
        if frame.index > MAX_FRAMES and not (frame.end and raw is None):
            raise Conflict("本次预览已达 900 帧，请结束后重新连接。")
        if size:
            if row["size"] + size > MAX_SESSION:
                raise Conflict("本次截图已达 64 MiB，请结束后重新连接。")
            used = one(db, """SELECT sum(size) AS total, sum(size) FILTER (WHERE task_id=?) AS task
                              FROM browser_sessions""", task_id)
            if used["task"] + size > MAX_TASK or used["total"] + size > MAX_WORKSPACE:
                raise Conflict("截图容量不足，每任务最多 256 MiB，工作区最多 1 GiB。")
        db.execute("INSERT INTO browser_frames VALUES(?,?,?,?,?)", (sid, frame.index, digest, mime, raw))
        failed = row["failed"] or frame.result == "failed"
        db.execute("UPDATE browser_sessions SET last_index=?,size=size+?,failed=? WHERE id=?",
                   (frame.index, size, failed, sid))
        _event(db, row, "browser.frame", "", index=frame.index,
               action=frame.action.replace(credential, "[已隐藏]"),
               assertion=frame.assertion.replace(credential, "[已隐藏]"), result=frame.result, has_image=bool(raw))
        if frame.end:
            _close(db, row, "activity.failed" if failed else "activity.completed",
                   "已结束，存在失败断言" if failed else "已结束浏览器预览")
    return {"ok": True}


def router(ws):
    api = APIRouter()
    # Credentials are scoped to one task, connection and launcher. No bearer
    # secret enters SQLite, the event stream or any URL.
    secret = secrets.token_bytes(32)

    def credential(task, sid):
        return hmac.digest(secret, encode([task, sid]).encode(), "sha256").hex()

    @api.post("/local/v1/tasks/{task}/browser")
    def start(task: str, command: Start,
              key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=8, max_length=100)] = None):
        sid = _start(ws, task, command, key)
        return {"id": sid, "token": credential(task, sid) if command.source == "playwright" else ""}

    async def append(request, task, sid, external):
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 2 * MAX_IMAGE:
                raise Conflict("单帧请求过大，截图最多 1 MiB。")
            data.extend(chunk)
        return await run_in_threadpool(_append, ws, task, sid, data, external, credential(task, sid))

    @api.post("/local/v1/tasks/{task}/browser/{sid}")
    async def local(request: Request, task: str, sid: str):
        return await append(request, task, sid, False)

    @api.post("/preview/v1/tasks/{task}/browser/{sid}")
    async def external(request: Request, task: str, sid: str):
        if not secrets.compare_digest(request.headers.get("x-nasus-preview", "").encode(),
                                      credential(task, sid).encode()):
            raise HTTPException(403, "预览连接已失效")
        return await append(request, task, sid, True)

    @api.post("/local/v1/tasks/{task}/browser/{sid}/stop")
    def stop(task: str, sid: str):
        with ws.transaction(write=True) as db:
            row = one(db, "SELECT * FROM browser_sessions WHERE task_id=? AND id=?", task, sid)
            if not row["closed"]:
                _close(db, row, "activity.stopped", "已断开浏览器预览")
        return {"ok": True}

    @api.get("/local/v1/tasks/{task}/browser/{sid}/frames/{index}")
    def frame(task: str, sid: str, index: Annotated[int, Field(ge=1, le=MAX_FRAMES)]):
        with ws.transaction() as db:
            row = one(db, """SELECT mime,image FROM browser_frames f JOIN browser_sessions s ON s.id=f.session_id
                             WHERE s.task_id=? AND s.id=? AND f.position=? AND f.image IS NOT NULL""", task, sid, index)
        return Response(row["image"], media_type=row["mime"])

    return api
