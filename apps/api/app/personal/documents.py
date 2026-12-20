"""Bounded, local-only document extraction. No OCR or network fetches."""
from __future__ import annotations

import hashlib
import io
import os
import tempfile
from pathlib import Path
from zipfile import ZipFile

from .storage import Conflict, new_id, one

MAX_BYTES = 6 * 1024 * 1024
DOCUMENTS = {".txt", ".md", ".docx", ".pdf"}


def verify_archive(data):
    with ZipFile(io.BytesIO(data)) as zipped:
        if len(zipped.filelist) > 2000 or sum(f.file_size for f in zipped.filelist) > 32 * 1024 * 1024:
            raise Conflict("文件展开后过大，请拆分后导入。")


def decode_text(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except UnicodeDecodeError:
            raise Conflict("无法识别字符编码，请另存为 UTF-8。") from None


def document_text(ext, data):
    warnings = []
    if ext == ".docx":
        from docx import Document
        from docx.table import Table
        doc = Document(io.BytesIO(data))
        blocks = []
        for block in doc.iter_inner_content():
            if isinstance(block, Table):
                blocks.extend(" | ".join(cell.text for cell in row.cells) for row in block.rows)
            else:
                blocks.append(block.text)
        if doc.inline_shapes:
            warnings.append("只提取正文和表格，图片中的文字需手动补充。")
        text = "\n".join(blocks)
    elif ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise Conflict("请先提供可直接读取的非加密 PDF。")
        if len(reader.pages) > 100:
            raise Conflict("PDF 超过 100 页，请按需求拆分。")
        blocks = []
        for i, page in enumerate(reader.pages, 1):
            block = (page.extract_text() or "").strip()
            if not block:
                warnings.append(f"第 {i} 页没有可提取文字，请检查是否为扫描页。")
            blocks.append(block)
        text = "\n\n".join(blocks)
    else:
        text = decode_text(data)
    text = text.strip().replace("\r\n", "\n").replace("\r", "\n")
    if not text or "\0" in text:
        raise Conflict("未提取到有效正文。请使用文本版文档或粘贴文字，暂不支持扫描件识别。")
    if len(text) > 100_000:
        raise Conflict("文档超过 10 万字，请拆分后重新导入。")
    if len(text) > 16_000:
        warnings.append("全文已提取，请编辑至 16000 字以内再使用。")
    return {"text": text, "warnings": warnings}


def preview(workspace, filename, data):
    from .tables import table_preview

    ext = Path(filename).suffix.lower()
    if ext not in DOCUMENTS | {".xlsx", ".csv"}:
        raise Conflict("请选择 DOCX、PDF、Markdown、TXT、XLSX 或 CSV 文件。")
    if not data or len(data) > MAX_BYTES:
        raise Conflict("文件为空或超过 6 MB。")
    kind = "document" if ext in DOCUMENTS else "table"
    try:
        if ext in (".docx", ".xlsx"):
            verify_archive(data)
        content = document_text(ext, data) if kind == "document" else table_preview(ext, data)
    except Conflict:
        raise
    except Exception:
        raise Conflict("无法读取文件。请检查格式、加密状态及文件内容。") from None
    digest = hashlib.sha256(data).hexdigest()
    directory = workspace.attachments
    target = directory / digest
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            temp.write(data)
        os.replace(temp.name, target)
    identifier = new_id()
    with workspace.transaction(write=True) as db:
        db.execute("INSERT INTO sources(id,filename,digest,kind) VALUES(?,?,?,?)",
                   (identifier, filename, digest, kind))
    return {"id": identifier, "name": filename, "kind": kind, **content}


def load_table(workspace, identifier):
    with workspace.transaction() as db:
        record = one(db, "SELECT * FROM sources WHERE id=? AND kind='table'", identifier)
    try:
        data = (workspace.attachments / record["digest"]).read_bytes()
    except OSError:
        raise Conflict("原始表格不可用，请重新选择。") from None
    if hashlib.sha256(data).hexdigest() != record["digest"]:
        raise Conflict("表格内容发生变化，请重新预览。")
    return record["filename"], data
