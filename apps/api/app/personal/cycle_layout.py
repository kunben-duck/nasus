"""Local, viewport-bound layout reasoning. Only an approved region key enters the page."""
from __future__ import annotations

from io import BytesIO
import re

from PIL import Image

from . import cycle_ui_runner as runner


def split_selector(selector: str) -> tuple[str, str, str]:
    """Resolve literal row and region names, never CSS or an inferred row index."""
    selector = selector.strip()
    for key, delimiter in (("row", r"行(?:中|内)?的"), ("area", r"(?:中|内)的"), ("either", r"/")):
        match = re.fullmatch(r"([^/]+?)" + delimiter + r"([^/]+)", selector)
        if match:
            scope, label = (item.strip() for item in match.groups())
            if not scope or not label or len(scope) > 64:
                raise runner._Unavailable("请指明一个可见区域及其中的控件名称。")
            return key, scope, label
    return "", "", selector


def visual_reason(control) -> str:
    """Describe the evidence without including cell contents or form values."""
    facts = {"row": "核对了指定表格行", "area": "核对了指定表单区域", "dialog": "已限定在当前弹窗"}
    matches = [facts[control.region]] if control.region in facts else []
    if control.visual:
        matches.append("根据相邻标签、可见位置和局部像素对比度确认字段")
    if control.role == "combobox":
        matches.append("已识别关联列表的组合框")
    return "，".join(matches)


