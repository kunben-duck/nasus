"""Project-scoped case history and explicit adoption of a reviewed proposal."""
from __future__ import annotations

import json

from pydantic import ValidationError

from . import case_search
from .design import Case
from .storage import Conflict, encode, one, transition

# Prefer the last approval. Only cases that have never been approved fall back
# to their draft head. Keep the projection up to each caller (counts, titles, etc.).
VISIBLE_REVISION = """r.revision=coalesce(
        (SELECT max(revision) FROM revisions WHERE case_id=c.id AND confirmed=1),
        (SELECT max(revision) FROM revisions WHERE case_id=c.id))"""
EFFECTIVE_CASES = """
    FROM designs d JOIN points p ON p.design_id=d.id JOIN cases c ON c.point_id=p.id
    JOIN revisions r ON r.case_id=c.id AND """ + VISIBLE_REVISION + """
    WHERE d.project_id=? AND d.status IN ('ready','confirmed')
"""
_SELECT = """
    SELECT c.id AS case_id, c.number, d.id AS design_id, d.mode,
           r.revision, r.confirmed, r.content, c.rowid AS seq
""" + EFFECTIVE_CASES
_HISTORY_CHARS = 12000


def _item(row):
    return {
        "case_id": row["case_id"], "number": row["number"] or "TC-" + row["case_id"][:12],
        "design_id": row["design_id"], "imported": row["mode"] == "imported",
        "revision": row["revision"], "confirmed": bool(row["confirmed"]),
        "content": json.loads(row["content"]),
    }


def lookup(db, project: str, case_id: str) -> dict:
    return _item(one(db, _SELECT + " AND c.id=?", project, case_id))


def history(db, project: str, query: str) -> list[dict]:
    """Retrieve complete cases within the model budget; never truncate a step."""
    remaining = _HISTORY_CHARS - 2
    result = []
    for item in case_search.ranked(db, project, query, limit=64, generation=True):
        size = len(encode(item)) + bool(result)
        if size <= remaining:
            result.append(item)
            remaining -= size
            if len(result) == 24:
                break
    return result


def adopt(db, project: str, case_id: str, revision: int, content: dict) -> int:
    """Append an approval in the caller's write transaction, never over a draft."""
    if type(revision) is not int or revision < 1:
        raise Conflict("用例修订无效。")
    try:
        case = Case.model_validate(content)
    except ValidationError:
        raise Conflict("请检查用例标题、前置条件和各步操作与预期。") from None
    current = lookup(db, project, case_id)
    if not current["confirmed"] or current["revision"] != revision:
        raise Conflict("用例尚未确认或已更新，请刷新后重新比较。")
    # The effective version may still match even though a newer edit exists.
    added = db.execute("""
        INSERT INTO revisions(case_id,revision,content,confirmed)
        SELECT case_id,revision+1,?,1 FROM revisions
        WHERE case_id=? AND revision=? AND confirmed=1
          AND revision=(SELECT max(revision) FROM revisions WHERE case_id=?)
    """, (case.model_dump_json(), case_id, revision, case_id))
    if not added.rowcount:
        raise Conflict("该用例有更新的修订，请先处理待复核的编辑。")
    case_search.index(db, case_id, revision + 1, case.model_dump(), current["number"])
    design_id = current["design_id"]
    remaining = db.execute("""
        SELECT 1 FROM cases c JOIN points p ON p.id=c.point_id WHERE p.design_id=? AND
        (SELECT confirmed FROM revisions WHERE case_id=c.id ORDER BY revision DESC LIMIT 1)=0 LIMIT 1
    """, (design_id,)).fetchone()
    transition(db, design_id, "ready" if remaining else "confirmed")
    return revision + 1
