"""Session-protected, read-only diagnostics with explicit local privacy controls."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import sqlite3
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from .design import Contract
from .model_log_store import Store
from .storage import Conflict


class Settings(Contract):
    detailed: bool
    retention_days: int = Field(ge=1, le=30)


class Clear(Contract):
    confirm: bool


async def expire(store: Store):
    while True:
        await asyncio.sleep(3600)
        await asyncio.to_thread(store.cleanup)


@contextmanager
def available(store):
    try:
        if not store.ready:
            raise Conflict("模型调用日志暂不可用，请检查本机数据目录。")
        yield
    except (sqlite3.Error, OSError, ValueError):
        raise Conflict("无法读写模型调用日志，请检查磁盘空间和数据目录。") from None


Filter = Annotated[str, Query(max_length=256)]


def router(store: Store):
    routes = APIRouter(prefix="/local/v1/model-logs")

    @routes.get("")
    def search(project_id: Filter = "", task_id: Filter = "", turn_id: Filter = "", run_id: Filter = "",
               activity_id: Filter = "", trace_id: Filter = "", role: Filter = "", source: Filter = "",
               status: Filter = "", model: Filter = "", model_id: Filter = "", error_code: Filter = "",
               before: Annotated[int | None, Query(gt=0, le=2**63-1)] = None,
               limit: Annotated[int, Query(ge=1, le=100)] = 40):
        with available(store):
            return store.list(project_id=project_id, task_id=task_id, turn_id=turn_id, run_id=run_id,
                              activity_id=activity_id, trace_id=trace_id, role=role, source=source, status=status,
                              model=model, model_id=model_id, error_code=error_code, before=before, limit=limit)

    @routes.post("/settings")
    def configure(settings: Settings):
        with available(store):
            return store.configure(**settings.model_dump())

    @routes.post("/clear")
    def clear(command: Clear):
        if not command.confirm:
            raise Conflict("请确认清空模型日志。")
        with available(store):
            return {"deleted": store.clear()}

    @routes.get("/{identifier}")
    def detail(identifier: str):
        with available(store):
            row = store.detail(identifier)
        if row is None:
            raise HTTPException(404, detail="该调用日志已清理或不存在。")
        return row

    return routes
