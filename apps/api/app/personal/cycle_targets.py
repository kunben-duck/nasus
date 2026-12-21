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


# Compare rendered lines, not raw HTML, form values, hidden templates or
# arbitrary substrings. Inline markup must not turn “不<b>可配送</b>” into a pass.
# Only a boolean leaves the browser. Test text is passed as a value argument.
_RENDERED_TEXT = r"""(root, expected) => {
  const normalize = s => s.normalize('NFKC').replace(/\s+/g, ' ').trim();
  const wanted = normalize(expected);
  if (!wanted) return false;
  const fragments = [];
  const skip = 'script,style,noscript,template,input,textarea,select,option,button,label,' +
    '[contenteditable],[role=textbox],[role=button],[data-nasus-mask],iframe';
  function walk(element) {
    if (element.matches(skip)) { fragments.push('\n'); return; }
    const style = getComputedStyle(element);
    if (style.display === 'none' || style.visibility !== 'visible' ||
        style.opacity === '0' || style.contentVisibility === 'hidden') return;
    const block = !['inline','contents','inline-block'].includes(style.display) ||
      element.matches('br,output,[role=status],[role=alert]');
    if (block) fragments.push('\n');
    for (const child of element.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) fragments.push(child.data.replace(/\s+/g, ' '));
      else if (child.nodeType === Node.ELEMENT_NODE) walk(child);
    }
    if (block) fragments.push('\n');
  }
  walk(root);
  return fragments.join('').split('\n').some(line => {
    const value = normalize(line);
    const result = value.replace(/^(?:查询结果|执行结果|结果|状态|提示|消息|result|status|message)\s*:\s*/i, '');
    return value === wanted || result === wanted || result.replace(/[。.!！]$/, '') === wanted;
  });
}"""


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
                        field.matches('[role=combobox]') ?
                            ('value' in field && field.value === value) || field.innerText.trim() === value :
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


async def perform(page, origin: str, step: dict, target):
    """Apply exactly one bounded intent. Only objective assertion mismatches fail."""
    from playwright.async_api import Error
    action = step["action"]
    try:
        if action == "open":
            await page.goto(origin + step["path"], wait_until="domcontentloaded")
        elif action.startswith("expect_"):
            await _assertion(page, origin, step, target)
        else:
            control = await _control(target)
            if action == "click":
                await control.click()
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
