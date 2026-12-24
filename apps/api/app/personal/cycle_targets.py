"""Resolve approved intent against the *current* page, without accepting executable selectors."""
from __future__ import annotations

import asyncio
import re
from time import monotonic

import httpx

from . import cycle_ui_runner as runner

# Restrict matches to controls capable of the requested operation. The query
# is evaluated again after screenshots, so a rerender cannot reuse a stale id.
_EDIT = ('input:not([type=hidden],[type=file],[type=checkbox],[type=radio],[type=button],'
         '[type=submit],[type=reset],[type=image]),textarea,[contenteditable=true]')
_TOGGLE = 'input[type=checkbox],input[type=radio],[role=checkbox],[role=switch],[role=radio]'
_CLICK = ('button,a[href],input[type=button],input[type=submit],[role=button],[role=link],'
          '[role=tab],[role=menuitem],summary')
_CONTROLS = f"{_EDIT},{_TOGGLE},{_CLICK},select"
RESOLVE_SECONDS = 2.8


def _name(label, *, editable=False):
    # Literal text only. Optional decorations are fixed application grammar,
    # never a regex, a path or an executable snippet supplied by a case/model.
    words = r"\s*".join(re.escape(word) for word in label.split())
    prefix = r"(?:请输入|请选择|输入|选择|enter\s+|select\s+)?" if editable else ""
    return re.compile(r"^\s*[*＊]?\s*" + prefix + words + r"\s*[:：*＊]?\s*$", re.I)


def _controls(page, action, name):
    kind = {
        "fill": _EDIT, "select": "select", "expect_value": _EDIT + ",select",
        "click": _CLICK, "check": _TOGGLE, "uncheck": _TOGGLE,
        "expect_checked": _TOGGLE, "expect_unchecked": _TOGGLE,
    }.get(action, _CONTROLS)
    candidates = page.locator(kind).filter(visible=True)
    if not name:
        if action not in {"fill", "select", "expect_value"}:
            raise runner._Unavailable("用例没有指明操作目标。")
        return candidates
    exact = _name(name)
    labels = page.get_by_label(exact).or_(page.get_by_title(exact)).or_(page.get_by_test_id(name))
    labels = labels.or_(page.get_by_placeholder(_name(name, editable=True)))
    if kind not in (_TOGGLE, _CLICK):
        for role in ("combobox", "listbox", "textbox", "searchbox", "spinbutton"):
            labels = labels.or_(page.get_by_role(role, name=exact))
    if action not in {"fill", "select", "expect_value"}:
        for role in ("button", "link", "menuitem", "tab", "checkbox", "radio", "switch"):
            labels = labels.or_(page.get_by_role(role, name=exact))
        labels = labels.or_(page.locator(_CLICK).filter(has_text=exact))
    # Some forms place an unassociated label immediately before the field.
    if kind != _CLICK:
        adjacent = (page.locator("label:not([for])").filter(has_text=exact, has_not=page.locator(_CONTROLS))
                    .locator("xpath=following-sibling::*[1][not(@aria-label or @aria-labelledby)]"))
        labels = labels.or_(adjacent)
    return candidates.and_(labels)


async def _count(locator):
    count = await locator.count()
    if count > 1:
        raise runner._Unavailable("页面存在多个同名目标，未选择其中任意一项。")
    return count


async def resolve(page, step: dict):
    """Discover a unique visible target. No input or navigation in this phase."""
    try:
        async with asyncio.timeout(RESOLVE_SECONDS):
            return await _discover(page, step)
    except TimeoutError:
        raise runner._Unavailable("未识别到用例所指的可见控件，请确认测试数据与页面状态。") from None


async def _discover(page, step):
    action = step["action"]
    name = step.get("selector", "").strip()
    if action in ("open", "expect_url"):
        return None
    if action == "expect_text":
        if not name:
            return page.locator("body")
        label = _name(name)
        target = page.get_by_label(label).or_(page.get_by_title(label)).or_(page.get_by_test_id(name))
        if name.casefold() in {"结果", "查询结果", "搜索结果", "状态", "提示", "提示信息", "result", "status", "message"}:
            target = target.or_(page.locator('output,[role=status],[role=alert]'))
        target = target.filter(visible=True)
    elif action in ("expect_visible", "expect_hidden"):
        controls = _controls(page, action, name)
        if await _count(controls):
            return controls
        return page.get_by_text(name, exact=True).filter(visible=True)
    else:
        target = _controls(page, action, name)
    while not await _count(target):
        await asyncio.sleep(0.1)
    return target


async def check_origin(control, origin):
    """A wait may have resolved after navigation. Check the handle in its own document."""
    if not await control.evaluate("""(el, expected) => el.isConnected && window === window.top &&
        (expected === 'about:blank' ? location.href === expected : location.origin === expected)
    """, str(origin)):
        raise runner._Unavailable("控件已离开授权页面，未继续操作。")


