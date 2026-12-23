"""Shared local browser startup. Never surface a raw driver error, URL or command line."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import os
import sys

from . import browser_discovery


class Failure(Exception):
    """Only these fixed fields may cross the local API or enter a test report."""
    def __init__(self, stage, code, message, suggestion):
        self.stage = stage
        self.code = code
        self.message = message
        self.suggestion = suggestion
        super().__init__(message + " " + suggestion)

    def detail(self):
        return dict(stage=self.stage, code=self.code, message=self.message, suggestion=self.suggestion)


_DRIVER = ("请完整解压或重新安装个人版桌面包，保留随附的驱动文件。" if getattr(sys, "frozen", False)
           else "请用启动个人版的同一个 Python 环境安装 apps/api/app/personal/requirements.txt 中的依赖并重启。")
_CHOOSE = "请在浏览器环境自检中选择已安装的 Chrome、Edge 或 Chromium 可执行文件。"
_PERMISSION = "请检查本机执行权限和企业应用管控策略，必要时联系管理员确认允许的浏览器。"
_PATH_ERRORS = {
    "invalid_path": "需要本机可执行文件的绝对路径，不能包含启动参数。",
    "unsupported_browser": "文件不是受支持的 Chrome、Edge 或 Chromium 浏览器。",
    "permission_denied": "无法读取或执行指定的浏览器文件。",
    "not_found": "指定的浏览器文件不存在或不是普通文件。",
}
_STAGES = {
    "driver": ("Playwright 驱动未能启动。", _DRIVER),
    "launch": ("浏览器进程未能启动。", _CHOOSE),
    "context": ("未能创建独立的浏览器环境。", "请检查临时目录写入权限、浏览器版本及企业策略，或改选其他浏览器。"),
    "page": ("未能创建可用的空白标签页。", "请检查浏览器是否意外退出或被系统限制，再尝试其他浏览器。"),
    "navigation": ("专用窗口已启动，但无法打开业务入口。", "请检查业务入口、公司网络、代理和站点证书。"),
    "check": ("浏览器自检未能完成。", "请关闭残留的自检窗口，重新检查运行环境。"),
}


def diagnose(stage, exc, name=""):
    """Classify known failures without interpolating error text, redirects or local paths."""
    if isinstance(exc, Failure):
        return exc
    hint = str(exc).lower()
    prefix = f"{name} · " if name else ""
    code, (message, advice) = stage + "_failed", _STAGES[stage]
    if stage == "navigation":
        if "err_cert_" in hint or "err_ssl_" in hint:
            code, message, advice = "certificate", "业务入口的 HTTPS 连接校验失败。", "请核对站点域名、系统时间和公司受信任证书。"
        elif "err_name_not_resolved" in hint:
            code, message, advice = "dns", "业务入口域名无法解析。", "请核对域名和公司网络的 DNS 配置。"
        elif "err_proxy_" in hint or "err_tunnel_" in hint:
            code, message, advice = "proxy", "无法通过当前代理连接业务入口。", "请核对浏览器的公司代理和内网站点配置。"
        elif "err_connection_refused" in hint:
            code, message = "refused", "业务入口拒绝了连接。"
    elif isinstance(exc, ImportError):
        code, message, advice = "missing_driver", "未找到可用的 Playwright Python 组件。", _DRIVER
    elif isinstance(exc, PermissionError) or any(x in hint for x in
            ("access is denied", "permission denied", "eacces", "eperm", "winerror 5]", "blocked by group policy")):
        code, message, advice = "permission_denied", "系统拒绝了启动所需的访问权限。", _PERMISSION
    elif "missing x server" in hint or "without having a xserver" in hint or "cannot open display" in hint:
        code, message, advice = "desktop", "没有可用的图形桌面。", "请在已登录的交互式桌面中启动个人版，保持桌面会话可用。"
    elif isinstance(exc, FileNotFoundError) or "executable doesn't exist" in hint or "distribution" in hint and "not found" in hint:
        code = "not_found"
        message = "未找到 Playwright 驱动程序。" if stage == "driver" else "未找到浏览器程序。"
    elif "winerror 193" in hint or "exec format error" in hint:
        code, message = "invalid_binary", "程序与当前操作系统或处理器架构不兼容。"
    elif "target page, context or browser has been closed" in hint or "browser closed" in hint:
        code, message, advice = "closed", "浏览器或标签页提前关闭。", "请勿关闭专用窗口，检查浏览器兼容性、桌面会话和应用管控策略。"
    if isinstance(exc, TimeoutError) or type(exc).__name__ == "TimeoutError" or "err_timed_out" in hint:
        code = "timeout"
        message = dict(driver="启动驱动", launch="启动浏览器", context="创建隔离环境",
                       page="创建空白页", navigation="访问业务入口", check="浏览器自检")[stage] + "超时。"
    return Failure(stage, code, prefix + message, advice)


def selected(manual):
    """Validate every launch, including after the selected file was moved or removed."""
    override = os.environ.get("NASUS_PERSONAL_CHROMIUM", "")
    if not manual and not override:
        return ""
    try:
        return browser_discovery.validate(manual) if manual else browser_discovery.validate_override(override)
    except ValueError as exc:
        code = str(exc) if str(exc) in _PATH_ERRORS else "invalid_path"
        label = "手动选择" if manual else "环境变量 NASUS_PERSONAL_CHROMIUM"
        advice = _PERMISSION if code == "permission_denied" else _CHOOSE
        if not manual:
            advice += "也可以修正或清除该环境变量后，完全退出并重启 nasus。"
        raise Failure("path", code, label + " · " + _PATH_ERRORS[code], advice) from None


def _record(rows, stage, message):
    if rows is not None:
        rows.append(dict(stage=stage, ok=True, message=message, suggestion=""))


async def driver(stack, rows=None):
    try:
        from playwright.async_api import async_playwright
        async with asyncio.timeout(15):
            pw = await stack.enter_async_context(async_playwright())
    except Exception as exc:
        raise diagnose("driver", exc) from None
    _record(rows, "driver", "Playwright 驱动已启动。")
    return pw


def _options(pw, manual):
    path = selected(manual)
    if path:
        yield "手动选择的浏览器" if manual else "环境变量指定的浏览器", dict(executable_path=path)
        return
    # Playwright may have a headless shell even when the full engine is absent.
    yield "Playwright Chromium", {}
    found = set()
    for item in browser_discovery.discover(playwright_path=pw.chromium.executable_path):
        if item["available"] and item["source"] == "system":
            found.add(item["name"].lower())
            yield item["name"], dict(executable_path=item["path"])
    # Keep channel resolution for installations in non-standard locations.
    for label, channel in (("Chrome", "chrome"), ("Edge", "msedge")):
        if not any(label.lower() in name for name in found):
            yield label, dict(channel=channel)


@dataclass
class Opened:
    name: str
    browser: object
    page: object = None


async def launch(pw, *, headless, manual="", args=(), stack=None, configure=None, rows=None):
    """Try candidates through page creation. Never retry after navigating to a target.

    A supplied stack owns the browser and context. Browser-only callers take
    ownership themselves. Failed attempts close before the next candidate.
    """
    failure = None
    for name, options in _options(pw, manual):
        stage = "launch"
        try:
            async with AsyncExitStack() as attempt:
                async with asyncio.timeout(25):
                    browser = await pw.chromium.launch(**options, headless=headless, args=list(args),
                                                       timeout=8000 if headless else 12000)
                    if stack is None:
                        return Opened(name, browser)
                    attempt.push_async_callback(browser.close)
                    _record(rows, stage, f"{name} 已启动。")
                    stage = "context"
                    context = await browser.new_context(accept_downloads=False, service_workers="block",
                                                        viewport={"width": 1280, "height": 800})
                    attempt.push_async_callback(context.close)
                    if configure:
                        await configure(context)
                    _record(rows, stage, "已创建独立的临时浏览器环境。")
                    stage = "page"
                    page = await context.new_page()
                    if page.is_closed():
                        raise Failure(stage, "closed", "空白标签页提前关闭。", _CHOOSE)
                    _record(rows, stage, "已成功打开空白标签页。")
                    stack.push_async_callback(attempt.pop_all().aclose)
                    return Opened(name, browser, page)
        except Exception as exc:
            problem = diagnose(stage, exc, name)
            if rows is not None:
                rows.append(dict(ok=False, **problem.detail()))
            if failure is None or problem.code != "not_found":
                failure = problem
    raise failure
