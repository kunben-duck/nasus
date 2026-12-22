"""Project skill preferences. Only the local cycle controller can invoke skills."""
from fastapi import APIRouter
from pydantic import Field

from . import skill_registry
from .design import Contract


class Setting(Contract):
    version: str = Field(min_length=1, max_length=48)
    enabled: bool


def router(workspace):
    api = APIRouter(prefix="/local/v1/projects/{project}/skills")

    @api.get("")
    def skills(project: str):
        with workspace.transaction() as db:
            return skill_registry.discover(db, project)

    @api.put("/{skill_id}")
    def configure(project: str, skill_id: str, setting: Setting):
        with workspace.transaction(write=True) as db:
            return skill_registry.configure(db, project, skill_id, **setting.model_dump())

    return api