async def activation(control, *, writes, action="click"):
    """Check the actual target before activation, including label and submitter overrides.

    These checks apply to the Agent's own input. They do not inspect or intercept
    network requests made by the page. Never return form values or target URLs.
    """
    result = await control.evaluate(r"""(element, {writes, action}) => {
      const sensitive = """ + runner._SENSITIVE + r""";
      const button = element.closest('button,input,textarea,select,label') ||
        element.closest('[role=button]') || element;
      const field = button.control || button;
      if (!field.isConnected || sensitive(field)) return 'protected';
      const baseTarget = document.querySelector('base[target]')?.getAttribute('target');
      function allowed(raw, target) {
        if (target && target.toLowerCase() !== '_self') return false;
        try {
          const url = new URL(raw, document.baseURI);
          return url.origin === location.origin && !url.username && !url.password &&
            (/^https?:$/.test(url.protocol) || (action === 'download' && url.protocol === 'blob:'));
        } catch { return false; }
      }
      const link = element.closest('a[href],area[href]') || field.closest('a[href],area[href]');
      if (link && (!allowed(link.getAttribute('href'), link.getAttribute('target') ?? baseTarget) ||
          (link.hasAttribute('download') && action !== 'download'))) return 'destination';
      const form = field.form;
      const submit = el => el.matches('button,input') && ['submit', 'image'].includes(el.type);
      // Enter in an input may activate the first associated submit button.
      if (form && (submit(field) || action === 'enter')) {
        const sender = submit(field) ? field : [...document.querySelectorAll('button,input')]
          .find(el => el.form === form && submit(el));
        const target = sender?.getAttribute('formtarget') ?? form.getAttribute('target') ?? baseTarget;
        const url = sender?.getAttribute('formaction') ?? form.getAttribute('action');
        if (!allowed(url || location.href, target)) return 'destination';
        const method = sender?.getAttribute('formmethod') ?? form.getAttribute('method') ?? 'get';
        if (!writes && method.toLowerCase() !== 'get') return 'write';
      }
      if (!writes) {
        const labels = [field.getAttribute('aria-label'), field.innerText, field.title,
          field.matches('input[type=submit],input[type=button]') ? field.value : ''];
        const mutates = /删除|保存|提交|支付|发送|注销|清空|\b(?:delete|save|submit|pay|send|logout|remove)\b/i;
        const reads = /^(?:查询|搜索|检索|查找|查看|预览|刷新|search|find|preview|refresh)$/i;
        if (mutates.test(labels.join(' '))) return 'write';
        if (!link && action !== 'download' && !field.matches('summary,[role=tab]') &&
            !labels.some(label => reads.test(label?.trim())))
          return 'write';
      }
      if (!link) return null;
      const url = new URL(link.getAttribute('href'), document.baseURI);
      if (!url.hash || /^#!?\//.test(url.hash)) return null;
      return {path: url.pathname, hash: url.hash};
    }""", dict(writes=writes, action=action))
    if result == "protected":
        raise runner._Unavailable("操作目标已失效或关联敏感字段，未激活控件。")
    if result == "destination":
        raise runner._Unavailable("控件指向授权页面以外的目标、其他窗口或计划外下载，未激活控件。")
    if result == "write":
        raise runner._Unavailable("无法确认该控件为只读操作，需要写入授权，未激活控件。")
    return result


async def click(control, *, writes=False):
    destination = await activation(control, writes=writes)
    await control.click()
    return destination


