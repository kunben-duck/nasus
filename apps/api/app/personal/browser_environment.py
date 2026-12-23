"""Browser preferences stay in the local workspace, independent of projects and login grants."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from importlib.metadata import PackageNotFoundError, version
import os
from threading import Lock

from fastapi import APIRouter
from pydantic import Field

from . import browser_discovery as discovery, browser_runtime as runtime
from .design import Contract
from .storage import Conflict


class Check(Contract):
    path: str = Field(max_length=4096)
    save: bool = False
    revision: int = Field(ge=0)


def preference(ws):
    with ws.transaction() as db:
        row = db.execute("SELECT path,revision FROM browser_preference WHERE id=1").fetchone()
    return (row["path"], row["revision"]) if row else ("", 0)


def _save(ws, path, revision):
    with ws.transaction(write=True) as db:
        row = db.execute("SELECT revision FROM browser_preference WHERE id=1").fetchone()
        if revision != (row[0] if row else 0):
            raise Conflict("浏览器设置已变更，请重新识别后再保存。")
        db.execute("""INSERT INTO browser_preference(id,path,revision) VALUES(1,?,?)
                      ON CONFLICT(id) DO UPDATE SET path=excluded.path,revision=excluded.revision""",
                   (path, revision + 1))


def environment(ws):
    path, revision = preference(ws)
    override = os.environ.get("NASUS_PERSONAL_CHROMIUM", "")
    # A malformed environment variable could be an entire command or URL.
    if override:
        try:
            discovery.validate_override(override)
        except ValueError as exc:
            if str(exc) == "invalid_path" or any(c in override for c in "?|="):
                override = "（配置格式无效）"
    try:
        driver_version = version("playwright")
    except PackageNotFoundError:
        driver_version = ""
    return dict(mode="manual" if path else "auto", path=path, revision=revision,
                driver_version=driver_version, override=override, candidates=discovery.discover(path, override))


async def probe(path):
    """Use the real interactive startup sequence, without opening a site or touching any login."""
    rows = []
    try:
        if runtime.selected(path):
            rows.append(dict(stage="path", ok=True, message="已找到指定的本机浏览器文件。", suggestion=""))
        async with AsyncExitStack() as stack:
            pw = await runtime.driver(stack, rows)
            opened = await runtime.launch(pw, headless=False, manual=path, stack=stack, rows=rows)
            if opened.page.url != "about:blank" or opened.page.is_closed():
                raise runtime.Failure("page", "unexpected_page", "浏览器未保留独立空白页。",
                                      "请检查启动页设置和企业浏览器策略，或选择其他浏览器。")
            browser = f"{opened.name} · {opened.browser.version}"
        return dict(ok=True, rows=rows, browser=browser, saved=False)
    except Exception as exc:
        failure = runtime.diagnose("check", exc)
        last = dict(ok=False, **failure.detail())
        if last not in rows:
            rows.append(last)
        return dict(ok=False, rows=rows, browser="", saved=False)


def router(ws):
    api = APIRouter(prefix="/local/v1/browser")
    busy = Lock()

    @api.get("/environment")
    def read():
        return environment(ws)

    @api.post("/choose")
    def choose():
        if not busy.acquire(blocking=False):
            raise Conflict("已有浏览器选择或自检正在进行，请稍后重试。")
        try:
            return {"path": discovery.choose()}
        except RuntimeError:
            raise Conflict("系统文件选择器不可用，请手动输入浏览器可执行文件的绝对路径。") from None
        finally:
            busy.release()

    @api.post("/check")
    def check(command: Check):
        if not busy.acquire(blocking=False):
            raise Conflict("已有浏览器选择或自检正在进行，请稍后重试。")
        try:
            if command.save and preference(ws)[1] != command.revision:
                raise Conflict("浏览器设置已变更，请重新识别后再保存。")
            # FastAPI runs sync handlers off its event loop. On Windows the
            # Playwright driver needs subprocess support even under Uvicorn.
            factory = asyncio.ProactorEventLoop if os.name == "nt" else None
            with asyncio.Runner(loop_factory=factory) as runner:
                result = runner.run(probe(command.path))
            if result["ok"] and command.save:
                try:
                    path = discovery.validate(command.path) if command.path else ""
                except ValueError:
                    raise Conflict("浏览器路径已变更，请重新选择并自检。") from None
                _save(ws, path, command.revision)
                result["saved"] = True
            return result
        finally:
            busy.release()

    return api
