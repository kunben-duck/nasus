"""Optional design hints. A control is neither an action grant nor an expected result."""
from __future__ import annotations

import asyncio
import re
from time import monotonic

import httpx

from . import (browser_environment, browser_scope, controller_plan, cycle_execution, cycle_login, cycle_login_ui,
               cycle_runner, cycle_targets, cycle_ui_runner as runner)
from .storage import Conflict

_ROLES = {"button", "link", "textbox", "combobox", "checkbox", "radio", "switch", "tab", "menuitem",
          "file", "download"}
_NAME = re.compile(r"[a-zA-Z\u3400-\u9fff][a-zA-Z\u3400-\u9fff _-]{1,39}")
_PRIVATE = re.compile(r"密码|口令|凭据|验证码|令牌|密钥|password|passcode|credential|secret|token|otp", re.I)

# No rule text is passed to the page. Never sample values, option lists or arbitrary body text.
_LABELS = r"""controls => {
  if (controls.length > 200) return [];
  const masked = '[data-nasus-mask],[aria-hidden=true],[hidden],[inert],[contenteditable]';
  const visible = e => e && !e.closest(masked) && e.getClientRects().length &&
    e.checkVisibility({opacityProperty:true,visibilityProperty:true});
  const sensitive = """ + runner._SENSITIVE + r""";
  const result = [];
  for (const el of controls) {
    if (!visible(el) || el.matches(':disabled,[aria-disabled=true]') || sensitive(el)) continue;
    const link = el.closest('a[href]');
    if (link && (link.origin !== location.origin || link.username || link.password ||
        (link.target && link.target !== '_self'))) continue;
    const role = el.matches('input[type=file]') ? 'file' : link?.hasAttribute('download') ? 'download'
      : el.getAttribute('role') || (el.matches('button,summary,input[type=button],input[type=submit]')
      ? 'button' : link ? 'link' : el.matches('select') ? 'combobox'
      : el.matches('input[type=checkbox],input[type=radio]') ? el.type : 'textbox');
    const label = el.labels?.length === 1 ? el.labels[0] : null;
    const direct = el.matches('button,summary,a,[role]') && !el.matches('input,textarea,select');
    const name = el.getAttribute('aria-label') || (visible(label) && !label.children.length && label.innerText)
      || el.placeholder || (direct && !el.querySelector(masked + ',input,select,textarea') && el.innerText);
    if (name && name.length <= 48) result.push([name.trim(), role]);
  }
  return result;
}"""


def _match(labels, rules):
    """Use only a unique control whose name already occurs literally in a supplied rule."""
    matches = {}
    for name, role in labels:
        if role not in _ROLES or not _NAME.fullmatch(name) or _PRIVATE.search(name):
            continue
        if not any(name in rule for rule in rules):
            continue
        key = name.casefold()
        matches[key] = None if key in matches else dict(name=name, role=role)
    return [item for item in matches.values() if item][:12]


async def _scan(page, scope, entry, rules):
    """Restrict even automatic document navigations to the one approved entry."""
    opened = False
    document = httpx.URL(entry.split("#")[0])

    async def guard(route):
        nonlocal opened
        req = route.request
        if req.resource_type == "document":
            if opened or httpx.URL(req.url) != document or req.frame != page.main_frame:
                scope.problem = "探索期间入口发生变更。"
                await route.abort()
                return
            opened = True
        await route.fallback()

    scope.observe_reads = cycle_login_ui._Traffic.observe_reads
    await page.context.route("**/*", guard)
    try:
        await page.goto(entry, wait_until="domcontentloaded", timeout=runner.ACTION_SECONDS * 1000)
        await scope.check_page(page)
        controls = page.locator(cycle_targets._CONTROLS + ",input[type=file]").filter(visible=True)
        previous = []
        stable = 0
        for _ in range(16):
            scope.check()
            if page.url != entry:
                return []
            labels = await controls.evaluate_all(_LABELS)
            current = _match(labels, rules)
            stable = stable + 1 if current and current == previous and not scope.pending else 0
            if stable >= 3:
                await scope.check_page(page)
                scope.check()
                return current if page.url == entry and not scope.pending else []
            previous = current
            await asyncio.sleep(.12)
        await scope.check_page(page)
        return []
    finally:
        scope.closing = True
        await page.context.unroute("**/*", guard)


