"""Loopback-only web app. A fresh browser session is issued on every launch."""
from __future__ import annotations

import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from . import browser_environment, browser_preview, model_log_api
from .design import Case, Contract
from .documents import MAX_BYTES, preview
from .exports import MIME, export
from .provider import Connection, ModelError
from .storage import Conflict, Workspace, project_id
from .tables import ImportCases, Selection, spreadsheet
from .workflow import Action, ImportDocuments, Start, Workflow
from .code_api import router as code_router
from .code_service import CodeService
from .agent_api import router as agent_router
from . import cycle_api, cycle_events, cycle_frames, skill_api
from .cycle_service import CycleService
from .agent_service import AgentService


class CreateProject(Contract):
    name: str = Field(min_length=1, max_length=80)


class SaveCase(Contract):
    revision: int
    content: Case
    confirm: bool


CommandKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)]


def _model_validation_message(exc: RequestValidationError) -> str:
    # Never return submitted values, unknown field names or raw parser messages.
    fields = {
        "name": "显示名称不能为空，最多 100 个字符。",
        "url": "模型地址不能为空，最多 500 个字符。",
        "model": "模型名称不能为空，最多 160 个字符。",
        "api_key": "API Key 应为不超过 2048 个字符的文本，本地模型可以留空。",
    }
    for error in exc.errors():
        if error["type"] in {"http_consent", "local_consent", "model_key_required"}:
            return error["msg"]
        location = error.get("loc", ())
        if len(location) == 2 and location[0] == "body" and location[1] in fields:
            if location[1] == "url" and error["type"] == "model_url":
                return error["msg"]  # Fixed messages defined by ModelConfig.
            return fields[location[1]]
    return "模型配置格式有误，请检查字段并重新提交。"


