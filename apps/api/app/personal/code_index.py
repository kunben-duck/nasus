"""Content-addressed local code snapshots and atomically published project images."""
from __future__ import annotations

import json
import time
import zlib
from pathlib import Path

from . import code_git, code_tree
from .agent_cases import EFFECTIVE_CASES
from .storage import Conflict, encode, new_id, one

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE code_roots (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects, path TEXT NOT NULL,
    identity TEXT NOT NULL, exclusions TEXT NOT NULL, current_id TEXT, error TEXT,
    active INTEGER NOT NULL DEFAULT 1, created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX active_dir ON code_roots(project_id,path) WHERE active=1;
CREATE TABLE code_content (
    digest TEXT PRIMARY KEY, body BLOB NOT NULL
);
CREATE TABLE code_parse (
    digest TEXT REFERENCES code_content, ext TEXT, parser INTEGER, info TEXT NOT NULL,
    PRIMARY KEY(digest,ext,parser)
);
CREATE TABLE code_snapshots (
    id TEXT PRIMARY KEY, root_id TEXT NOT NULL REFERENCES code_roots,
    signature TEXT NOT NULL, manifest TEXT NOT NULL, summary TEXT NOT NULL,
    created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX snapshots_by_root ON code_snapshots(root_id);
CREATE TABLE code_links (
    root_id TEXT REFERENCES code_roots, case_id TEXT REFERENCES cases, revision INTEGER NOT NULL,
    path TEXT NOT NULL, PRIMARY KEY(root_id,case_id,path)
);
CREATE TABLE code_reports (
    id TEXT PRIMARY KEY, root_id TEXT NOT NULL REFERENCES code_roots, args TEXT NOT NULL,
    fingerprint TEXT NOT NULL, state TEXT NOT NULL, error TEXT, body TEXT, chosen TEXT DEFAULT '[]',
    created TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX reports_by_root ON code_reports(root_id);
CREATE TABLE code_advice (
    id TEXT PRIMARY KEY, report_id TEXT NOT NULL REFERENCES code_reports, model_id TEXT NOT NULL REFERENCES models,
    signature TEXT NOT NULL, state TEXT NOT NULL, reply TEXT, error TEXT, usage TEXT, served TEXT,
    elapsed INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP
);
PRAGMA user_version=3;
COMMIT;
"""


def identity(root):
    info = root.stat()
    return f"{info.st_dev}:{info.st_ino}:{code_git.identity(root)}"


def check(binding):
    path = code_tree.root_path(binding["path"])
    if str(path) != binding["path"] or identity(path) != binding["identity"]:
        raise Conflict("目录或仓库身份已变更，请重新授权。")
    return path


def digest_map(contents):
    return {p: code_tree.sha(text.encode()) for p, text in sorted(contents.items())}


def signature(manifest):
    return code_tree.sha(encode([code_tree.PARSER, manifest]).encode())


def load_snapshot(ws, root_id, identifier):
    with ws.transaction() as db:
        entry = one(db, "SELECT manifest FROM code_snapshots WHERE id=? AND root_id=?", identifier, root_id)
        manifest = json.loads(entry["manifest"])
        return {p: zlib.decompress(one(db, "SELECT body FROM code_content WHERE digest=?", digest)[0]).decode()
                for p, digest in manifest.items()}


def analyze(ws, contents, manifest):
    metadata, fresh = {}, {}
    with ws.transaction() as db:
        for p, digest in manifest.items():
            ext = Path(p).suffix.lower()
            key = (digest, ext, code_tree.PARSER)
            row = db.execute("SELECT info FROM code_parse WHERE digest=? AND ext=? AND parser=?", key).fetchone()
            if row:
                metadata[p] = json.loads(row[0])
            else:
                if key not in fresh:
                    info = code_tree.parse(p, contents[p])
                    fresh[key] = (info, zlib.compress(contents[p].encode()))
                metadata[p] = fresh[key][0]
    return metadata, fresh


def stats(metadata):
    edges, missing = code_tree.graph(metadata)
    return {"files": len(metadata), "symbols": sum(len(m["symbols"]) for m in metadata.values()),
            "routes": sum(len(m["routes"]) for m in metadata.values()), "edges": len(edges),
            "unresolved": len(missing)}


def directory_preview(value, exclude):
    path = code_tree.root_path(value)
    fingerprint = identity(path)
    contents, skipped, _ = code_tree.scan(path, exclude)
    if not contents:
        raise Conflict("未找到可分析的源码，请检查目录与排除规则。")
    return {"path": str(path), "identity": fingerprint, "count": len(contents),
            "skipped": dict(skipped), "sample": list(contents)[:40],
            "signature": signature(digest_map(contents)), "exclude": exclude}


def refresh(ws, binding):
    started = time.monotonic()
    path = check(binding)
    contents, skipped, _ = code_tree.scan(path, binding["exclusions"])
    manifest = digest_map(contents)
    token = signature(manifest)
    with ws.transaction() as db:
        row = db.execute("SELECT * FROM code_snapshots WHERE id=?", (binding["current_id"],)).fetchone()
        if row and row["signature"] == token and not binding["error"]:
            return
        previous = json.loads(row["manifest"]) if row else {}
    metadata, fresh = analyze(ws, contents, manifest)
    summary = stats(metadata)
    # A second manifest prevents publishing a mixture of two working trees.
    check(binding)
    if digest_map(code_tree.scan(path, binding["exclusions"])[0]) != manifest:
        raise Conflict("扫描过程中内容变化，等待下一次自动核对。")
    summary.update(added=len(manifest.keys() - previous.keys()), removed=len(previous.keys() - manifest.keys()),
                   modified=sum(previous[p] != manifest[p] for p in previous.keys() & manifest.keys()),
                   parsed=len(fresh), skipped=skipped, ms=round(1000 * (time.monotonic() - started)))
    with ws.transaction(write=True) as db:
        live = active(db, binding["id"])
        if live["current_id"] != binding["current_id"]:
            return
        sid = live["current_id"]
        if not row or row["signature"] != token:
            for key, (info, blob) in fresh.items():
                db.execute("INSERT OR IGNORE INTO code_content VALUES(?,?)", (key[0], blob))
                db.execute("INSERT OR IGNORE INTO code_parse VALUES(?,?,?,?)", (*key, encode(info)))
            sid = new_id()
            db.execute("""INSERT INTO code_snapshots(id,root_id,signature,manifest,summary)
                          VALUES(?,?,?,?,?)""", (sid, binding["id"], token, encode(manifest), encode(summary)))
        db.execute("UPDATE code_roots SET current_id=?,error=NULL WHERE id=?", (sid, binding["id"]))


def active(db, identifier):
    return dict(one(db, "SELECT * FROM code_roots WHERE id=? AND active=1", identifier))


def files(db, binding):
    snapshot = one(db, "SELECT * FROM code_snapshots WHERE id=? AND root_id=?",
                   binding["current_id"], binding["id"])
    metadata = {}
    for path, digest in json.loads(snapshot["manifest"]).items():
        item = db.execute("SELECT info FROM code_parse WHERE digest=? AND ext=? AND parser=?",
                          (digest, Path(path).suffix.lower(), code_tree.PARSER)).fetchone()
        if item:
            metadata[path] = json.loads(item[0])
    return metadata


def case_list(db, project):
    rows = db.execute(f"""
        SELECT c.id,c.number,json_extract(r.content,'$.title') AS title,r.revision,r.confirmed,
               p.title AS point,d.id AS design
        {EFFECTIVE_CASES}
        ORDER BY c.rowid""", (project,))
    return [dict(id=r["id"], number=r["number"] or "TC-" + r["id"][:12],
                 title=r["title"], revision=r["revision"], confirmed=bool(r["confirmed"]),
                 point=r["point"], design=r["design"]) for r in rows]


def links(db, identifier):
    return [dict(row) for row in db.execute("SELECT * FROM code_links WHERE root_id=?", (identifier,))]


def details(ws, identifier, query):
    with ws.transaction() as db:
        binding = active(db, identifier)
        metadata = files(db, binding) if binding["current_id"] else {}
        history = [{"id": r["id"], "created": r["created"], **json.loads(r["summary"])}
                   for r in db.execute("""SELECT id,created,summary FROM code_snapshots
                                          WHERE root_id=? ORDER BY rowid DESC""", (identifier,))]
        cases = case_list(db, binding["project_id"])
        mappings = links(db, identifier)
    edges, missing = code_tree.graph(metadata)
    query = query.strip().casefold()
    matched = [{"path": p, "symbols": m["symbols"][:100], "status": m["status"], "routes": m["routes"]}
               for p, m in metadata.items()
               if not query or query in p.casefold() or query in str(m["symbols"] + m["routes"]).casefold()]
    try:
        branches = code_git.refs(check(binding))
    except Exception:
        branches = []
    selected = {m["path"] for m in matched[:100]}
    return {"snapshots": history, "items": matched[:100], "total": len(matched),
            "edges": [e for e in edges if e["from"] in selected or e["to"] in selected][:300],
            "unknown": [m for m in missing if m[0] in selected][:200],
            "refs": branches, "cases": cases, "links": mappings}