# Compare rendered lines, not raw HTML, form values, hidden templates or
# arbitrary substrings. Inline markup must not turn “不<b>可配送</b>” into a pass.
# Return only booleans or fixed outcome codes. No page text enters the evidence.
_RENDERED_TEXT = r"""(root, request) => {
  const anchor = typeof request === 'string' ? null : request.anchor;
  const expected = anchor ? request.expected : request;
  const normalize = s => s.normalize('NFKC').replace(/\s+/g, ' ').trim();
  const skip = 'script,style,noscript,template,input,textarea,select,option,button,label,' +
    '[contenteditable],[role=textbox],[role=button],[data-nasus-mask],iframe';
  function inView(node, rect, text = false) {
    if (!rect.width || !rect.height) return false;
    let left = 0, top = 0, right = innerWidth, bottom = innerHeight;
    for (let parent = node; parent; parent = parent.parentElement) {
      const style = getComputedStyle(parent);
      if (style.visibility !== 'visible' || style.display === 'none' ||
          style.opacity === '0' || style.contentVisibility === 'hidden') return false;
      if (parent === document.documentElement) break;
      const box = parent.getBoundingClientRect();
      if (style.overflowX !== 'visible') {
        left = Math.max(left, box.left);
        right = Math.min(right, box.right);
      }
      if (style.overflowY !== 'visible') {
        top = Math.max(top, box.top);
        bottom = Math.min(bottom, box.bottom);
      }
    }
    if (!text) return Math.max(left, rect.left) < Math.min(right, rect.right) &&
      Math.max(top, rect.top) < Math.min(bottom, rect.bottom);
    const x = (rect.left + rect.right) / 2, y = (rect.top + rect.bottom) / 2;
    return x >= left && x < right && y >= top && y < bottom;
  }
  if (anchor) {
    if (location.pathname !== anchor.path) return 'path';
    if (location.hash !== anchor.hash) return 'hash';
    let id = anchor.hash.slice(1);
    try { id = decodeURIComponent(id); } catch {}
    const areas = Array.from(document.querySelectorAll('[id]')).filter(el => el.id === id);
    if (!areas.length) areas.push(...Array.from(document.getElementsByName(id)).filter(el => el.matches('a')));
    if (!areas.length) return 'missing';
    if (areas.length > 1) return 'ambiguous';
    const area = areas[0];
    if (!inView(area, area.getBoundingClientRect())) return 'area';
    if (request.action === 'expect_visible') {
      if (!area.contains(root) || !inView(root, root.getBoundingClientRect())) return 'element';
      if (!expected) return 'ok';  // A named control, not a text match.
    } else if (request.action !== 'expect_text') return 'ok';
    if (root.contains(area)) root = area;
    if (!area.contains(root) || root.closest(skip)) return 'text';
  }
  const wanted = normalize(expected);
  if (!wanted) return anchor ? 'text' : false;
  const lines = [[]];
  function walk(element) {
    if (element.matches(skip)) { lines.push([]); return; }
    const style = getComputedStyle(element);
    if (style.display === 'none' || style.visibility !== 'visible' ||
        style.opacity === '0' || style.contentVisibility === 'hidden') return;
    const block = !['inline','contents','inline-block'].includes(style.display) ||
      element.matches('br,output,[role=status],[role=alert]');
    if (block) lines.push([]);
    for (const child of element.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) lines[lines.length - 1].push(child);
      else if (child.nodeType === Node.ELEMENT_NODE) walk(child);
    }
    if (block) lines.push([]);
  }
  walk(root);
  let found = false;
  for (const line of lines) {
    const value = normalize(line.map(node => node.data).join(''));
    const result = value.replace(/^(?:查询结果|执行结果|结果|状态|提示|消息|result|status|message)\s*:\s*/i, '');
    const matches = anchor && request.partial ? value.includes(wanted) :
      value === wanted || result === wanted || result.replace(/[。.!！]$/, '') === wanted;
    if (!matches) continue;
    if (!anchor) return true;
    found = true;
    // Check the rendered text itself: a tall section can be visible while its
    // heading is below the fold, even inside a nested overflow container.
    if (line.filter(node => node.data.trim()).every(node => {
      const range = document.createRange();
      range.selectNodeContents(node);
      const rects = Array.from(range.getClientRects()).filter(r => r.width && r.height);
      return rects.length && rects.every(r => inView(node.parentElement, r, true));
    })) return 'ok';
  }
  return anchor ? (found ? 'viewport' : 'text') : false;
}"""

_ANCHOR_ERRORS = {
    "path": "点击后的页面路径与链接指向的路径不一致。",
    "hash": "点击后的页面锚点与链接指向的锚点不一致。",
    "missing": "未找到链接指向的锚点区域。",
    "area": "页面已跳转，但锚点目标区域未进入视口。",
    "text": "锚点目标区域中未找到预期文本。",
    "viewport": "锚点目标区域内的预期文本未进入视口。",
    "element": "预期元素未在锚点目标区域内进入视口。",
}


async def anchor_assertion(page, anchor, step, target, *, automatic):
    """Observe the page after a link click. Do not scroll, refocus or repeat the navigation."""
    end = monotonic() + runner.ASSERT_SECONDS
    root = target if step.action in ("expect_text", "expect_visible") else page.locator("body")
    expected = step.value if step.action == "expect_text" else ""
    if not automatic and step.action == "expect_text":
        # Preserve manual plans' visibility and sensitive-field gate before
        # inspecting a selected element's text.
        await root.wait_for(state="visible")
        await _control(root)
    if automatic and step.action == "expect_visible":
        controls = _controls(page, step.action, step.selector)
        if await _count(controls):
            root = controls
        else:
            expected = step.selector
    args = dict(anchor=anchor, action=step.action, expected=expected, partial=not automatic)
    while True:
        if not await _count(root):
            raise runner._Unavailable("断言所需的目标已失效，无法判定锚点跳转结果。")
        state = await root.evaluate(_RENDERED_TEXT, args)
        if state == "ok":
            return
        if monotonic() >= end:
            if state not in _ANCHOR_ERRORS:
                raise runner._Unavailable("无法唯一确定链接指向的锚点区域。")
            raise runner._AnchorMismatch(_ANCHOR_ERRORS[state])
        await asyncio.sleep(0.1)


