"""Ephemeral visual evidence for a chat transition, independent of raw browser replay.

Raw screenshots never leave capture(). The default model image is schematic.
Separately authorized screenshots contain only inspected chat controls.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw

from . import (cycle_chat_controls as chat, cycle_dynamic, cycle_environment,
               cycle_login_ui, cycle_ui_runner as runner)


_MAX_PIXELS = 4_194_304
_MAX_BYTES = 6 * 1024 * 1024
_TILE = (384, 216)
_PAIR_LIMIT = 256 * 1024
_PRIVATE = cycle_environment._SURFACE_EXCLUDE
_MASK = (runner._MASK + ',' + _PRIVATE + ',' + cycle_environment._MESSAGES +
         ',[role=log],[aria-live],video,canvas,button,[role=button]')
_GEOMETRY = r"""({fields, headings, messages, exclude, limit}) => {
    const w = window.innerWidth, h = window.innerHeight;
    if (!w || !h || w*h > limit || window !== window.top) return null;
    const sensitive = """ + runner._SENSITIVE + r""";
    function box(el) {
        if (el.closest(exclude) || !el.checkVisibility({opacityProperty:true, visibilityProperty:true}))
            return null;
        const r = el.getBoundingClientRect();
        const x = Math.max(0, Math.floor(r.left)), y = Math.max(0, Math.floor(r.top));
        const u = Math.min(w, Math.ceil(r.right)), v = Math.min(h, Math.ceil(r.bottom));
        return x < u && y < v ? [x,y,u,v] : null;
    }
    const unique = (selector, usable = () => true) => {
        const nodes = document.querySelectorAll(selector);
        if (nodes.length > 512) return null;
        const boxes = Array.from(nodes).filter(usable).map(box).filter(Boolean);
        return boxes.length === 1 ? boxes[0] : null;
    };
    const main = unique('main,[role=main]') || [0,0,w,h];
    const title = unique(headings) || unique('main h1,[role=main] h1,h1,[role=heading][aria-level="1"]');
    const editor = unique(fields, el => !sensitive(el) && !el.closest('[aria-disabled=true],[aria-readonly=true]')
        && !el.matches(':disabled,[readonly]'));
    const rows = Array.from(document.querySelectorAll(messages)).slice(-64).map(box).filter(Boolean);
    const history = rows.length ? rows.reduce(([x,y,u,v],[a,b,c,d]) =>
        [Math.min(x,a), Math.min(y,b), Math.max(u,c), Math.max(v,d)]) : null;
    return {size:[w,h], regions:[main,title,history,editor]};
}"""


# For real pixels, deny the entire viewport. Only an empty composer and a
# small number of plain controls with fixed captions can be painted back.
# Keep references in the page. Only geometry and integer DOM paths cross out.
_CONTROLS = r"""(editor, {exclude, fields}) => {
    const sensitive = """ + runner._SENSITIVE + r""";
    const visible = el => el.checkVisibility({opacityProperty:true, visibilityProperty:true})
        && el.getClientRects().length;
    const buttons = document.querySelectorAll('button,[role=button],[data-testid=agent-trigger]');
    if (window !== window.top || editor.ownerDocument !== document || buttons.length > 128 ||
        Array.from(document.querySelectorAll(fields)).filter(visible).length !== 1 ||
        Array.from(document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]'))
            .some(visible)) return null;
    const labels = new Set(['新建对话','新建会话','新对话','新会话','新聊天','新建聊天','发送','发送消息',
        '发送问题','智能体','选择助手','agent','send','send message','new chat','new conversation']);
    const icon = el => (el.textContent === '+' && el.matches('[data-testid=new-chat],[data-testid=new-conversation]'))
        || (el.textContent === '➤' && el.title === '发送')
        || (el.textContent === '🤖' && el.matches('[data-testid=agent-trigger]'));
    function inspect(el) {
        if (!el.isConnected || !visible(el) || el.closest(exclude) || sensitive(el) || el.shadowRoot ||
            el.namespaceURI !== 'http://www.w3.org/1999/xhtml' || el.childElementCount ||
            el.matches(':disabled,[aria-disabled=true],[readonly],[aria-readonly=true]')) return null;
        if (el === editor) {
            if ((el.value ?? el.textContent) !== '') return null;
        } else if (!labels.has(el.textContent.toLowerCase()) && !icon(el)) return null;
        // Never rely on a stylesheet overriding a custom paint source.
        const css = getComputedStyle(el);
        if (css.backgroundImage !== 'none' || css.maskImage !== 'none' || css.borderImageSource !== 'none' ||
            css.filter !== 'none' || css.backdropFilter !== 'none' || css.transform !== 'none' ||
            ['::before','::after'].some(p => !['none','normal'].includes(getComputedStyle(el,p).content)))
            return null;
        const r = el.getBoundingClientRect();
        if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight ||
            r.width < 8 || r.height < 8 || r.height > (el === editor ? 320 : 90) ||
            (el !== editor && r.width > 320)) return null;
        const hit = document.elementFromPoint(r.left+r.width/2, r.top+r.height/2);
        if (hit !== el) return null;
        const path = [];
        for (let p = el; p !== document.documentElement; p = p.parentElement) {
            if (!p?.parentElement || path.length >= 48) return null;
            path.unshift(Array.prototype.indexOf.call(p.parentElement.children, p)+1);
        }
        return [path, [Math.ceil(r.left), Math.ceil(r.top), Math.floor(r.right), Math.floor(r.bottom)]];
    }
    const targets = [editor, ...Array.from(buttons).filter(el => inspect(el))];
    if (targets.length < 2 || targets.length > 9) return null;
    const areas = targets.map(inspect);
    if (!areas[0]) return null;
    // Hit testing alone misses transparent overlays with pointer-events:none.
    // Reject foreign content intersecting any crop, even along its edges.
    const nodes = document.body.querySelectorAll('*');
    if (nodes.length > 3000) return null;
    for (const el of nodes) {
        if (!visible(el)) continue;
        const r = el.getBoundingClientRect();
        if (areas.some(([, [x,y,u,v]], i) => !el.contains(targets[i]) &&
            r.left < u && r.top < v && r.right > x && r.bottom > y)) return null;
    }
    let changed = false;
    const guard = new MutationObserver(records => {
        // Playwright adds and removes its temporary style under <html>.
        if (records.some(r => r.target !== document.documentElement ||
            [...r.addedNodes, ...r.removedNodes].some(el => el.tagName !== 'STYLE'))) changed = true;
    });
    guard.observe(document.documentElement, {childList:true});
    guard.observe(document.body, {subtree:true, childList:true, characterData:true, attributes:true});
    return {areas, close: () => guard.disconnect(), valid: () =>
        !changed && JSON.stringify(areas) === JSON.stringify(targets.map(inspect))};
}"""

# Playwright applies this temporary stylesheet during the screenshot only.
# Check its sentinel before reading any crops. Never include page-provided CSS,
# strings, paths or selectors in the stylesheet.
_HIDE = """
html:root, html:root * {
    visibility:hidden !important; background-image:none !important; mask-image:none !important;
    border-image-source:none !important; -webkit-box-reflect:none !important;
    box-shadow:none !important; text-shadow:none !important; filter:none !important;
    backdrop-filter:none !important; mix-blend-mode:normal !important; caret-color:transparent !important;
    -webkit-text-fill-color:transparent !important;
}
html:root *::before, html:root *::after, html:root *::placeholder, html:root *::marker {
    visibility:hidden !important; opacity:0 !important; color:transparent !important;
}
html:root::before {
    content:"" !important; position:fixed !important; top:0 !important; left:0 !important;
    width:2px !important; height:2px !important; z-index:2147483647 !important;
    visibility:visible !important; background:#12cfa4 !important;
}
"""


@dataclass(frozen=True, slots=True, repr=False)
class Frame:
    """Internal measurements, never a persisted or serialized observation."""
    size: tuple[int, int]
    regions: tuple
    title: bytes = field(repr=False)
    body: bytes = field(repr=False)
    pixels: bytes | None = field(default=None, repr=False, compare=False)


def _measure(data, geometry, pixels=None):
    size = tuple(geometry["size"])
    if not data or len(data) > _MAX_BYTES or size[0] * size[1] > _MAX_PIXELS:
        return None
    main, title, _, _ = geometry["regions"]
    with Image.open(BytesIO(data), formats=["PNG"]) as shot:
        if shot.size != size:
            return None
        fingerprint = b""
        if title:
            # Keep only a comparison digest. A short title change is significant
            # even when the glyphs occupy a tiny fraction of a large viewport.
            with shot.crop(title) as heading:
                fingerprint = sha256(heading.tobytes()).digest()
            shot.paste("#ffffff", tuple(title))
        with shot.crop(main) as surface:
            body = surface.convert("RGB").resize((32, 20), Image.Resampling.BOX).tobytes()

    def coarse(region):
        if not region:
            return None
        x, y, u, v = region
        w, h = size
        return (x*16//w, y*12//h, (u*16+w-1)//w, (v*12+h-1)//h)

    return Frame(size, tuple(map(coarse, geometry["regions"])), fingerprint, body, pixels)


def _tile(data, size, areas):
    """Crop first, then resample. No surrounding pixels or PNG metadata survive."""
    if not data or len(data) > _MAX_BYTES:
        return None
    with Image.open(BytesIO(data), formats=["PNG"]) as shot, Image.new("RGB", size, "white") as tile:
        if shot.size != size or shot.mode != "RGB" or shot.getpixel((0, 0)) != (18, 207, 164):
            return None
        for index, (_, box) in enumerate(areas):
            with shot.crop(box) as control:
                if not index:
                    # Keep only the editor outline, even if the app restyles
                    # placeholders or implements native text decorations.
                    control.paste("white", (1, 1, control.width-1, control.height-1))
                tile.paste(control, tuple(box))
        bounds = list(zip(*(box for _, box in areas)))
        with tile.crop((min(bounds[0]), min(bounds[1]), max(bounds[2]), max(bounds[3]))) as crop:
            crop.thumbnail(_TILE, Image.Resampling.LANCZOS)
            with Image.new("RGB", _TILE, "white") as out:
                out.paste(crop, ((_TILE[0]-crop.width)//2, (_TILE[1]-crop.height)//2))
                return out.tobytes()


async def _pixels(page, geometry):
    """Failure to establish the allowlist only disables the real-pixel pair."""
    from playwright.async_api import Error

    if not geometry["regions"][3] or len(page.frames) != 1:
        return None
    editor = await chat.composer(page, None, "")
    if await editor.count() != 1:
        return None
    exclude = (_PRIVATE + ',' + cycle_environment._MESSAGES + ',' + cycle_dynamic._TITLE +
               ',[role=log],[aria-live],[role=heading],h1,h2,h3,h4,h5,h6,[aria-label="会话标题"],'
               '[aria-label="对话标题"],[data-message-id],[data-message-role],a[href],pre,code,'
               'iframe,svg,canvas,video,picture,object,embed')
    guard = await editor.evaluate_handle(_CONTROLS, dict(exclude=exclude, fields=chat._FIELD), timeout=350)
    try:
        areas = await guard.evaluate("g => g?.areas")
        if not areas:
            return None
        style = _HIDE
        for index, (path, _) in enumerate(areas):
            selector = "html:root" + "".join(f" > :nth-child({int(i)})" for i in path)
            fill = "currentColor" if index else "transparent"
            style += (selector + "{visibility:visible!important; content:normal!important;"
                      "-webkit-text-fill-color:" + fill + "!important;}")
        data = await page.screenshot(type="png", scale="css", caret="initial", style=style, timeout=900)
        if len(page.frames) != 1 or not await guard.evaluate("g => g.valid()"):
            return None
        return _tile(data, tuple(geometry["size"]), areas)
    finally:
        with suppress(Error):
            await guard.evaluate("g => g?.close()")
            await guard.dispose()


async def capture(page, scope, *, pixels=False) -> Frame | None:
    """Observe only the approved main document. Fail closed on navigation or login."""
    from playwright.async_api import Error

    epoch = getattr(scope, "auth_epoch", None)

    async def allowed():
        scope.check()
        return (scope.page is page and scope.on_target(page.url) and
                not await cycle_login_ui.is_login(page, str(scope.url)) and
                epoch == getattr(scope, "auth_epoch", None))

    try:
        async with asyncio.timeout(2.5):
            if not await allowed():
                return None
            route = page.url
            doc = await page.evaluate_handle("document")
            try:
                args = dict(fields=chat._FIELD, headings=cycle_dynamic._TITLE +
                            ',[aria-label="会话标题"],[aria-label="对话标题"]',
                            messages=cycle_environment._SURFACE_MESSAGES, exclude=_PRIVATE, limit=_MAX_PIXELS)
                geometry = await page.evaluate(_GEOMETRY, args)
                if not geometry or not await allowed():
                    return None
                data = await page.screenshot(type="png", scale="css", caret="hide", timeout=1200,
                                             mask=[page.locator(_MASK)], mask_color="#64748b")
                tile = None
                if (pixels is True and route == page.url and await allowed()
                        and await doc.evaluate("d => d === document")):
                    with suppress(TimeoutError, Error, OSError, ValueError, OverflowError,
                                  Image.DecompressionBombError):
                        async with asyncio.timeout(1):
                            tile = await _pixels(page, geometry)
                if (route != page.url or not await allowed() or not await doc.evaluate("d => d === document") or
                        geometry != await page.evaluate(_GEOMETRY, args)):
                    return None
                return _measure(data, geometry, tile)
            finally:
                with suppress(Error):
                    await doc.dispose()
    except (TimeoutError, Error, OSError, ValueError, OverflowError, Image.DecompressionBombError):
        return None


def compare(before: Frame | None, after: Frame | None) -> dict[str, bool]:
    """Changes alone never establish a fresh session or grant a write."""
    available = bool(before and after and before.size == after.size)
    title = available and before.title != after.title
    # Ignore tiny raster variations. The editor and message contents were masked.
    body = available and any(abs(a-b) >= 8 for a, b in zip(before.body, after.body))
    layout = available and before.regions != after.regions
    return dict(available=available, changed=title or body or layout, title_changed=title,
                body_changed=body, editor_visible=bool(after and after.regions[3]), layout_changed=layout)


def pair(before: Frame | None, after: Frame | None) -> bytes | None:
    """Render before (left) and after (right) from a fixed palette, no source pixels."""
    evidence = compare(before, after)
    if not evidence["available"]:
        return None
    colors = ("#93c5fd", "#1d4ed8", "#64748b", "#15803d")
    with Image.new("RGB", (544, 216), "white") as canvas, BytesIO() as output:
        pen = ImageDraw.Draw(canvas)
        for side, frame in enumerate((before, after)):
            offset = 8 + side*272
            for index, region in enumerate(frame.regions):
                if region is None:
                    continue
                x, y, u, v = region
                rect = offset+x*16, 12+y*16, offset+u*16-1, 12+v*16-1
                pen.rectangle(rect, outline=colors[index], width=3)
                if side and ((index == 0 and evidence["body_changed"]) or
                             (index == 1 and evidence["title_changed"])):
                    pen.line((rect[0], rect[1]-3, rect[2], rect[1]-3), fill="#ea580c", width=3)
        canvas.save(output, format="PNG")
        return output.getvalue()


def screenshot_pair(before: Frame | None, after: Frame | None) -> bytes | None:
    """Only two separately captured, sanitized tiles can form a screenshot pair."""
    if not before or not after or before.size != after.size or not before.pixels or not after.pixels:
        return None
    width, height = _TILE
    with Image.new("RGB", (2*width+8, height), "#e2e8f0") as canvas, BytesIO() as output:
        for x, frame in ((0, before), (width+8, after)):
            with Image.frombytes("RGB", _TILE, frame.pixels) as tile:
                canvas.paste(tile, (x, 0))
        canvas.save(output, format="PNG")
        return output.getvalue() if output.tell() <= _PAIR_LIMIT else None
