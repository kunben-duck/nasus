"""Evidence and atomic, project-scoped admission for delegated test cycles."""
from __future__ import annotations

import json

from . import case_quality, case_search, cycle_runner, cycle_store, delegate_batch, project_context
from .design import Case
from .storage import Conflict, encode, insert_case, new_id


def _brief(db, project, design_id, design_revision):
    row = db.execute("""SELECT requirement,dialogue,source_id,status FROM designs
        WHERE project_id=? AND id=? AND revision=? AND mode NOT IN ('imported','delegated')""",
        (project, design_id, design_revision)).fetchone()
    if not row or row["status"] in ("queued", "unlocking", "sending", "received"):
        raise Conflict("需求不属于当前项目、正在变更或版本已更新，请重新选择。")
    # A saved brief drafted from a code-backed conversation may have lost
    # its original authorization, even when no new code summary is requested.
    for root in project_context._requirement_roots(db, project, [design_id]):
        if not db.execute("SELECT 1 FROM code_roots WHERE id=? AND project_id=? AND active=1",
                          (root, project)).fetchone():
            raise Conflict("需求引用的代码目录授权已撤销，请重新核对需求。")
    # A model-generated clarification question is not evidence for an assertion.
    answers = [d["answer"].strip() for d in json.loads(row["dialogue"]) if d.get("answer")]
    return "\n".join([row["requirement"], *answers]), row["source_id"]


def requirement(db, project, design_id, design_revision) -> str:
    return _brief(db, project, design_id, design_revision)[0]


def _history(db, project, query):
    # The normal suggestion picker can include unconfirmed imports. They
    # must not be selected for automatic reuse or sent as approved evidence.
    rows = case_search.ranked(db, project, query, limit=64, confirmed_only=True)
    if not rows:
        return []
    approved = {c["case_id"]: c for c in cycle_store.candidates(db, project, [r["case_id"] for r in rows])}
    result, remaining = [], 12000 - 2
    for row in rows:
        try:
            cycle_runner._check_input(row)
        except ValueError:  # Keep credentials from historical test data out of the model prompt.
            continue
        item = {**row, "design_revision": approved[row["case_id"]]["design_revision"]}
        size = len(encode(item)) + bool(result)
        if size <= remaining:
            result.append(item)
            remaining -= size
            if len(result) == 24:
                break
    return result


def _code(db, project, history):
    # Read already indexed metadata only. Keep code, filenames, account paths,
    # user-supplied report text and identifiers out of the model summary.
    rows = db.execute("""SELECT b.id,s.id AS snapshot,r.id AS report,
        json_extract(s.summary,'$.files') AS files, json_extract(s.summary,'$.routes') AS routes,
        json_array_length(r.body,'$.changes') AS changes, json_array_length(r.body,'$.gaps') AS gaps
        FROM code_roots b JOIN code_snapshots s ON s.root_id=b.id AND s.id=b.current_id
        LEFT JOIN code_reports r ON r.id=(SELECT id FROM code_reports
            WHERE root_id=b.id AND state='done' ORDER BY rowid DESC LIMIT 1)
        WHERE b.project_id=? AND b.active=1 AND b.error IS NULL
        ORDER BY s.rowid DESC LIMIT 5""", (project,)).fetchall()
    refs, summary = [], []
    # Match only exact revisions of the confirmed, requirement-related history.
    # The local impact report alone cannot expand the authorized case scope.
    order = {(h["case_id"], h["revision"]): n for n, h in enumerate(history, 1)}
    for n, row in enumerate(rows, 1):
        refs.append({key: row[key] for key in ("id", "snapshot", "report")})
        stats = {key: row[key] if type(row[key]) is int else 0 for key in ("files", "routes", "changes", "gaps")}
        line = f"画像 {n} 共 {stats['files']} 个文件、{stats['routes']} 条路由"
        if row["report"]:
            line += f"，最近回归报告涉及 {stats['changes']} 个变更文件、{stats['gaps']} 项覆盖缺口"
            hits = db.execute("""SELECT json_extract(m.value,'$.id'),json_extract(m.value,'$.revision')
                FROM code_reports r,json_each(r.body,'$.recommendations') m
                WHERE r.id=? AND json_extract(m.value,'$.level') IN ('direct','dependency','review')""",
                (row["report"],))
            related = sorted({order[tuple(hit)] for hit in hits if tuple(hit) in order})
            if related:
                line += "，建议优先核对历史用例序号 " + "、".join(map(str, related))
        else:
            line += "，尚无回归报告"
        summary.append(line)
    return refs, "。".join(summary) or "暂无已授权且可用的代码画像。"