def _url_matches(origin, path, actual):
    expected = httpx.URL(origin + path)
    current = httpx.URL(actual)
    return (expected.scheme, expected.host, expected.port, expected.path, expected.fragment) == (
        current.scheme, current.host, current.port, current.path, current.fragment)


async def _assertion(page, origin, step, target):
    action = step["action"]
    end = monotonic() + runner.ASSERT_SECONDS
    while True:
        if action == "expect_url":
            ok = _url_matches(origin, step["path"], page.url)
        else:
            count = await _count(target)
            if action in ("expect_visible", "expect_hidden"):
                # A control may have appeared asynchronously by its accessible
                # name during discovery, without any corresponding text node.
                present = await _count(_controls(page, action, step["selector"]))
                if not present and count:
                    present = await page.locator("body").evaluate(_RENDERED_TEXT, step["selector"])
                ok = bool(present) == (action == "expect_visible")
            elif not count:
                raise runner._Unavailable("断言所需的控件已失效，无法判定结果。")
            elif action == "expect_text":
                ok = await target.evaluate(_RENDERED_TEXT, step["value"])
            else:
                control = await _control(target)
                if action == "expect_value":
                    ok = await control.evaluate("""(field, value) => field.matches('select') ?
                        field.selectedOptions.length === 1 && field.selectedOptions[0].label === value :
                        'value' in field ? field.value === value : field.innerText === value""", step["value"])
                elif action in ("expect_checked", "expect_unchecked"):
                    ok = await control.is_checked() == (action == "expect_checked")
                elif action in ("expect_enabled", "expect_disabled"):
                    ok = await control.is_enabled() == (action == "expect_enabled")
                else:
                    raise runner._Unavailable("无法判定此类断言。")
        # Absence on the first frame is not evidence that an asynchronously
        # rendered warning stayed hidden. Observe the full assertion window.
        if ok and (action != "expect_hidden" or monotonic() >= end):
            return
        if not ok and monotonic() >= end:
            raise AssertionError
        await asyncio.sleep(0.1)


async def _control(target):
    if not await _count(target):
        raise runner._Unavailable("操作目标已发生变化，请核对页面状态。")
    control = await target.element_handle(timeout=800)
    if await control.evaluate(runner._SENSITIVE):
        raise runner._Unavailable("不支持操作敏感字段或文件控件。")
    return control


async def perform(page, origin: str, step: dict, target, *, explored_path="", dialogue=None, writes=False,
                  selected=None):
    """Apply exactly one bounded intent. Only objective assertion mismatches fail."""
    from playwright.async_api import Error
    action = step["action"]
    try:
        if action == "open":
            await page.goto(origin + step["path"], wait_until="domcontentloaded")
        elif action.startswith("expect_"):
            await _assertion(page, origin, step, target)
        else:
            # Offline matching also supports a standalone, networkless document.
            expected = "about:blank" if page.url == "about:blank" else origin
            control = selected or await _control(target)
            await check_origin(control, expected)
            if action == "click":
                if explored_path and not await control.evaluate(r"""(el, [expected, name]) =>
                    el.matches('a[href]:not([download])') && el.href === expected &&
                    el.innerText.trim().replace(/\s+/g, ' ') === name &&
                    (!el.target || el.target === '_self') && !el.closest('[data-nasus-mask]')
                """, [origin + explored_path, step["selector"]]):
                    raise runner._Unavailable("入口链接已变化，未点击未核对的目标。")
                if dialogue and selected is None:
                    from . import cycle_chat_controls, cycle_dynamic
                    kind = cycle_dynamic.click_action(dialogue, step["selector"])
                    if kind != "click":
                        await cycle_chat_controls.verify_click(control, kind, step["selector"])
                destination = await click(control, writes=writes)
                if dialogue and step["selector"] == dialogue.agent_trigger:
                    dialogue.agent_button = control
                return destination
            elif action == "fill":
                await control.fill(step["value"])
            elif action == "select":
                value = step["value"]
                count = await control.evaluate("""(field, label) =>
                    Array.from(field.options).filter(option => option.label === label).length""", value)
                if count != 1:
                    raise runner._Unavailable("未识别到唯一的下拉选项。")
                await control.select_option(label=value)
            elif action in ("check", "uncheck"):
                await control.set_checked(action == "check")
            else:
                raise runner._Unavailable("不支持此类浏览器操作。")
    except Error:
        raise runner._Unavailable("页面发生变化或操作未完成，请核对当前页面。") from None
