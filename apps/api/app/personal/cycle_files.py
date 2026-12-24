"""Synthetic browser fixtures. A case can name a file, never read a local path."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from email.message import Message
from io import BytesIO
import re
import unicodedata

import httpx

_TYPES = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "csv": "text/csv",
    "txt": "text/plain",
    "png": "image/png",
}
_EXPORTS = {"pdf", "zip", "jpeg", "jpg", "xls", "json"}
_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9]|LPT[0-9])", re.I)


def upload_media_type(content_type):
    """The page may upload the generated File directly or wrap it in FormData."""
    media = content_type.partition(";")[0].strip().lower()
    return media in _TYPES.values() or media in {"application/octet-stream", "multipart/form-data"}


def validate_name(name: str, *, download=False) -> str:
    """Accept portable basenames only, including Chinese and multi-dot names."""
    if not isinstance(name, str):
        raise ValueError("请提供文件名。")
    normalized = unicodedata.normalize("NFKC", name)
    if (len(name) > 128 or normalized != normalized.strip() or normalized.startswith(".")
            or re.search(r'[<>:"/\\|?*]', normalized)
            or any(unicodedata.category(c).startswith("C") for c in normalized)
            or _DEVICE.fullmatch(normalized.partition(".")[0].rstrip())):
        raise ValueError("仅支持普通文件名，请去掉路径、保留设备名和特殊字符。")
    base, _, ext = name.rpartition(".")
    if not base.strip() or not (ext.lower() in _TYPES or download and ext.lower() in _EXPORTS):
        raise ValueError("此文件类型不支持自动验证。" if download else
                         "仅可生成 xlsx、docx、csv、txt 和 png 测试文件。")
    return name


def generate(name: str) -> dict:
    """Playwright FilePayload. Do not consult the filesystem, even if a matching file exists."""
    name = validate_name(name)
    ext = name.rpartition(".")[2].lower()
    stream = BytesIO()
    if ext == "xlsx":
        from openpyxl import Workbook

        workbook = Workbook()
        workbook.active.append(["项目", "金额"])
        workbook.active.append(["nasus 测试数据", 120])
        workbook.save(stream)
        workbook.close()
    elif ext == "docx":
        from docx import Document

        document = Document()
        document.add_paragraph("nasus 测试数据")
        document.save(stream)
    elif ext == "png":
        from PIL import Image

        with Image.new("RGB", (64, 64), "#4678cc") as image:
            image.save(stream, format="PNG")
    elif ext == "csv":
        stream.write("项目,金额\r\nnasus 测试数据,120\r\n".encode("utf-8-sig"))
    else:
        stream.write("nasus 测试数据\n".encode())
    return {"name": name, "mimeType": _TYPES[ext], "buffer": stream.getvalue()}


async def download(page, control, scope):
    """Verify a single export without enabling disk downloads, including in the login tab."""
    from playwright.async_api import Error
    from . import cycle_ui_runner as runner

    # For an Agent-initiated direct download, verify one same-origin fetch
    # with redirects disabled and retain only metadata.
    # Do not click the link as well. Never copy response bytes to the report.
    link = await control.evaluate("""el => {
        const a = el.closest('a[href]');
        if (!a) return null;
        if (a.origin !== location.origin || a.username || a.password ||
            (a.target && a.target !== '_self')) return {blocked:true};
        return {direct:a.hasAttribute('download') && a.protocol !== 'blob:'};
    }""")
    if link and link.get("blocked"):
        raise runner._Unavailable("导出链接超出授权页面或要求新窗口，已停止下载。")
    if link and link["direct"]:
        result = await control.evaluate("""async el => {
            const a = el.closest('a[download][href]');
            if (!a || a.origin !== location.origin || !/^https?:$/.test(a.protocol)) return null;
            const url = new URL(a.href), name = a.download || decodeURIComponent(url.pathname.split('/').pop());
            const response = await fetch(url, {redirect:'error', mode:'same-origin'});
            if (!response.ok || /^text\\/html/i.test(response.headers.get('content-type') || '')) return null;
            return [name, (await response.arrayBuffer()).byteLength, response.headers.get('content-disposition')];
        }""")
        scope.check()
        if not result:
            raise runner._Unavailable("导出链接未返回有效文件。")
        name, size, disposition = result
        if disposition:
            # A response filename takes precedence over the HTML download hint.
            header = Message()
            header["Content-Disposition"] = disposition
            name = header.get_filename() or name
        return name, size

    # Keep accept_downloads=False. Chromium reports the byte count of the
    # resolved blob (even after immediate revokeObjectURL) or the native
    # response before discarding the transfer.
    session = await page.context.new_cdp_session(page)
    items, sizes, urls = [], {}, set()

    def observed(response):
        if response.ok and response.request.resource_type == "document":
            urls.add(response.url)

    page.on("response", observed)
    try:
        await session.send("Page.enable")
        session.on("Page.downloadWillBegin", lambda item: items.append(item))
        session.on("Page.downloadProgress", lambda event: sizes.update({event["guid"]: event["totalBytes"]}))
        async with page.expect_download(timeout=runner.ASSERT_SECONDS * 1000) as event:
            await control.click()
        file = await event.value
        url = file.url.removeprefix("blob:")
        if not scope.permitted(httpx.URL(url)) or (url == file.url and url not in urls):
            raise runner._Unavailable("未收到经授权的同源导出响应，未验证下载。")
        for _ in range(20):
            if items and items[0]["guid"] in sizes:
                break
            await asyncio.sleep(0.025)
        if len(items) != 1 or items[0]["url"] != file.url or items[0]["guid"] not in sizes:
            raise runner._Unavailable("未识别到唯一下载或无法确认文件大小。")
        return file.suggested_filename, sizes[items[0]["guid"]]
    except (Error, httpx.InvalidURL):
        raise runner._Unavailable("未观察到可验证的下载事件，未重复点击导出。") from None
    finally:
        page.remove_listener("response", observed)
        with suppress(Error):
            await session.detach()
