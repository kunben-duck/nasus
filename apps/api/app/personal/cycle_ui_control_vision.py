"""On-demand visual disambiguation of pinned controls, never a full-page upload."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw

from . import cycle_environment, cycle_login_ui, cycle_ui_runner as runner, cycle_ui_vision as vision


# Reuse the fail-closed screenshot stylesheet and sentinel. Only the candidate
# outlines and their local, text-free vector icons may be painted back. Reject
# overlays (including pointer-events:none), foreign content and moving controls.
_INSPECT = r"""({targets, limit, excluded}) => {
    const sensitive = """ + runner._SENSITIVE + r""";
    const visible = e => e.checkVisibility({visibilityProperty:true,opacityProperty:true}) &&
        e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0;
    const size = [innerWidth,innerHeight];
    if (window !== top || !innerWidth || !innerHeight || innerWidth*innerHeight>limit ||
        document.body.querySelectorAll('*').length > 3500 || new Set(targets).size !== targets.length ||
        Array.from(document.querySelectorAll('dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true]'))
            .some(visible)) return null;
    const inspect = el => {
        const editor = el.matches('textarea,input,[contenteditable]');
        if (!el.isConnected || el.ownerDocument!==document || !visible(el) || el.closest(excluded) ||
            sensitive(el) || el.shadowRoot || el.matches(':disabled,[readonly],[aria-disabled=true]') ||
            (!editor && !el.matches('button,[role=button]'))) return null;
        const r = el.getBoundingClientRect();
        if (r.left<0 || r.top<0 || r.right>innerWidth || r.bottom>innerHeight ||
            r.width<8 || r.height<8 || r.height>320 || !el.contains(document.elementFromPoint(
            r.x+r.width/2,r.y+r.height/2))) return null;
        const descendants=Array.from(el.querySelectorAll('*'));
        if (descendants.length>48 || descendants.some(e=>e.shadowRoot || !e.matches(
            editor?'p,br,span':'span,svg,g,path,circle,line,polyline,polygon,ellipse,rect'))) return null;
        if (!editor && el.textContent.trim() && !/^[➤➜➔→↑＋+✚➕]$/u.test(el.textContent.trim()))
            return null;
        for (const child of [el,...descendants]) {
            const css = getComputedStyle(child);
            if (css.backgroundImage!=='none' || css.maskImage!=='none' || css.filter!=='none' ||
                css.backdropFilter!=='none' || css.borderImageSource!=='none' ||
                /url\(/i.test([css.fill,css.stroke,css.clipPath,css.markerStart,css.markerMid,css.markerEnd].join(' ')) ||
                ['::before','::after'].some(p=>!['none','normal'].includes(getComputedStyle(child,p).content)))
                return null;
        }
        const path = [];
        for (let e=el; e!==document.documentElement; e=e.parentElement) {
            if (!e?.parentElement || path.length>=48) return null;
            path.unshift(Array.prototype.indexOf.call(e.parentElement.children,e)+1);
        }
        return {path, editor, box:[Math.ceil(r.left),Math.ceil(r.top),Math.floor(r.right),Math.floor(r.bottom)]};
    };
    const areas=targets.map(inspect);
    if (areas.some(a=>!a)) return null;
    for (const e of document.body.querySelectorAll('*')) {
        if (!visible(e)) continue;
        const r=e.getBoundingClientRect();
        if (areas.some(({box:[x,y,u,v]},i)=>!e.contains(targets[i]) && !targets[i].contains(e) &&
            r.left<u && r.top<v && r.right>x && r.bottom>y)) return null;
    }
    let changed=false;
    const observer=new MutationObserver(()=>{ changed=true; });
    observer.observe(document.body,{subtree:true,childList:true,attributes:true,characterData:true});
    return {areas,size, close:()=>observer.disconnect(), valid:()=>!changed &&
        innerWidth===size[0] && innerHeight===size[1] && JSON.stringify(areas)===JSON.stringify(targets.map(inspect))};
}"""


def _sheet(data, size, areas):
    if len(data) > vision._MAX_BYTES:
        return None
    with Image.open(BytesIO(data), formats=["PNG"]) as shot:
        if shot.size != tuple(size) or shot.mode != "RGB" or shot.getpixel((0, 0)) != (18, 207, 164):
            return None
        with Image.new("RGB", (256, 108*len(areas)), "white") as sheet:
            draw = ImageDraw.Draw(sheet)
            for i, area in enumerate(areas):
                with shot.crop(area["box"]) as tile:
                    if area["editor"]:
                        # Never include typed content, even if the site paints
                        # values or placeholders in a nonstandard way.
                        tile.paste("white", (1, 1, tile.width-1, tile.height-1))
                    tile.thumbnail((206, 92), Image.Resampling.LANCZOS)
                    draw.text((8, 108*i+43), str(i+1), fill="black", font_size=18)
                    sheet.paste(tile, (144-tile.width//2, 108*i+54-tile.height//2))
            with BytesIO() as out:
                sheet.save(out, format="PNG")
                return out.getvalue() if out.tell() <= vision._PAIR_LIMIT else None


def tile_digest(png: bytes, index: int) -> bytes:
    """Discard the row number so a chosen tile can be checked in isolation."""
    with Image.open(BytesIO(png), formats=["PNG"]) as image:
        with image.crop((34, 108 * (index - 1), 256, 108 * index)) as tile:
            return sha256(tile.tobytes()).digest()


async def capture(page, scope, targets):
    """Only ephemeral element handles from the current survey can enter."""
    from playwright.async_api import Error

    if not 1 <= len(targets) <= 8 or not scope.allow_writes:
        return None
    async with scope.capture_lock:
        guard = None
        try:
            async with asyncio.timeout(2.5):
                epoch, route = getattr(scope, "auth_epoch", None), page.url

                async def allowed():
                    scope.check()
                    return (scope.page is page and scope.on_target(page.url) and len(page.frames) == 1
                            and not await cycle_login_ui.is_login(page, str(scope.url))
                            and epoch == getattr(scope, "auth_epoch", None) and page.url == route)

                if not await allowed():
                    return None
                exclude = (cycle_environment._MESSAGES + ',[inert],[aria-hidden=true],[data-nasus-mask],'
                           'a[href],[role=log],[role=alert],[aria-live],iframe,pre,code')
                guard = await page.evaluate_handle(_INSPECT, dict(targets=targets, limit=vision._MAX_PIXELS,
                                                                  excluded=exclude))
                view = await guard.evaluate("g => g && ({areas:g.areas,size:g.size})")
                if not view or len(view["areas"]) != len(targets):
                    return None
                style = vision._HIDE
                for item in view["areas"]:
                    path = "html:root" + "".join(f" > :nth-child({int(i)})" for i in item["path"])
                    if not item["editor"]:
                        path += ", " + path + " *"
                    style += path + "{visibility:visible!important;content:normal!important;"
                    style += "-webkit-text-fill-color:" + ("transparent" if item["editor"] else "currentColor") + "!important;}"
                raw = await page.screenshot(type="png", scale="css", caret="initial", style=style, timeout=1000)
                if not await allowed() or not await guard.evaluate("g=>g.valid()"):
                    return None
                return _sheet(raw, view["size"], view["areas"])
        except (TimeoutError, Error, OSError, ValueError, OverflowError, Image.DecompressionBombError):
            return None
        finally:
            if guard is not None:
                with suppress(Error):
                    await guard.evaluate("g=>g?.close()")
                    await guard.dispose()
