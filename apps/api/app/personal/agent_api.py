"""Personal task endpoints share the launcher session and origin checks."""
from typing import Annotated

from fastapi import APIRouter, Header, Query

from . import agent_store as store, case_search, project_library
from .agent_service import AgentService
from .agent_artifacts import Decision
from .storage import one

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)]


def router(service: AgentService):
    api = APIRouter(prefix="/local/v1")
    ws = service.ws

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
