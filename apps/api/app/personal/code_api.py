"""Loopback-only code bindings, evidence and user-selected regression lists."""
from __future__ import annotations

import subprocess
import sys
from typing import Annotated

from fastapi import APIRouter, Header, Query
from pydantic import Field

from . import code_index as idx, impact
from .design import Contract
from .storage import Conflict, encode, one

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=100)]


class Preview(Contract):
    path: str = Field(min_length=1, max_length=4096)
    exclusions: str = Field(default="", max_length=2048)


class Bind(Contract):
    project: str = Field(min_length=1, max_length=80)
    token: str


class Link(Contract):
    path: str
    case_id: str
    revision: int
    remove: bool = False


class Selected(Contract):
    ids: list[str]


class Explain(Contract):
    model_id: str


def router(service):
    ws = service.ws
    api = APIRouter(prefix="/local/v1")

    @api.post("/code/choose")
    def choose():
        try:
            if sys.platform == "darwin":
                result = subprocess.run(
                    ["osascript", "-e", 'POSIX path of (choose folder with prompt "选择要建立画像的代码目录")'],
                    capture_output=True, text=True, timeout=180)
                return {"path": result.stdout.strip()}
            from tkinter import Tk, filedialog
            root = Tk()
            try:
                root.withdraw()
                return {"path": filedialog.askdirectory(title="选择代码目录", mustexist=True) or ""}
            finally:
                root.destroy()
        except Exception:
            raise Conflict("无法打开系统选择器，请填写绝对路径。") from None

    @api.post("/code/preview")
    def preview(command: Preview):
        return service.preview(command.path, command.exclusions)

    @api.post("/code/bind")
    def bind(command: Bind, key: Key):
        return service.bind(key, command.project, command.token)

    @api.get("/code")
    def sources(project: str):
        return service.list_roots(project.strip())

    @api.get("/code/{rid}")
    def details(rid: str, q: Annotated[str, Query(max_length=200)] = ""):
        return idx.details(ws, rid, q)

    @api.post("/code/{rid}/refresh")
    def refresh(rid: str):
        with service.lock:
            if rid not in service.watchers:
                raise Conflict("目录未授权。")
            service.watchers[rid][1].set()
        return {"id": rid}

    @api.post("/code/{rid}/revoke")
    def revoke(rid: str):
        with ws.transaction(write=True) as db:
            db.execute("UPDATE code_roots SET active=0 WHERE id=?", (rid,))
            db.execute("""UPDATE code_advice SET state='failed',error='授权已撤销'
                          WHERE state='queued' AND report_id IN (SELECT id FROM code_reports WHERE root_id=?)""",
                       (rid,))
        service.sync()
        return {"id": rid}

    @api.post("/code/{rid}/link")
    def link(rid: str, command: Link):
        with ws.transaction(write=True) as db:
            binding = idx.active(db, rid)
            params = (rid, command.case_id, command.path)
            if command.remove:
                db.execute("DELETE FROM code_links WHERE root_id=? AND case_id=? AND path=?", params)
            else:
                if command.path not in idx.files(db, binding):
                    raise Conflict("所选文件不在当前画像内。")
                if not any(c["id"] == command.case_id and c["revision"] == command.revision
                           for c in idx.case_list(db, binding["project_id"])):
                    raise Conflict("用例不在该项目内或修订已变化。")
                db.execute("""INSERT OR REPLACE INTO code_links(root_id,case_id,path,revision)
                              VALUES(?,?,?,?)""", (*params, command.revision))
        return {"id": rid}

    @api.post("/comparisons", status_code=202)
    def compare(options: impact.Comparison, key: Key):
        return service.submit(key, options)

    @api.get("/comparisons/{identifier}")
    def report(identifier: str):
        return service.report(identifier)

    @api.post("/comparisons/{identifier}/explain", status_code=202)
    def explain(identifier: str, command: Explain, key: Key):
        return service.explain(identifier, key, command.model_id)

    @api.post("/comparisons/{identifier}/selection")
    def select(identifier: str, command: Selected):
        import json
        with ws.transaction(write=True) as db:
            report = one(db, "SELECT * FROM code_reports WHERE id=? AND state='done'", identifier)
            root = idx.active(db, report["root_id"])
            revisions = {c["id"]: c["revision"] for c in idx.case_list(db, root["project_id"])}
            allowed = {c["id"] for c in json.loads(report["body"])["recommendations"]
                       if revisions.get(c["id"]) == c["revision"]}
            if not set(command.ids) <= allowed:
                raise Conflict("用例已变化或不属于这份报告，请重新分析。")
            db.execute("UPDATE code_reports SET chosen=? WHERE id=?", (encode(sorted(set(command.ids))), identifier))
        return {"id": identifier}
    return api
