"""Project-scoped commands and immutable test evidence."""
from fastapi import APIRouter, Response

from . import cycle_batches, cycle_login, cycle_quality, cycle_store as store
from .agent_api import Key
from .storage import Conflict, one


def validation_message(exc):
    # Locate the invalid step without echoing user-provided paths or JSON.
    for error in exc.errors():
        loc = error.get("loc", ())
        if loc[:2] == ("body", "requirements"):
            return "请选择 2 至 20 份不同需求，并核对需求版本、优先级和前置需求。"
        if "browser_origins" in loc:
            return "最多可授权 16 个额外服务，请分别填写完整 HTTP(S) 来源，每项不超过 500 个字符。"
        if loc[:2] == ("body", "url"):
            return "请填写完整的 HTTP 或 HTTPS 被测系统地址，最长 2048 个字符。"
        if loc[:2] == ("body", "cases") and len(loc) >= 3 and isinstance(loc[2], int):
            subject = f"第 {loc[2] + 1} 条用例"
            if len(loc) > 4 and loc[3] == "steps" and isinstance(loc[4], int):
                subject += f"第 {loc[4] + 1} 步"
            if "UI" in loc:
                return subject + "的浏览器操作无效。请检查页面路径、CSS 选择器及操作值，勿填写凭据。"
            if loc[-1] == "steps" and error.get("type") == "value_error":
                return subject + "须使用同一种执行方式。浏览器用例须先打开页面、最后执行断言，接口用例最多 12 步。"
            return subject + "的配置无效。请核对版本、请求路径、状态码和 JSON 断言，勿填写凭据。"
    return "请核对周期名称、环境、构建、授权和操作说明。"


def router(service):
    api = APIRouter(prefix="/local/v1/projects/{project_id}/cycles")

    @api.get("")
    def cycles(project_id: str):
        with service.ws.transaction() as db:
            return store.summaries(db, project_id)

    @api.get("/cases")
    def cases(project_id: str):
        with service.ws.transaction() as db:
            return list(store.candidates(db, project_id))

    @api.post("")
    def create(project_id: str, command: store.Start, key: Key):
        return service.dispatch(project_id, command, key)

    @api.post("/auto")
    def auto_start(project_id: str, command: store.AutoStart, key: Key):
        return service.dispatch(project_id, command, key)

    @api.post("/login")
    def login(project_id: str, command: cycle_login.LoginCommand, key: Key):
        with service.ws.transaction() as db:
            one(db, "SELECT id FROM projects WHERE id=?", project_id)
        return service.logins.command(project_id, command.action, command.url, command.login_id)

    @api.get("/delegate-defaults")
    def defaults(project_id: str):
        from . import delegate_store
        with service.ws.transaction() as db:
            return delegate_store.defaults(db, project_id)

    @api.post("/delegate")
    def delegate(project_id: str, command: store.Delegate, key: Key):
        return service.dispatch(project_id, command, key)

    @api.post("/batches")
    def batch(project_id: str, command: cycle_batches.Batch, key: Key):
        return service.dispatch(project_id, command, key)

    @api.get("/batches")
    def batches(project_id: str):
        with service.ws.transaction() as db:
            return cycle_batches.summaries(db, project_id)

    @api.get("/batches/{identifier}")
    def batch_detail(project_id: str, identifier: str):
        with service.ws.transaction() as db:
            return cycle_batches.detail(db, project_id, identifier)

    @api.get("/batches/{identifier}/report")
    def batch_report(project_id: str, identifier: str):
        with service.ws.transaction() as db:
            data = cycle_batches.detail(db, project_id, identifier)
        return Response(data["markdown"], media_type="text/markdown",
                        headers={"Content-Disposition": f'attachment; filename="nasus-batch-{data["id"]}.md"'})

    @api.get("/{identifier}")
    def detail(project_id: str, identifier: str):
        with service.ws.transaction() as db:
            return store.detail(db, project_id, identifier)

    @api.get("/{identifier}/report")
    def report(project_id: str, identifier: str, run_id: str):
        with service.ws.transaction() as db:
            cycle = store.get(db, project_id, identifier)
        run = next((r for r in cycle["runs"] if r["id"] == run_id), None)
        if run is None:
            raise Conflict("此周期没有指定的测试记录。")
        return Response(cycle_quality.render_report(cycle, run), media_type="text/markdown",
                        headers={"Content-Disposition": f'attachment; filename="nasus-{run["id"]}.md"'})

    @api.post("/{identifier}/actions")
    def action(project_id: str, identifier: str, command: store.Action, key: Key):
        return service.dispatch(project_id, command, key, identifier)

    return api
