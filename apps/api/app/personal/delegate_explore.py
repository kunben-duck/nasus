"""Bounded discovery of public navigation. The DOM cannot supply instructions or business requirements."""
from __future__ import annotations

import asyncio
import re

from . import browser_environment, browser_scope, cycle_ui_runner, delegate_coverage
from .storage import Conflict

# Public destinations only. A label must denote the requested feature AND
# the frozen href must be a route for that feature, without data or query.
_PUBLIC = {
    "注册": (r"(?:使用邮箱|邮箱|手机|立即|免费|去|新用户)?(?:注册(?:账号|账户)?|创建(?:新)?(?:账号|账户))|sign up|register|create account",
           r"register|sign-?up|registration|create-account"),
    "帮助": (r"帮助(?:中心)?|help(?: center)?", r"help|support|help-center"),
    "文档": (r"(?:开发|使用|产品|开发者)?文档|docs|documentation", r"docs|documentation"),
    "关于": (r"关于(?:我们)?|about(?: us)?", r"about|about-us"),
}
_GOAL = re.compile(
    r"(?:(?:请)?(?:帮我)?(?:全程测试|检查|测试|验证))?"
    r"\s*(?:[a-zA-Z][a-zA-Z0-9._-]{0,30}\s*)?(?:(?:登录页面?|首页|主页|当前页|入口页|网页|网站|页面)(?:上|中)?的?)?"
    r"(?P<topic>注册|帮助(?:中心)?|文档|关于(?:我们)?)(?:入口|链接)(?:的)?"
    r"(?:是否(?:可以)?(?:正常(?:打开|跳转)?|可用|可达|打开|访问)|可用性|可达性|跳转|导航)?")
_POLICY = re.compile(
    r"(?:请)?(?:自主|自动|自行)(?:探索(?:系统|页面|网站)?|设计(?:并执行)?(?:测试)?用例|设计并执行测试|执行测试)|"
    r"设计(?:并执行)?(?:测试)?用例|设计并执行测试|执行测试|(?:并)?(?:输出|生成)(?:测试)?报告|"
    r"(?:只做|仅做|仅限)?只读(?:检查|测试|操作)?|(?:不|禁止|无需)(?:提交(?:注册|表单)?|注册|登录|写入)")
_HEADER = "【nasus 只读探索生成的导航检查，仅验证入口与链接目标路径】"
_REASON = "依据已授权入口的可见链接与同源目标路径自动设计。仅核对导航，不推断业务结果。"


def goal(d):
    if not d.get("p6") or d.get("answers") or d.get("include_code"):
        return None
    if re.search(r"no|never|avoid|skip|forbid|without|except|disable|exclude|don't|stop", d["requirement"], re.I):
        return None
    parts = [p.strip() for p in re.split(r"[，,、。；;！？?!\n]+", d["requirement"]) if p.strip()]
    if not parts or not all(_POLICY.fullmatch(p) for p in parts[1:]):
        return None
    match = _GOAL.fullmatch(parts[0])
    return match["topic"][:2] if match else None


def supported(cycle):
    return (cycle.get("authorized") and cycle.get("browser_authorized") and not cycle.get("allow_writes")
            and not cycle.get("login_required") and "_skills" in cycle and goal(cycle["delegation"]))


def select(topic, candidates, entry):
    """Fail closed on ambiguous or unsupported matching controls. Ignore unrelated content."""
    names, routes = _PUBLIC[topic]
    result = []
    for name, path in candidates:
        if not re.fullmatch(names, name, re.I):
            continue
        if (not re.fullmatch(r"/(?:(?:zh|zh-CN|en|app|auth|account|user)/){0,2}(?:" + routes + r")/?", path, re.I)
                or path == entry.split("?", 1)[0] or any(x["name"] == name for x in result)):
            return []
        result.append(dict(name=name, path=path))
    return result if len(result) <= 8 else []