def create_app(workspace: Workspace, web: Path, origin: str):
    flow = Workflow(workspace)
    code = CodeService(workspace)
    agents = AgentService(workspace)
    cycles = CycleService(workspace)
    agent_enabled = os.environ.get("NASUS_PERSONAL_DISABLE_AGENT") != "1"
    token = secrets.token_urlsafe(32)
    index = (web / "personal.html").read_text(encoding="utf-8")

    @asynccontextmanager
    async def lifespan(app):
        cleanup = asyncio.create_task(model_log_api.expire(workspace.model_logs))
        flow.start()
        code.start()
        if agent_enabled:
            agents.start()
            cycles.start()
        try:
            async with browser_preview.lifecycle(workspace):
                yield
        finally:
            cleanup.cancel()
            await asyncio.gather(cleanup, return_exceptions=True)
            if agent_enabled:
                cycles.close()
                agents.close()
            code.close()
            flow.close()
            workspace.model_keys.clear()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(code_router(code))
    app.include_router(agent_router(agents))
    app.include_router(skill_api.router(workspace))
    app.include_router(cycle_api.router(cycles))
    app.include_router(cycle_events.router(workspace))
    app.include_router(cycle_frames.router(workspace))
    app.include_router(browser_preview.router(workspace))
    app.include_router(browser_environment.router(workspace))
    app.include_router(model_log_api.router(workspace.model_logs))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        headers = request.headers
        if ("http://" + headers.get("host", "") != origin or headers.get("origin", origin) != origin
                or headers.get("sec-fetch-site", "none") not in ("none", "same-origin")):
            return JSONResponse({"message": "只允许本机页面访问。"}, status_code=403)
        if request.url.path.startswith("/local/") and not secrets.compare_digest(
                headers.get("x-personal-session", "").encode(), token.encode()):
            return JSONResponse({"message": "应用已重启，请刷新页面。"}, status_code=403)
        if (not agent_enabled and request.method != "GET"
                and {"tasks", "cycles"}.intersection(request.url.path.split("/"))):
            message = ("测试周期执行已停用，请启用后重启。" if "cycles" in request.url.path.split("/")
                       else "nasus 对话功能已停用，请启用后重启。")
            return JSONResponse({"message": message}, 409)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; "
            "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        if request.method == "POST" and request.url.path == "/local/v1/models":
            return JSONResponse({"message": _model_validation_message(exc)}, 422)
        if "cycles" in request.url.path.split("/"):
            return JSONResponse({"message": cycle_api.validation_message(exc)}, 422)
        return JSONResponse({"message": "请检查必填项、内容长度和提交格式。"}, 422)

    @app.exception_handler(Conflict)
    @app.exception_handler(ModelError)
    async def failed(request, exc):
        return JSONResponse({"message": str(exc)}, 409 if isinstance(exc, Conflict) else 502)

    @app.get("/")
    def home():
        return HTMLResponse(index.replace("__PERSONAL_SESSION__", token))

    @app.get("/readyz")
    def ready():
        return {"status": "ready", "app": "nasus-personal"}

    @app.get("/local/v1/workspace")
    def overview():
        return {**workspace.overview(), "agent_enabled": agent_enabled}

    @app.post("/local/v1/projects")
    def create_project(command: CreateProject):
        with workspace.transaction(write=True) as db:
            return {"id": project_id(db, command.name), "name": command.name.strip()}

    @app.post("/local/v1/files")
    async def upload(request: Request, name: Annotated[str, Query(min_length=1, max_length=240)]):
        content = bytearray()
        async for part in request.stream():
            if len(content) + len(part) > MAX_BYTES:
                raise Conflict("仅支持 6 MB 以内的文件。")
            content.extend(part)
        return await run_in_threadpool(preview, workspace, name, bytes(content))

    @app.post("/local/v1/files/{source}/preview")
    def mapping(source: str, selection: Selection):
        return spreadsheet(workspace, source, selection)

    @app.post("/local/v1/files/{source}/import", status_code=201)
    def import_cases(source: str, selection: ImportCases, key: CommandKey):
        return spreadsheet(workspace, source, selection, key)

    @app.get("/local/v1/designs/{identifier}/exports/{kind}.{fmt}")
    def download(identifier: str, kind: str, fmt: str, revision: int):
        item = workspace.detail(identifier)
        if revision != item["revision"]:
            raise Conflict("该记录已更新，请刷新后再导出。")
        data = export(item, kind, fmt)
        return Response(data, media_type=MIME[fmt], headers={
            "Content-Disposition": f'attachment; filename="nasus-{kind}-r{revision}.{fmt}"'
        })

    @app.post("/local/v1/models", status_code=201)
    def connect(config: Connection):
        return {"id": workspace.add_model(config)}

    @app.post("/local/v1/models/{identifier}/activate")
    def activate(identifier: str):
        workspace.activate(identifier)
        return {"id": identifier}

    @app.post("/local/v1/designs", status_code=202)
    def start(command: Start, key: CommandKey):
        if command.model_id is not None:
            raise Conflict("独立需求生成已停用，请在对话中向 nasus 发送需求。")
        return flow.dispatch(key, command)

    @app.post("/local/v1/designs/batch", status_code=201)
    def import_documents(command: ImportDocuments, key: CommandKey):
        return flow.dispatch(key, command)

    @app.get("/local/v1/designs/{identifier}")
    def detail(identifier: str):
        return workspace.detail(identifier)

    @app.post("/local/v1/designs/{identifier}/actions", status_code=202)
    def action(identifier: str, command: Action, key: CommandKey):
        if command.action not in ("cancel", "save_scope", "revise_scope"):
            raise Conflict("请在对话中引用这条历史需求后继续。")
        return flow.dispatch(key, command, identifier)

    @app.post("/local/v1/designs/{identifier}/cases/{case_id}/revisions", status_code=201)
    def revise(identifier: str, case_id: str, edit: SaveCase):
        workspace.edit_case(identifier, case_id, edit.revision, edit.content, edit.confirm)
        return {"id": case_id, "revision": edit.revision + 1}

    @app.get("/nasus.png")
    def logo():
        return FileResponse(web / "nasus.png")

    for folder in ("fonts", "assets"):
        app.mount("/" + folder, StaticFiles(directory=web / folder))
    return app
