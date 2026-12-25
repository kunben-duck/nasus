"""Personal task endpoints share the launcher session and origin checks."""
import asyncio
from time import monotonic
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import agent_store as store, case_search, node_store, project_library
from .agent_service import AgentService
from .model_ui_probe import Probe, UICompatibility
from .agent_artifacts import Decision
from .storage import Conflict, encode, one

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)]
Cursor = Annotated[int, Query(ge=0, le=2**63 - 1)]
_HEARTBEAT_SECONDS = 10


def _output_page(ws, identifier, after, limit=200):
    # Read status and events in one snapshot so a concurrent completion cannot
    # end the stream before its final events have been delivered.
    with ws.transaction() as db:
        status = one(db, "SELECT status FROM agent_tasks WHERE id=?", identifier)["status"]
        rows = node_store.events(db, identifier, after, limit)
    return rows, status not in ("queued", "running") and len(rows) < limit


async def _stream_output(ws, request, identifier, after, page, watch=False, *, load_page=None):
    heartbeat = monotonic() + _HEARTBEAT_SECONDS
    while not await request.is_disconnected():
        rows, done = page
        for row in rows:
            after = row["seq"]
            yield f"id: {after}\ndata: {encode(row)}\n\n"
        if done and not watch:
            yield "event: end\ndata: {}\n\n"
            return
        if rows:
            heartbeat = monotonic() + _HEARTBEAT_SECONDS
        else:
            if monotonic() >= heartbeat:
                yield ": heartbeat\n\n"
                heartbeat = monotonic() + _HEARTBEAT_SECONDS
            await asyncio.sleep(0.2)
        try:
            page = await run_in_threadpool(load_page or _output_page, ws, identifier, after)
        except Conflict:  # Task deleted after the stream was opened.
            page, watch = ([], True), False


def router(service: AgentService):
    api = APIRouter(prefix="/local/v1")
    ws = service.ws
    compatibility = UICompatibility(ws)

    @api.get("/model-roles")
    def roles():
        with ws.transaction() as db:
            return store.settings(db)

    @api.put("/model-roles")
    def update(config: store.Settings):
        with ws.transaction(write=True) as db:
            return store.save_settings(db, config)

    @api.post("/models/{identifier}/capabilities")
    def capabilities(identifier: str):
        return service.probe(identifier)

    @api.get("/models/ui-compatibility")
    def ui_profiles():
        return compatibility.profiles()

    @api.post("/models/{identifier}/ui-compatibility")
    def check_ui(identifier: str, command: Probe):
        return compatibility.check(identifier, command)

    @api.get("/projects/{project}/tasks")
    def tasks(project: str):
        with ws.transaction() as db:
            one(db, "SELECT id FROM projects WHERE id=?", project)
            return store.summaries(db, project)

    @api.get("/projects/{project}/resources")
    def resources(project: str, kind: project_library.Kind,
                  q: Annotated[str, Query(max_length=300)] = "",
                  offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
                  limit: Annotated[int, Query(ge=1, le=100)] = 30,
                  visibility: Annotated[project_library.Visibility, Query(alias="filter")] = "all"):
        with ws.transaction() as db:
            return project_library.page(db, project, kind, q, offset, limit, visibility)

    @api.get("/projects/{project}/case-search")
    def cases(project: str, q: Annotated[str, Query(min_length=1, max_length=300)]):
        with ws.transaction() as db:
            one(db, "SELECT id FROM projects WHERE id=?", project)
            return case_search.ranked(db, project, q, limit=40)

    @api.post("/projects/{project}/tasks", status_code=202)
    def create_in_project(project: str, command: store.Start, key: Key):
        return service.dispatch(key, command, project=project)

    @api.post("/tasks", status_code=202)
    def create(command: store.Start, key: Key):
        return service.dispatch(key, command)

    @api.get("/tasks/{identifier}")
    def detail(identifier: str):
        with ws.transaction() as db:
            return store.detail(db, identifier)

    @api.get("/tasks/{identifier}/events")
    def log(identifier: str, after: Annotated[int, Query(ge=0)] = 0):
        with ws.transaction() as db:
            one(db, "SELECT id FROM agent_tasks WHERE id=?", identifier)
            return store.events(db, identifier, after)

    @api.get("/tasks/{identifier}/output")
    def output(identifier: str, after: Cursor = 0, limit: Annotated[int, Query(ge=1, le=500)] = 200):
        return _output_page(ws, identifier, after, limit)[0]

    @api.get("/tasks/{identifier}/output/stream")
    def stream(identifier: str, request: Request, after: Cursor = 0, watch: bool = False):
        # Resolve missing tasks before sending SSE response headers.
        page = _output_page(ws, identifier, after)
        # A monitor can stay open after the model returns: a user may now
        # collect browser evidence or edit a draft without another model call.
        return StreamingResponse(_stream_output(ws, request, identifier, after, page, watch),
                                 media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @api.post("/tasks/{identifier}/messages", status_code=202)
    def message(identifier: str, command: store.Message, key: Key):
        return service.dispatch(key, command, identifier)

    @api.post("/tasks/{identifier}/actions", status_code=202)
    def action(identifier: str, command: store.Action, key: Key):
        return service.dispatch(key, command, identifier)

    @api.post("/tasks/{identifier}/decisions", status_code=202)
    def decide(identifier: str, command: Decision, key: Key):
        return service.dispatch(key, command, identifier)

    return api