async def _anonymous(cycle, stopping, path, rules):
    async with runner.isolated_page(cycle["origin"], False, stopping, path) as (page, scope):
        scope.origins = frozenset(browser_scope.authorized(cycle))
        async with asyncio.timeout(runner.ACTION_SECONDS + 4):
            return await _scan(page, scope, cycle["origin"] + cycle["entry_path"], rules)


async def _confirmed(page, cycle, stopping, rules):
    """Run on the login owner's loop, under its per-window lock and permanent deny route."""
    from playwright.async_api import Error
    url = httpx.URL(cycle["origin"])
    await asyncio.to_thread(cycle_runner._resolve, url.raw_host.decode("ascii"),
                            url.port or (443 if url.scheme == "https" else 80),
                            monotonic() + runner.ACTION_SECONDS)
    scope = cycle_login_ui._Traffic(page, cycle["origin"], False, stopping)
    scope.origins = frozenset(browser_scope.authorized(cycle))
    context, handler = page.context, scope.handle
    await context.route("**/*", handler)
    context.on("page", scope.popup)
    page.on("websocket", scope.socket)
    try:
        async with asyncio.timeout(runner.ACTION_SECONDS + 4):
            return await _scan(page, scope, cycle["origin"] + cycle["entry_path"], rules)
    finally:
        scope.closing = True
        await scope.transports.aclose()
        context.remove_listener("page", scope.popup)
        page.remove_listener("websocket", scope.socket)
        try:
            await page.goto("about:blank", timeout=5000)
            await context.unroute("**/*", handler)
            if scope.expired or page.url != "about:blank" or len(context.pages) != 1:
                raise cycle_login.LoginRequired()
            await page.set_content(cycle_login._IDLE, timeout=3000)
        except Error:
            raise cycle_login.LoginRequired() from None


def inspect(service, cycle, rules, node) -> list[dict]:
    """Unavailable hints never authorize a fallback login, extra operation or invented oracle."""
    stopping = service.stop.is_set
    if (not rules or stopping() or cycle.get("stale_reason") or not cycle.get("authorized")
            or not cycle.get("browser_authorized") or "ui-automation" not in cycle.get("_skills", {})):
        node.output("未启用本次只读探索，沿用需求原文设计。")
        return []
    try:
        controller_plan.require(cycle, "ui-automation")
        if cycle_login.entry(cycle["origin"] + cycle["entry_path"]) != (cycle["origin"], cycle["entry_path"]):
            raise Conflict("入口不一致。")
        if cycle.get("login_required"):
            service.logins.require(cycle["project_id"], cycle["origin"], cycle["_login_id"])
        if cycle.get("build_path"):
            from .cycle_service import check_build

            def check(current):
                try:
                    return check_build(current, service.logins)
                except cycle_login.LoginRequired:
                    raise Conflict("登录不可用，已跳过设计探索。") from None

            _, error = cycle_execution._verify(service, cycle, check, cycle["_work"].get("requires", []),
                                               "设计探索前检查构建")
            if error:
                node.output("构建未核实，已跳过入口探索。")
                return []
    except (Conflict, cycle_login.LoginRequired, KeyError):
        node.output("入口、授权或已确认登录不可用，已跳过探索。")
        return []

    node.output("只读查看已授权入口，仅匹配需求中已有的控件名称，不输入、不点击。")
    try:
        if cycle.get("login_required"):
            owner = service.logins
            hints = owner._submit(owner._use, cycle, lambda page: _confirmed(page, cycle, stopping, rules))
        else:
            path, _ = browser_environment.preference(service.ws)
            hints = asyncio.run(_anonymous(cycle, stopping, path, rules))
    except Exception:
        # An optional browser failure must never copy an exception, address or DOM into model inputs.
        node.output("入口暂不可用，已放弃页面线索，继续按原文设计。")
        return []
    node.output(f"已匹配 {len(hints)} 个唯一可见控件，仅用作设计线索，执行时重新定位。")
    return hints