def context(db, project, requirement, include_code, *, cycle=None):
    if cycle and "_skills" in cycle:
        from . import controller_plan
        history = (controller_plan.invoke(cycle, "history-search", db, project, requirement)
                   if "history-search" in cycle["_skills"] else [])
        history = delegate_batch.outside_batch(db, cycle, history)
        refs, summary = (controller_plan.invoke(cycle, "code-analysis", db, project, history)
                         if include_code else ([], ""))
        return {"history": history, "code_summary": summary, "_roots": refs}
    history = _history(db, project, requirement)
    refs, summary = _code(db, project, history) if include_code else ([], "")
    return {"history": history, "code_summary": summary, "_roots": refs}


def _approved(db, project, references):
    if not references:
        return
    ids = [row["case_id"] for row in references]
    available = {c["case_id"]: c for c in cycle_store.candidates(db, project, ids)}
    for row in references:
        case = available.get(row["case_id"])
        if not case or any(case[k] != row.get(k) for k in ("revision", "design_revision", "content")):
            raise Conflict("参与评审的历史用例已更新或不属于本项目，请重新评审。")


def validate(db, project, context):
    """Check evidence pins inside the same transaction as admission."""
    _approved(db, project, context["history"])
    for ref in context.get("_roots", []):
        row = db.execute("""SELECT current_id,(SELECT id FROM code_reports r
            WHERE r.root_id=b.id AND r.state='done' ORDER BY rowid DESC LIMIT 1)
            FROM code_roots b WHERE b.project_id=? AND b.id=? AND active=1 AND error IS NULL""",
            (project, ref["id"])).fetchone()
        if not row or tuple(row) != (ref["snapshot"], ref["report"]):
            raise Conflict("代码授权、画像或回归依据发生变化，请重新评审。")


def publish(db, project, design_id, design_revision, requirement, rows, cycle_id, groups=None) -> list[cycle_store.CaseRef]:
    """Validate the whole batch first. Caller binds and queues it in this write transaction."""
    original, source_id = _brief(db, project, design_id, design_revision)
    if not requirement.startswith(original) or not rows:
        raise Conflict("需求原文与授权版本不符或没有可纳入的用例。")
    if db.execute("SELECT 1 FROM designs WHERE id=?", (cycle_id,)).fetchone():
        raise Conflict("本次测试设计已纳入，不可重复发布。")
    _approved(db, project, [r for r in rows if r.get("case_id")])
    cases = []
    for row in rows:
        try:
            case = Case.model_validate(row["content"])
        except (KeyError, ValueError):
            raise Conflict("用例内容无效，请重新评审。") from None
        spans = (groups or {}).get(row.get("source"))
        quotes = [s["quote"] for s in spans] if spans else [row.get("source")]
        if (not row.get("point") or not all(case_quality.quoted(q, requirement) for q in quotes)
                or case_quality.evidence_issues({"source": row["source"], "content": case.model_dump()})):
            raise Conflict("测试点、操作或预期缺少可核对的需求依据，请重新评审。")
        cases.append(case)
    try:
        case_quality.check_batch(cases)
    except ValueError as exc:
        raise Conflict(str(exc)) from None

    # Own only new cases (including proposed changes). Never append revisions
    # to historical records or change the source requirement's version.
    criteria = list(dict.fromkeys(row["source"] for row in rows if not row.get("case_id")))
    indices = {source: i for i, source in enumerate(criteria, 1)}
    if criteria:
        db.execute("""INSERT INTO designs(id,project_id,requirement,source_id,criteria,status,mode)
            VALUES(?,?,?,?,?,'confirmed','delegated')""",
            (cycle_id, project, requirement, source_id, encode(criteria)))
    refs, points = [], {}
    for row, case in zip(rows, cases):
        if row.get("case_id"):
            refs.append(cycle_store.CaseRef(case_id=row["case_id"], revision=row["revision"],
                                            design_revision=row["design_revision"]))
            continue
        key = row["point"], row["source"]
        if key not in points:
            points[key] = new_id()
            db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,?,?)",
                       (points[key], cycle_id, row["point"], encode([indices[row["source"]]])))
        cid = insert_case(db, points[key], case, reference=design_id)
        db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=? AND revision=1", (cid,))
        refs.append(cycle_store.CaseRef(case_id=cid, revision=1, design_revision=1))
    return refs
