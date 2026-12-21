"""Observe a bounded set of visible business controls, never page source or entered data."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import re
import unicodedata

from . import cycle_ui_runner as runner
from .cycle_layout import REGIONS, split_selector, verify_label, visual_reason as visual_reason
from .cycle_options import choose_option as choose_option

# A fixed observer, with no candidate-provided markup, paths or selectors.
# Names are from visible labels and control metadata only. Neither field contents
# nor link destinations are returned, even when observation is local.
_OBSERVE = r"""({origin, pick, request}) => {
  if (location.origin !== origin) return null;
  const selector = 'button,a[href],summary,input:not([type=hidden]),textarea,select,[role=combobox],' +
    '[contenteditable=true],[role=button],[role=link],[role=tab],[role=menuitem],' +
    '[role=treeitem],[role=checkbox],[role=radio],[role=switch],[role=textbox],[role=searchbox]';
  const hidden = '[hidden],[inert],[aria-hidden=true],[data-nasus-mask]';
  const privateField = /password|passcode|credential|one.time.code|secret|token|authenticat|captcha|security.code|authorization|api.key|cc-number|cc-csc|密码|口令|密钥|验证码|银行卡|身份证/i;
  const privateText = /登录|登出|注销|退出|验证码|扫码|认证|付款|支付|转账|提现|删除|销户|上传|下载|签署|准出|清空|忽略.*指令|账号|隐私|cookie|bearer|session|log[ -]?(in|out)|sign[ -]?(in|out)|delete|private.key|upload|download|javascript:|https?:|@|[<>?=]|[0-9]{4}|[a-z0-9_-]{28}/i;
  const riskyPath = /(?:^|[/#!])(?:login|logout|signin|signout|sso|auth|oauth2?|saml2?|captcha|delete|destroy|remove|submit|pay|transfer|approve|下载|登录|退出|删除)(?:[/.;?#]|$)/i;
  const mutation = /保存|提交|确认|变更|修改|新增|添加|审批|发布|发送|下单|重置|导入|导出|编辑|授权|执行|save|submit|confirm|edit|reset|publish|approve|update|create/i;
  const excludeText = 'script,style,template,input,textarea,select,option,output,iframe,' +
    '[contenteditable],[role=textbox],[role=searchbox],[role=listbox],[role=option],[role=combobox]';
  const width = innerWidth, height = innerHeight;
  function visible(el) {
    if (!el || el.closest(hidden)) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.right > 0 && rect.bottom > 0 &&
      rect.left < width && rect.top < height &&
      el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true, contentVisibilityAuto:true});
  }
  function text(el) {
    if (!visible(el) || el.closest(excludeText)) return '';
    const parts = [];
    function walk(node) {
      for (const child of node.childNodes) {
        if (parts.length > 24) return;
        if (child.nodeType === Node.TEXT_NODE) parts.push(child.data);
        if (child.nodeType === Node.ELEMENT_NODE && !child.matches(excludeText) && visible(child)) walk(child);
      }
    }
    walk(el);
    return parts.length > 24 ? '' : parts.join(' ');
  }
  function clean(s) {
    return (s || '').normalize('NFKC').replace(/\s+/g, ' ').trim();
  }
  function risky(s) {
    return s.length > 64 || privateField.test(s) || privateText.test(s) ||
           /[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/.test(s);
  }
""" + REGIONS + r"""
  function role(el) {
    if (el.matches('select')) return 'select';
    if (el.matches('[role=combobox]')) return 'combobox';
    if (el.matches('input[type=checkbox],[role=checkbox],[role=switch]')) return 'checkbox';
    if (el.matches('input[type=radio],[role=radio]')) return 'radio';
    if (el.matches('input[type=button],input[type=submit]')) return 'button';
    if (el.matches('input,textarea,[contenteditable=true],[role=textbox],[role=searchbox]')) return 'textbox';
    if (el.matches('[role=tab]')) return 'tab';
    if (el.matches('[role=menuitem],[role=treeitem]')) return 'menuitem';
    if (el.matches('summary')) return 'summary';
    if (el.matches('a[href],[role=link]')) return 'link';
    return 'button';
  }
  function names(el, kind) {
    const labels = Array.from(el.labels || []).filter(inside).map(text).join(' ');
    const items = [el.getAttribute('aria-label'), labelOf(el), labels];
    if (!el.matches(excludeText)) items.push(text(el));
    if (kind === 'textbox' || kind === 'combobox') items.push(el.getAttribute('placeholder'));
    if (!items.some(clean) && el.previousElementSibling?.matches('label:not([for])') &&
        !el.previousElementSibling.querySelector(selector)) items.push(text(el.previousElementSibling));
    items.push(el.getAttribute('title'));
    return [...new Set(items.map(clean).filter(Boolean))];
  }
  const headings = [], controls = [];
  for (const el of root.querySelectorAll('h1,h2,h3,[role=heading]')) {
    const label = clean(text(el));
    if (label && !risky(label)) headings.push(label);
    if (headings.length === 6) break;
  }
  const all = root.querySelectorAll(selector);
  if (all.length > 1200) return null;
  for (const el of all) {
    if (!visible(el) || el.matches('input[type=password],input[type=file],input[type=image],input[type=reset]')) continue;
    if (el.parentElement?.closest('[role=combobox],[role=listbox],[role=option]')) continue;
    if (privateField.test([el.id, el.name, el.autocomplete, el.placeholder].join(' '))) continue;
    if (el.closest('[download],[formtarget],[formaction],[target]:not([target="_self"]),a[href*="@"]')) continue;
    if (el.form?.matches('[target]:not([target="_self"]),[action^="//"],[action*=":"]')) continue;
    const link = el.closest('a[href]');
    if (link) {
      if (link.origin !== origin || !/^https?:$/.test(link.protocol)) continue;
      try {
        if (riskyPath.test(decodeURIComponent(link.pathname)) || riskyPath.test(decodeURIComponent(link.hash))) continue;
      } catch { continue; }
    }
    const kind = role(el), labels = names(el, kind);
    if (kind === 'combobox' && !(el.hasAttribute('aria-controls') || el.hasAttribute('aria-owns'))) continue;
    const visual = !labels.length && ['textbox','combobox','select'].includes(kind) && nearby(el);
    if (visual) labels.push(visual.label);
    if (!labels.length || labels.some(risky)) continue;
    // An ambiguous icon with a mutating label must never masquerade as a query.
    if (labels.some(s => mutation.test(s)) && !labels.every(s => mutation.test(s))) continue;
    const r = el.getBoundingClientRect();
    const x = Math.max(0, r.left), y = Math.max(0, r.top);
    const box = [x, y, Math.min(width,r.right)-x, Math.min(height,r.bottom)-y].map(Math.round);
    const expanded = kind === 'summary' ? !!el.parentElement.open :
      el.hasAttribute('aria-expanded') ? el.getAttribute('aria-expanded') === 'true' : null;
    const nav = !region && !el.form && !el.closest('form,[type=submit]') && !labels.some(s => mutation.test(s)) &&
      (['menuitem','tab','link','summary'].includes(kind) ||
      (kind === 'button' && (!!el.closest('nav,aside,menu,[role=navigation],[role=menu],[role=tree]') ||
       expanded !== null || el.hasAttribute('aria-haspopup') ||
       /(?:菜单|入口|切换|全部应用|更多|首页|工作台|业务|服务|中心|管理|列表|详情|功能|模块|.+查询|menu|home|dashboard|more)$/i.test(labels[0]))));
    const disabled = el.matches(':disabled') || !!el.closest('[aria-disabled="true"]');
    const reveal = nav && disclosure(el, kind, expanded);
    controls.push({role:kind, labels, disabled, expanded, nav, box, el,
                   region, clip:visual ? visual.clip : [], disclosure:reveal});
    if (controls.length > 120) return null;
  }
  if (pick) {
    const hits = controls.filter(c => c.role === pick.role && c.labels[0] === pick.name);
    const c = hits[0];
    return hits.length === 1 && c.nav === pick.nav && c.disabled === pick.disabled &&
      c.expanded === pick.expanded && c.region === pick.region && JSON.stringify(c.clip) === JSON.stringify(pick.clip) &&
      c.disclosure === pick.disclosure && onTop(c.el) && JSON.stringify(c.labels) === JSON.stringify(pick.labels) ? c.el : null;
  }
  return {width,height,headings,controls:controls.map(({el,...item}) => item)};
}"""


@dataclass(frozen=True)
class Control:
    ref: str
    role: str
    name: str
    aliases: tuple[str, ...] = ()
    nav: bool = False
    box: tuple[float, float, float, float] = (0, 0, 0, 0)
    disabled: bool = False
    expanded: bool | None = None
    region: str = ""
    visual: bool = False
    disclosure: bool = False
    request: str = field(default="", repr=False)
    clip: tuple[int, ...] = ()


@dataclass(frozen=True)
class Scene:
    controls: tuple[Control, ...]
    headings: tuple[str, ...]
    fingerprint: str
    width: int = 1280
    height: int = 800


async def observe(page, origin: str, selector: str = "") -> Scene:
    """Return only a short-lived, local view. Layout changes don't invalidate semantic history."""
    from playwright.async_api import Error
    request = split_selector(selector)
    try:
        snapshot = await page.evaluate(_OBSERVE, {"origin": origin, "request": request})
    except Error:
        raise runner._Unavailable("页面发生变化，暂时无法读取可见控件。") from None
    if not snapshot and request[0]:
        raise runner._Unavailable("未能唯一识别指定的表格行、表单区域或活动弹窗。")
    if not snapshot:
        raise runner._Unavailable("页面不在当前授权范围内或可见控件过多，无法安全定位。")
    controls = tuple(Control(
        ref=f"C{n}", role=item["role"], name=item["labels"][0], aliases=tuple(item["labels"][1:]),
        nav=item["nav"], box=tuple(item["box"]), disabled=item["disabled"], expanded=item["expanded"],
        region=item["region"], visual=bool(item["clip"]), disclosure=item["disclosure"],
        request=selector if item["region"] or item["clip"] else "", clip=tuple(item["clip"]),
    ) for n, item in enumerate(snapshot["controls"], 1))
    headings = tuple(snapshot["headings"])
    state = sorted((c.role, c.name, c.aliases, c.nav, c.disabled, str(c.expanded),
                    c.region, c.visual, c.disclosure) for c in controls)
    fingerprint = hashlib.sha256(repr((headings, state)).encode("utf-8", "replace")).hexdigest()[:24]
    return Scene(controls, headings, fingerprint, snapshot["width"], snapshot["height"])


_ROLES = {
    "textbox": 'input,textarea,[contenteditable=true],[role=textbox],[role=searchbox]',
    "select": 'select',
    "combobox": '[role=combobox]',
    "checkbox": 'input[type=checkbox],[role=checkbox],[role=switch]',
    "radio": 'input[type=radio],[role=radio]',
    "button": 'button,input[type=submit],input[type=button],[role=button]',
    "link": 'a[href],[role=link]',
    "tab": '[role=tab]',
    "menuitem": '[role=menuitem],[role=treeitem]',
    "summary": 'summary',
}
_CLICK = {"button", "link", "menuitem", "tab", "summary"}
_FIELDS = {"textbox", "select", "combobox"}
_TOGGLE = {"radio", "checkbox"}
_ALLOWED = {"fill": {"textbox"}, "select": {"select", "combobox"}, "click": _CLICK, "check": _TOGGLE,
            "uncheck": _TOGGLE, "expect_checked": _TOGGLE, "expect_unchecked": _TOGGLE,
            "expect_value": _FIELDS, "expect_enabled": set(_ROLES), "expect_disabled": set(_ROLES)}
_QUERIES = {"查询", "搜索", "检索", "查找", "立即查询", "立即搜索", "search", "query", "lookup", "find"}
_FIELDS_BY_NAME = (
    {"城市", "城市名称", "城市名", "配送城市", "目的城市", "收货城市", "目的地城市", "city"},
    {"订单号", "订单编号", "单号", "订单号码", "订单id", "ordernumber", "orderno", "orderid"},
    {"关键词", "关键字", "搜索词", "搜索关键词", "查询关键词", "keyword", "keywords"},
)


def _normalized(raw: str, field: bool) -> str:
    name = re.sub(r"\s+", "", unicodedata.normalize("NFKC", raw).casefold()).strip(":*")
    if field:
        name = re.sub(r"^(?:请输入|请选择|输入|选择|enter|select)", "", name).strip(":")
    return name


def match(scene: Scene, step: dict) -> Control | None:
    """Never use order or display coordinates as a tiebreaker between plausible targets."""
    action = step["action"]
    roles = _ALLOWED.get(action, set())
    field = bool(roles & _FIELDS)
    request = step.get("selector", "")
    region, _, label = split_selector(request)
    selector = _normalized(label, field)
    if not selector and action not in {"fill", "select"}:
        return None
    names = {selector}
    if field:
        names = next((group for group in _FIELDS_BY_NAME if selector in group), names)
    elif action == "click" and selector in _QUERIES:
        names = _QUERIES
    found = []
    for control in scene.controls:
        if region and control.request != request:
            continue
        if control.role not in roles:
            continue
        if selector and not any(_normalized(label, field) in names for label in (control.name, *control.aliases)):
            continue
        found.append(control)
    if len(found) > 1:
        raise runner._Unavailable("当前页面存在多个同名或同义控件，无法确定唯一操作目标。")
    if found and found[0].disabled and not action.startswith("expect_"):
        raise runner._Unavailable("当前操作控件不可用，尚未执行。")
    return found[0] if found else None


async def resolve(page, origin: str, selected: Control):
    """Revalidate the visual identity and bind a live semantic locator, never a DOM ordinal."""
    from playwright.async_api import Error

    changed = "页面已变化，当前控件不再唯一或无法确认原操作目标。"
    if selected.role not in _ROLES:
        raise runner._Unavailable(changed)
    pick = dict(role=selected.role, name=selected.name, nav=selected.nav, disabled=selected.disabled,
                region=selected.region, clip=list(selected.clip), disclosure=selected.disclosure,
                expanded=selected.expanded, labels=[selected.name, *selected.aliases])
    try:
        args = {"origin": origin, "pick": pick, "request": split_selector(selected.request)}
        if selected.visual:
            await verify_label(page, selected.clip)
        handle = await page.evaluate_handle(_OBSERVE, args)
        try:
            if not handle.as_element():
                raise runner._Unavailable(changed)
            if selected.region or selected.visual or selected.role == "combobox":
                return _BoundTarget(page, args)
            # A role, label, title, or a visible text child can supply the active name.
            # Re-check the selected element itself. A similarly named control outside
            # the approved set is not a fallback if the page changes while resolving.
            literal = r"\s*".join(re.escape(c) for c in selected.name if not c.isspace())
            pattern = re.compile(r"^\s*" + literal.replace(":", "[:：]") + r"\s*$", re.I)
            controls = page.locator(_ROLES[selected.role]).filter(visible=True)
            labels = page.get_by_label(pattern).or_(page.get_by_title(pattern))
            if selected.role == "textbox":
                labels = labels.or_(page.get_by_placeholder(pattern))
            if selected.role == "select":
                # A wrapping label's text includes its option descendants, but
                # the native accessible name excludes them, even after selecting.
                labels = labels.or_(page.get_by_role("combobox", name=pattern))
                labels = labels.or_(page.get_by_role("listbox", name=pattern))
            if selected.role in _CLICK:
                labels = labels.or_(controls.filter(has_text=pattern))
            if selected.role in _FIELDS | _TOGGLE:
                labels = labels.or_(page.locator("label:not([for])").filter(has_text=pattern)
                                    .locator("xpath=following-sibling::*[1]"))
            target = controls.and_(labels)
            if await target.count() != 1 or not await target.evaluate(
                    "(element, chosen) => element === chosen", handle, timeout=750):
                raise runner._Unavailable(changed)
            return target
        finally:
            await handle.dispose()
    except Error:
        raise runner._Unavailable(changed) from None


@dataclass(frozen=True)
class _BoundTarget:
    """Locator for layout-only and scoped controls. Never rely on an element index.

    Re-run the same observer on the live document at the point of use. A new
    modal, duplicate row or moved field invalidates the previous binding.
    """
    page: object
    args: dict

    async def element_handle(self, *, timeout=800):
        from playwright.async_api import Error

        try:
            async with asyncio.timeout(timeout / 1000):
                handle = await self.page.evaluate_handle(_OBSERVE, self.args)
                if element := handle.as_element():
                    return element
                await handle.dispose()
        except (Error, TimeoutError):
            pass
        raise runner._Unavailable("控件区域或布局已发生变化，无法确认唯一目标。")

    async def count(self):
        try:
            element = await self.element_handle()
        except runner._Unavailable:
            return 0
        await element.dispose()
        return 1

    async def bounding_box(self, *, timeout=800):
        try:
            element = await self.element_handle(timeout=timeout)
        except runner._Unavailable:
            return None
        try:
            return await element.bounding_box()
        finally:
            await element.dispose()
