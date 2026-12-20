"""Project-scoped case history and explicit adoption of a reviewed proposal."""
from __future__ import annotations

import heapq
import json
import re

from pydantic import ValidationError

from .design import Case
from .storage import Conflict, encode, one, transition

# Prefer the last approval. Only cases that have never been approved fall back
# to their draft head. Keep the projection up to each caller (counts, titles, etc.).
EFFECTIVE_CASES = """
    FROM designs d JOIN points p ON p.design_id=d.id JOIN cases c ON c.point_id=p.id
    JOIN revisions r ON r.case_id=c.id AND r.revision=coalesce(
        (SELECT max(revision) FROM revisions WHERE case_id=c.id AND confirmed=1),
        (SELECT max(revision) FROM revisions WHERE case_id=c.id))
    WHERE d.project_id=? AND d.status IN ('ready','confirmed')
"""
_SELECT = """
    SELECT c.id AS case_id, c.number, d.id AS design_id, d.mode,
           r.revision, r.confirmed, r.content, c.rowid AS seq
""" + EFFECTIVE_CASES
_HISTORY_LIMIT = 8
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


def _terms(text):
    words = set(re.findall(r"[a-z0-9]{2,}", text))
    for group in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(group[i:i + 2] for i in range(len(group) - 1))
    return words - {"测试", "用例", "用户", "显示", "结果", "成功", "the", "and", "test", "case", "tc"}


def history(db, project: str, query: str) -> list[dict]:
    """Return whole, relevant cases only; never send a truncated step to the generator."""
    query = query.strip().casefold()
    if not query:
        return []
    terms = _terms(query)

    def matches():
        # Only the original import is evidence without a personal approval.
        rows = db.execute(_SELECT + """
            AND (r.confirmed=1 OR (d.mode='imported' AND r.revision=1))
            AND length(r.content)<=?""", (project, _HISTORY_CHARS))
        for row in rows:
            item = _item(row)
            case = item["content"]
            fields = [item["number"], case["title"], case["precondition"]]
            for step in case["steps"]:
                fields.extend((step["action"], step["expected"]))
            text = "\n".join(fields).casefold()
            exact = query in text
            hits = len(terms & _terms(text))
            if exact or hits:
                size = len(encode(item))
                if size + 2 <= _HISTORY_CHARS:
                    yield (exact, hits, item["confirmed"], row["seq"]), size, item

    remaining = _HISTORY_CHARS - 2  # JSON array brackets
    result = []
    for _, size, item in heapq.nlargest(_HISTORY_LIMIT, matches()):
        if result:
            size += 1  # comma
        if size <= remaining:
            result.append(item)
            remaining -= size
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
    design_id = current["design_id"]
    remaining = db.execute("""
        SELECT 1 FROM cases c JOIN points p ON p.id=c.point_id WHERE p.design_id=? AND
        (SELECT confirmed FROM revisions WHERE case_id=c.id ORDER BY revision DESC LIMIT 1)=0 LIMIT 1
    """, (design_id,)).fetchone()
    transition(db, design_id, "ready" if remaining else "confirmed")
    return revision + 1