def _contrast(png: bytes, size: tuple[int, int]) -> bool:
    """A few stray pixels or uniform background do not constitute a rendered label."""
    with Image.open(BytesIO(png)) as image:
        if image.size != size:
            return False
        pixels = image.convert("L").histogram()
    threshold = max(4, size[0] * size[1] // 100)

    def boundary(histogram):
        total = 0
        for level, count in enumerate(histogram):
            total += count
            if total >= threshold:
                return level
        return 255

    return 255 - boundary(pixels[::-1]) - boundary(pixels) >= 30


async def verify_label(page, clip: tuple[int, ...]):
    """Inspect only the tight text crop in memory. Never store or send these pixels."""
    from playwright.async_api import Error

    try:
        x, y, width, height = clip
        if x >= 0 and y >= 0 and 4 <= width <= 320 and 6 <= height <= 64:
            png = await page.screenshot(
                type="png", scale="css", timeout=1000, caret="hide",
                clip=dict(x=x, y=y, width=width, height=height), mask=[page.locator(runner._MASK)])
            if _contrast(png, (width, height)):
                return
    except (Error, OSError, ValueError, OverflowError):
        pass
    raise runner._Unavailable("未能从局部画面确认标签清晰可见，停止匹配该字段。")


# Fixed code embedded in the observer for both perception and last-moment binding.
# No row text, region titles, placeholders or selected values are returned here.
REGIONS = r"""
  const dialogs = 'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]';
  const rows = 'tr,[role=row]';
  const areas = 'fieldset,form,section,[role=group],[role=region],[role=form],' + dialogs;
  const leafDialogs = Array.from(document.querySelectorAll(dialogs)).filter(visible)
    .filter(el => !Array.from(el.querySelectorAll(dialogs)).some(visible));
  if (leafDialogs.length > 1) return null;
  const layer = leafDialogs[0] || document;
  const inside = el => layer.contains(el);
  const labelOf = el => (el.getAttribute('aria-labelledby') || '').split(/\s+/).slice(0,4)
    .map(id => document.getElementById(id)).filter(el => el && inside(el)).map(text).join(' ');
  const [type, key, name] = request;
  const same = value => clean(value) === clean(key);
  function matchesRow(el) {
    // Only whole cells may identify a record. Never infer a row from a partial number.
    return Array.from(el.querySelectorAll('td,th,[role=cell],[role=gridcell],[role=rowheader]'))
      .some(cell => cell.closest(rows) === el && !cell.querySelector(selector) && same(text(cell)));
  }
  function matchesArea(el) {
    const title = el.querySelector(':scope > :is(legend,h1,h2,h3,h4,[role=heading])');
    return [el.getAttribute('aria-label'), labelOf(el), text(title)].some(same);
  }
  let root = layer, region = leafDialogs.length ? 'dialog' : '';
  if (type) {
    const possible = layer.querySelectorAll(rows + ',' + areas);
    if (possible.length > 800) return null;
    const options = Array.from(possible);
    if (layer !== document) options.push(layer);
    const found = options.filter(el => visible(el) && (el.matches(rows)
      ? type !== 'area' && matchesRow(el) : type !== 'row' && matchesArea(el)));
    if (!pick && !found.length) return {width,height,headings:[],controls:[]};
    if (found.length !== 1) return null;
    root = found[0];
    region = root.matches(rows) ? 'row' : 'area';
  }

  // Point hit testing excludes covered controls and labels. It never dispatches a click.
  function onTop(el) {
    const r = el.getBoundingClientRect();
    const x = (Math.max(0,r.left) + Math.min(width,r.right)) / 2;
    const y = (Math.max(0,r.top) + Math.min(height,r.bottom)) / 2;
    return el.contains(document.elementFromPoint(x,y));
  }
  function nearby(el) {
    // Limit geometry to a single-field group. A closer match never wins over
    // another plausible label, and no free-standing body text becomes a name.
    if (!name || el.hasAttribute('aria-labelledby') || el.closest('label')) return '';
    const field = el.getBoundingClientRect();
    const tags = 'span,label:not([for]),dt,strong,b';
    const normalize = s => clean(s).replace(/[\s:*＊]/g,'');
    let parent = el.parentElement;
    for (let i = 0; i < 2 && parent && root.contains(parent); i++, parent = parent.parentElement) {
      if (parent.matches('body,html,main,table,tr,[role=row]')) break;
      if (parent.querySelectorAll(selector).length !== 1) return '';
      const candidates = parent.querySelectorAll(tags);
      if (candidates.length > 32) return '';
      const valid = [];
      for (const other of candidates) {
        if (!visible(other) || other.children.length || other.closest(selector) ||
            other.closest('label[for],[role=option],[role=listbox],output,[role=status],[role=alert]') ||
            !onTop(other)) continue;
        const r = other.getBoundingClientRect();
        const left = field.left - r.right, above = field.top - r.bottom;
        const horizontal = Math.min(r.right,field.right) - Math.max(r.left,field.left);
        const vertical = Math.min(r.bottom,field.bottom) - Math.max(r.top,field.top);
        if ((left >= -1 && left <= 64 && vertical >= Math.min(r.height,field.height)*.5) ||
            (above >= -1 && above <= 24 && horizontal >= Math.min(r.width,field.width)*.5)) {
          const label = clean(text(other));
          if (label) valid.push({label, other});
        }
      }
      if (valid.length) {
        if (valid.length !== 1 || normalize(valid[0].label) !== normalize(name)) return '';
        const range = document.createRange();
        range.selectNodeContents(valid[0].other);
        const r = range.getBoundingClientRect();
        if (r.left < 0 || r.top < 0 || r.right > width || r.bottom > height) return '';
        const x = Math.ceil(r.left), y = Math.ceil(r.top);
        return {label: valid[0].label, clip:[x, y, Math.floor(r.right)-x, Math.floor(r.bottom)-y]};
      }
    }
    return '';
  }

  function related(el, attr) {
    const id = (el.getAttribute(attr) || '').trim();
    if (!id || /\s/.test(id) || id.length > 128) return null;
    const matches = document.querySelectorAll('#' + CSS.escape(id));
    return matches.length === 1 ? matches[0] : null;
  }
  function disclosure(el, kind, expanded) {
    if (el.form || el.closest('a,[href],[target],[formaction],[formtarget],[download],[role=link],form') ||
        el.querySelector('a,[href],[target],[formaction],[formtarget],[download],[role=link]')) return false;
    if (kind === 'summary') return el.parentElement?.matches('details:not([open])') === true &&
      el.parentElement.querySelector(':scope > summary') === el;
    const panel = related(el, 'aria-controls');
    if (!panel || !inside(panel) || panel === el || panel.contains(el) ||
        !panel.matches('[hidden],[aria-hidden=true]') && panel.checkVisibility({checkVisibilityCSS:true})) return false;
    if (kind === 'tab') return panel.matches('[role=tabpanel]') && el.getAttribute('aria-selected') === 'false';
    return kind === 'button' && expanded === false && el.matches('[aria-expanded=false]') &&
      !el.matches('[type=submit],[aria-haspopup]') &&
      !panel.matches('dialog,[role=dialog],[role=menu],[role=listbox],[role=alertdialog]');
  }
"""