class BlockedServices(Conflict):
    def __init__(self, network):
        super().__init__("只读探索的入口依赖其他服务，请核对本轮请求来源。")
        self.network = network


async def _inspect(cycle, stopping, browser_path):
    from playwright.async_api import Error
    origin = cycle["origin"]
    scope = None
    try:
        async with cycle_ui_runner.isolated_page(origin, False, stopping, browser_path) as (page, scope):
            scope.origins = frozenset(browser_scope.authorized(cycle))
            await page.goto(origin + cycle["entry_path"], wait_until="domcontentloaded")
            anchors = page.locator("a[href]").filter(visible=True)
            # Let a client-rendered page attach its links. Never click during discovery.
            previous = []
            stable = 0
            for _ in range(25):
                scope.check()
                if page.url != origin + cycle["entry_path"]:
                    raise Conflict("只读探索时入口发生跳转，请配置最终页面。")
                candidates = await anchors.evaluate_all("""els => els.slice(0, 201).map(el => {
                    const label = (el.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
                    const safe = el.origin === location.origin && !el.username && !el.password &&
                        !el.search && !el.hash && !el.hasAttribute('download') &&
                        (!el.target || el.target === '_self') && !el.closest('[data-nasus-mask]') &&
                        el.pathname.length <= 100;
                    return [label, safe ? el.pathname : ''];
                })""")
                if len(candidates) > 200:
                    return []
                links = select(goal(cycle["delegation"]), candidates, cycle["entry_path"])
                stable = stable + 1 if links and links == previous else 0
                previous = links
                if stable >= 3:
                    scope.check()
                    return links
                await asyncio.sleep(.12)
            return []
    except (Error, TimeoutError, cycle_ui_runner._Unavailable, OSError):
        if scope and any(n["severity"] == "blocked" for n in scope.network):
            raise BlockedServices(scope.network) from None
        raise Conflict("只读探索未能加载已授权的入口，请核对环境后重试。") from None


def inspect(service, cycle):
    if not supported(cycle):
        raise Conflict("当前授权不支持只读探索。")
    path, _ = browser_environment.preference(service.ws)
    try:
        return asyncio.run(_inspect(cycle, service.stop.is_set, path))
    except (ImportError, InterruptedError):
        raise Conflict("只读探索已中断，请核对本机浏览器环境后继续。") from None


def design(d):
    """Reconstruct the entire generated design from the isolated inventory at every trust boundary."""
    topic = goal(d)
    observed = d["exploration"]
    links = observed["links"]
    if (not topic or not links or select(topic, [(x["name"], x["path"]) for x in links], observed["entry"]) != links):
        raise Conflict("探索范围与已核对的导航目标不一致。")
    rows, cards = [], []
    brief = d["requirement"] + "\n" + _HEADER
    for i, link in enumerate(links, 1):
        action = f'点击“{link["name"]}”链接'
        expected = f'页面跳转到“{link["path"]}”'
        rule = f"{action}，{expected}。"
        point = f'只读导航 · {link["name"]}'
        step = dict(action=action, expected=expected)
        if delegate_coverage.ui_step(rule, min_actions=1) != step:
            raise Conflict("无法安全解析探索得到的导航检查。")
        rows.append(dict(point=point, source=rule, content=dict(title=point, precondition="", steps=[step])))
        start = len(brief) + 1
        brief += "\n" + rule
        span = dict(source="只读探索设计", quote=rule, start=start, end=len(brief))
        cards.append(dict(id=f"AC-{i:03d}", statement=rule, evidence=[span], status="verified", reason=_REASON))
    return brief, rows, cards


def verify(cycle, rows):
    d = cycle["delegation"]
    if not supported(cycle) or d["exploration"]["entry"] != cycle["entry_path"]:
        raise Conflict("只读探索的入口或授权已变更。")
    brief, drafts, cards = design(d)
    if (rows != drafts or d["criteria"] != [row["source"] for row in drafts] or d["acceptance"] != cards):
        raise Conflict("只读导航计划与探索证据不一致。")
    return brief
