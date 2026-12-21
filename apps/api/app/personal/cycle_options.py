"""Operate a single custom ARIA combobox without reading or logging unrelated options."""
from __future__ import annotations

import asyncio

import httpx

from . import cycle_ui_runner as runner


# Link by an unambiguous id, never by screen position or by searching the page
# for a value. The option text and target id stay in the browser.
_OPTION = r"""(field, {phase, expected}) => {
  const forbidden = '[hidden],[inert],[aria-hidden=true],[aria-disabled=true],[data-nasus-mask],' +
    'a,[href],[download],[target],[formaction],[formtarget],:disabled,[contenteditable=true]';
  const interactive = 'button,input,textarea,select,[role=button],[role=link],a,iframe';
  const visible = el => !!el && !el.closest(forbidden) &&
    el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true, contentVisibilityAuto:true}) &&
    el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0;
  const association = el => (el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '').trim();
  const id = association(field);
  if (!id || id.length > 128 || /\s/.test(id) || !field.isConnected || !visible(field) ||
      !field.matches('[role=combobox]') || field.matches('[type=submit],[type=reset],[type=file],[type=password]') ||
      (field.matches('button') && field.type === 'submit' && field.form) ||
      field.closest('a,[role=link]') || field.querySelector(interactive) ||
      (field.hasAttribute('aria-owns') && field.getAttribute('aria-owns').trim() !== id)) return null;
  const owners = Array.from(document.querySelectorAll('[role=combobox]')).filter(el => association(el) === id);
  const lists = document.querySelectorAll('#' + CSS.escape(id));
  if (owners.length !== 1 || lists.length > 1) return null;
  const list = lists[0];
  if (list && !list.matches('[role=listbox]:not([aria-multiselectable=true])')) return null;
  const shown = visible(list);
  if (phase === 'open') return shown || field.getAttribute('aria-expanded') === 'true' ? 'open' : 'closed';
  const equal = value => typeof value === 'string' && value.trim() === expected.trim();
  if (phase === 'confirm' && (equal(field.value) || equal(field.innerText))) return true;
  if (!shown) return null;
  const options = Array.from(list.querySelectorAll('[role=option]'));
  if (options.length > 400) return null;
  const found = options.filter(item => item.closest('[role=listbox]') === list &&
    item.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) && equal(item.innerText));
  if (found.length !== 1) return null;
  const item = found[0];
  if (!visible(item) || item.closest(interactive) || item.querySelector(interactive) ||
      (item.hasAttribute('aria-label') && !equal(item.getAttribute('aria-label')))) return null;
  if (phase === 'confirm') return item.getAttribute('aria-selected') === 'true';
  return item;
}"""


async def choose_option(page, target, value: str, scope):
    """Open once, wait for the linked list, and dispatch at most one selection."""
    from playwright.async_api import Error

    async def guard():
        scope.check()
        await scope.check_page(page)
        if not scope.permitted(httpx.URL(page.url)):
            raise runner._Unavailable("组合框操作已离开授权页面。")

    try:
        async with asyncio.timeout(runner.ACTION_SECONDS):
            await guard()
            field = await target.element_handle(timeout=800)
            try:
                if not value.strip() or await field.evaluate(runner._SENSITIVE):
                    raise runner._Unavailable("组合框字段或选项无效。")
                state = await field.evaluate(_OPTION, dict(phase="open", expected=value))
                if not state:
                    raise runner._Unavailable("无法确认组合框与选项列表的唯一关联。")
                if state == "closed":
                    await field.click()
                while True:
                    await guard()
                    handle = await field.evaluate_handle(_OPTION, dict(phase="match", expected=value))
                    try:
                        if option := handle.as_element():
                            scope.check()
                            await option.click()
                            break
                    finally:
                        await handle.dispose()
                    await asyncio.sleep(.12)
                while True:
                    await guard()
                    if await field.evaluate(_OPTION, dict(phase="confirm", expected=value)):
                        return
                    await asyncio.sleep(.12)
            finally:
                await field.dispose()
    except (Error, TimeoutError, httpx.InvalidURL):
        raise runner._Unavailable("无法确认组合框的唯一选项或选择结果，未重复操作。") from None
