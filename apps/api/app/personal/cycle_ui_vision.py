"""Ephemeral visual evidence for a chat transition, independent of raw browser replay.

The browser screenshot never leaves capture(). The optional model image is drawn
on a blank canvas from four coarse regions and local comparison flags.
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


@dataclass(frozen=True, slots=True, repr=False)
class Frame:
    """Internal measurements, never a persisted or serialized observation."""
    size: tuple[int, int]
    regions: tuple
    title: bytes = field(repr=False)
    body: bytes = field(repr=False)


def _measure(data, geometry):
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

    return Frame(size, tuple(map(coarse, geometry["regions"])), fingerprint, body)


async def capture(page, scope) -> Frame | None:
    """Observe only the approved main document. Fail closed on navigation or login."""
    from playwright.async_api import Error

    async def allowed():
        scope.check()
        return (scope.page is page and scope.on_target(page.url) and
                not await cycle_login_ui.is_login(page, str(scope.url)))

    try:
        async with asyncio.timeout(2.5):
            if not await allowed():
                return None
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
                if (not await allowed() or not await doc.evaluate("d => d === document") or
                        geometry != await page.evaluate(_GEOMETRY, args)):
                    return None
                return _measure(data, geometry)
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
