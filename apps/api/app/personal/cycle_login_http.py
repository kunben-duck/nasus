"""Same-origin functional requests in the dedicated, manually confirmed browser."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from time import monotonic

import httpx

from . import cycle_runner as runner
from .cycle_login import LoginRequired


async def request(context, origin, step):
    """Use only the browser's own request context, without exporting its identity."""
    from playwright.async_api import Error, TimeoutError as BrowserTimeout
    from .cycle_login_ui import _login_route

    if context.is_closed():
        raise LoginRequired("window_closed", phase="http", write_uncertain=False)
    write = step.method not in ("GET", "HEAD")
    try:
        deadline = monotonic() + runner.STEP_SECONDS
        url = httpx.URL(runner.validate_origin(origin) + runner.validate_path(step.path))
        if _login_route(url):
            raise runner._Unverified("登录和认证由用户手动完成，接口用例未发送。")
        # Apply the same destination checks as for anonymous HTTP. Playwright
        # requires the original host for native browser origin handling.
        await asyncio.to_thread(runner._resolve, url.raw_host.decode("ascii"),
                                url.port or (443 if url.scheme == "https" else 80), deadline)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        headers, payload = runner._request_parts(step)
        response = await context.request.fetch(
            str(url), method=step.method, headers=headers, data=payload,
            max_redirects=0, max_retries=0, fail_on_status_code=False, timeout=remaining * 1000)
        try:
            status = response.status
            if status in (301, 302, 303, 307, 308, 401, 403, 419, 440):
                raise LoginRequired("http_login" if status < 400 else "http_denied",
                                    phase="http", status=status, write_uncertain=write)
            media = response.headers.get("content-type", "").split(";")[0].strip().lower()
            # A gateway may deliver its sign-in page with HTTP 200. Never
            # treat that as proof of a successful functional request.
            if 200 <= status < 300 and media in ("text/html", "application/xhtml+xml"):
                raise LoginRequired("http_login", phase="http", status=status, write_uncertain=write)
            runner._check_response(status, media, response.headers.get("content-encoding", "identity"))
            if int(response.headers.get("content-length", "0")) > runner.MAX_RESPONSE:
                raise runner._Unverified(f"HTTP {status}，响应超过 1 MiB。")
            raw = await response.body()
            if len(raw) > runner.MAX_RESPONSE:
                raise runner._Unverified(f"HTTP {status}，响应超过 1 MiB。")
            if 200 <= status < 300 and raw.lstrip()[:16].lower().startswith((b"<!doctype html", b"<html")):
                raise LoginRequired("http_login", phase="http", status=status, write_uncertain=write)
            return runner._decode(step, status, raw, media)
        finally:
            # BrowserContext lives across many checks. Release each response
            # immediately, including rejected redirects and failed assertions.
            with suppress(Error):
                await response.dispose()
    except (TimeoutError, BrowserTimeout):
        raise runner._Unverified("测试环境响应超时，未重发请求。") from None
    except (Error, OSError, ValueError, httpx.InvalidURL):
        if context.is_closed():
            raise LoginRequired("window_closed", phase="http", write_uncertain=write) from None
        raise runner._Unverified("测试环境连接或传输异常，未重发请求。") from None


def execute(fetch, origin, case, progress, *, allow_writes):
    if not callable(fetch):
        raise LoginRequired()
    return runner.execute(origin, case, progress, fetch=fetch, allow_writes=allow_writes)


def read_build(fetch, origin, path, field):
    if not callable(fetch):
        raise LoginRequired()
    return runner.read_build(origin, path, field, fetch=fetch)
