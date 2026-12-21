"""Read-only, project-scoped indexes over existing designs, tasks and code artifacts."""
from typing import Literal

from .agent_cases import VISIBLE_REVISION
from .storage import one


Kind = Literal["conversation", "requirement", "scope", "case", "draft", "import", "code", "report"]
Visibility = Literal["all", "pending", "confirmed"]

_REVOKED_CODE = """
    EXISTS (
        SELECT 1 FROM agent_sources s JOIN code_roots b ON b.id=s.root_id
        WHERE s.task_id=t.id AND (b.active=0 OR b.project_id!=:project))
"""
_AVAILABLE_TASK = f"t.project_id=:project AND NOT {_REVOKED_CODE}"

_CONVERSATIONS = f"""
    SELECT 'conversation' AS kind, t.id, t.title, t.status, t.revision,
           t.id AS task_id, 'agent' AS source, t.updated_at, t.rowid AS seq,
           CASE t.mode WHEN 'staged' THEN '分阶段确认' ELSE '自动推进' END AS subtitle
    FROM agent_tasks t
    WHERE {_AVAILABLE_TASK}
      AND (:q='' OR instr(lower(t.title),:q) OR EXISTS (
          SELECT 1 FROM agent_messages m WHERE m.task_id=t.id AND instr(lower(m.content),:q)))
"""

# Collapse a clarification or staged confirmation back into its original brief.
# A normal chat has an agent_work row too, so an actual design artifact is required.
_SCOPES = f"""
    SELECT 'scope' AS kind, w.turn_id AS id, substr(json_extract(w.inputs,'$.requirement'),1,120) AS title,
           'pending' AS status, t.revision, t.id AS task_id, NULL AS design_id, 'agent' AS source,
           t.updated_at, w.rowid AS seq, '来自对话 · ' || t.title AS subtitle
    FROM (
        SELECT max(w.rowid) AS latest
        FROM agent_tasks t JOIN agent_items i ON i.task_id=t.id
        JOIN agent_work w ON w.turn_id=i.turn_id AND w.task_id=t.id
        WHERE {_AVAILABLE_TASK} AND i.kind IN ('questions','scopes','drafts','reuse')
        GROUP BY t.id, coalesce(json_extract(w.inputs,'$.origin_turn'),w.turn_id)
        HAVING max(w.rowid)>coalesce(max(w.rowid) FILTER (
            WHERE i.kind='drafts' AND json_extract(i.body,'$.status')='confirmed'
              AND json_extract(i.body,'$.original') IS NULL),0)
    ) pending
    JOIN agent_work w ON w.rowid=pending.latest JOIN agent_tasks t ON t.id=w.task_id
    LEFT JOIN designs linked ON linked.id=json_extract(w.inputs,'$.design_id')
        AND linked.project_id=t.project_id AND linked.mode!='imported'
    WHERE (json_extract(w.inputs,'$.design_id') IS NULL OR (linked.id IS NOT NULL AND (
        linked.requirement!=json_extract(w.inputs,'$.requirement')
        OR json(linked.dialogue)!=coalesce(json_extract(w.inputs,'$.clarifications'),'[]')
        OR coalesce(json_extract(w.inputs,'$.answer'),'')!='')))
      AND (:q='' OR instr(lower(json_extract(w.inputs,'$.requirement')),:q) OR instr(lower(t.title),:q))
"""

# Publishing a case creates a design to own it. Delegated case batches and
# unchanged copies of linked requirements stay out of the requirement picker.
# Their cases still link to the batch that owns the exact evidence.
_REQUIREMENTS = f"""
    SELECT 'requirement' AS kind, d.id, substr(d.requirement,1,120) AS title, d.status, d.revision,
           origin.task_id, d.id AS design_id, iif(origin.task_id IS NULL,'design','agent') AS source,
           d.updated_at, d.rowid AS seq, coalesce(s.filename,origin.task_title,'需求记录') AS subtitle
    FROM designs d LEFT JOIN sources s ON s.id=d.source_id
    LEFT JOIN (
        SELECT DISTINCT CAST(json_extract(i.body,'$.design_id') AS TEXT) AS design_id,
               t.id AS task_id, t.title AS task_title, json_extract(w.inputs,'$.design_id') AS linked_id,
               0 AS revoked
        FROM agent_tasks t JOIN agent_items i ON i.task_id=t.id AND i.kind='drafts'
        JOIN agent_work w ON w.task_id=t.id AND w.turn_id=i.turn_id
        WHERE t.project_id=:project AND json_extract(i.body,'$.status')='confirmed'
            AND json_extract(i.body,'$.original') IS NULL
        UNION ALL
        SELECT CAST(json_extract(w.progress,'$.requirement_id') AS TEXT), t.id, t.title, NULL, {_REVOKED_CODE}
        FROM agent_tasks t JOIN agent_work w ON w.task_id=t.id
        WHERE t.project_id=:project AND json_extract(w.progress,'$.requirement_id') IS NOT NULL
    ) origin ON origin.design_id=d.id
    LEFT JOIN designs linked ON linked.id=origin.linked_id AND linked.id!=d.id
        AND linked.project_id=d.project_id AND linked.mode!='imported'
        AND linked.requirement=d.requirement AND json(linked.dialogue)=json(d.dialogue)
    WHERE d.project_id=:project AND d.mode NOT IN ('imported','delegated') AND linked.id IS NULL
      AND (d.status!='draft' OR origin.revoked IS NOT 1)
      AND (:q='' OR instr(lower(d.requirement),:q) OR instr(lower(s.filename),:q))
"""

_IMPORTS = """
    SELECT 'import' AS kind, d.id, d.id AS design_id, d.requirement AS title,
           d.status, d.updated_at, d.rowid AS seq, 'imported' AS source,
           '历史用例导入' AS subtitle,
           (SELECT count(*) FROM points p JOIN cases c ON c.point_id=p.id WHERE p.design_id=d.id) AS count
    FROM designs d
    WHERE d.project_id=:project AND d.mode='imported' AND (:q='' OR instr(lower(d.requirement),:q))
"""

# Use the same effective revision as chat and regression. A later unpublished edit
# must not replace a confirmed reference. An in-task proposal has its own item ID.
# CROSS JOIN starts at the selected designs instead of scanning all revisions.
# Typed JSON keys let SQLite build a lookup index over the agent origins.
_CASES = f"""
    SELECT 'case' AS kind, c.id, substr(json_extract(r.content,'$.title'),1,160) AS title,
           iif(r.confirmed,'confirmed','pending') AS status, r.revision, origin.task_id,
           d.id AS design_id, c.id AS case_id,
           CASE WHEN origin.task_id IS NOT NULL THEN 'agent'
                WHEN d.mode='delegated' AND r.revision=1 THEN 'delegated'
                WHEN d.mode='imported' THEN 'imported' ELSE 'design' END AS source,
           r.saved_at AS updated_at, r.rowid AS seq,
           coalesce(nullif(c.number,''),'TC-'||substr(c.id,1,12)) || ' · ' || substr(p.title,1,100) AS subtitle
    FROM designs d CROSS JOIN points p ON p.design_id=d.id CROSS JOIN cases c ON c.point_id=p.id
    CROSS JOIN revisions r ON r.case_id=c.id AND {VISIBLE_REVISION}
    LEFT JOIN (
        SELECT CAST(json_extract(i.body,'$.case_id') AS TEXT) AS case_id,
               CAST(json_extract(i.body,'$.revision') AS INTEGER) AS revision,
               t.id AS task_id
        FROM agent_tasks t JOIN agent_items i ON i.task_id=t.id AND i.kind='drafts'
        WHERE t.project_id=:project AND json_extract(i.body,'$.status')='confirmed'
    ) origin ON origin.case_id=c.id AND origin.revision=r.revision
    WHERE d.project_id=:project AND d.status IN ('ready','confirmed')
      AND (:q='' OR instr(lower(p.title),:q)
           OR (d.mode='delegated' AND (instr(lower(c.requirement_ref),:q) OR instr(lower(d.requirement),:q)))
           OR instr(lower(coalesce(nullif(c.number,''),'TC-'||substr(c.id,1,12))),:q)
           OR EXISTS (SELECT 1 FROM json_tree(r.content) WHERE type='text' AND instr(lower(atom),:q)))
"""

_DRAFTS = f"""
    SELECT 'draft' AS kind, i.id, substr(json_extract(i.body,'$.content.title'),1,160) AS title,
           'pending' AS status, t.revision, t.id AS task_id, NULL AS design_id, NULL AS case_id,
           'agent' AS source, t.updated_at, i.rowid AS seq,
           CASE WHEN json_extract(i.body,'$.original') IS NULL THEN '新增草稿' ELSE '修订建议' END
               || ' · ' || t.title AS subtitle
    FROM agent_tasks t JOIN agent_items i ON i.task_id=t.id AND i.kind='drafts'
    WHERE {_AVAILABLE_TASK} AND json_extract(i.body,'$.status')='draft'
      AND (:q='' OR instr(lower(t.title),:q) OR EXISTS (
           SELECT 1 FROM json_tree(i.body,'$.content') WHERE type='text' AND instr(lower(atom),:q)))
"""

_ROOTS = """
    SELECT 'code' AS kind, b.id, b.id AS root_id, library_name(b.path) AS title, 'ready' AS status,
           'code' AS source, s.created AS updated_at, s.rowid AS seq,
           '代码画像 · ' || json_extract(s.summary,'$.files') || ' 个文件 · ' || substr(b.id,1,8) AS subtitle
    FROM code_roots b JOIN code_snapshots s ON s.root_id=b.id AND s.id=b.current_id
    WHERE b.project_id=:project AND b.active=1 AND b.error IS NULL
      AND (:q='' OR instr(lower(library_name(b.path)),:q))
"""

# Reusing a report in another task must not duplicate the report in the library.
_REPORTS = """
    SELECT 'report' AS kind, r.id, b.id AS root_id, origin.task_id, r.state AS status,
           iif(origin.task_id IS NULL,'code','agent') AS source, r.created AS updated_at, r.rowid AS seq,
           library_name(b.path) || ' · ' ||
           CASE json_extract(r.args,'$.mode') WHEN 'commit' THEN '提交比较' WHEN 'snapshot' THEN '画像比较'
                WHEN 'branch' THEN '分支比较' ELSE '工作区变更' END || ' · ' || substr(r.id,1,8) AS title,
           printf('变更 %d 个文件 · 回归建议 %d 条', json_array_length(r.body,'$.changes'),
                  json_array_length(r.body,'$.recommendations')) AS subtitle
    FROM code_roots b JOIN code_reports r ON r.root_id=b.id
    LEFT JOIN (
        SELECT CAST(json_extract(i.body,'$.report_id') AS TEXT) AS report_id,
               CAST(json_extract(i.body,'$.root_id') AS TEXT) AS root_id,
               t.id AS task_id, row_number() OVER (
                   PARTITION BY json_extract(i.body,'$.report_id') ORDER BY i.rowid) AS position
        FROM agent_tasks t JOIN agent_items i ON i.task_id=t.id AND i.kind='reports'
        WHERE t.project_id=:project
    ) origin ON origin.report_id=r.id AND origin.root_id=b.id AND origin.position=1
    WHERE b.project_id=:project AND b.active=1 AND r.state='done'
      AND (:q='' OR instr(lower(title),:q) OR instr(lower(r.id),:q)
           OR EXISTS (SELECT 1 FROM json_each(r.args) WHERE type='text' AND instr(lower(atom),:q)))
"""

_QUERIES = {
    "conversation": _CONVERSATIONS, "code": _ROOTS, "report": _REPORTS, "import": _IMPORTS,
    "scope": _SCOPES, "requirement": _REQUIREMENTS + " UNION ALL " + _SCOPES,
    "draft": _DRAFTS, "case": _CASES + " UNION ALL " + _DRAFTS,
}


def pending_scope(db, project: str, turn_id: str):
    """Resolve a picker reference against the current set of unpublished requirements."""
    return db.execute(f"SELECT * FROM ({_SCOPES}) WHERE id=:turn_id",
                      dict(project=project, turn_id=turn_id, q="")).fetchone()


def page(db, project: str, kind: Kind, q="", offset=0, limit=30, visibility: Visibility = "all"):
    """Read metadata in the caller's snapshot. Never materialize files or invoke models."""
    one(db, "SELECT id FROM projects WHERE id=?", project)
    if kind in ("code", "report"):
        db.create_function("library_name", 1, lambda path: path.replace("\\", "/").rstrip("/").split("/")[-1])
    # Only static, application-owned queries are interpolated. User text is a literal substring.
    query = f"FROM ({_QUERIES[kind]}) WHERE (:visibility='all' OR status=:visibility)"
    args = dict(project=project, q=q.strip().lower(), limit=limit, offset=offset, visibility=visibility)
    rows = db.execute("SELECT *,count(*) OVER () AS total " + query + """
                      ORDER BY updated_at DESC, seq DESC, kind, id LIMIT :limit OFFSET :offset""", args).fetchall()
    total = rows[0]["total"] if rows else 0
    if not rows and offset:
        total = db.execute("SELECT count(*) " + query, args).fetchone()[0]
    items = [{key: value for key, value in dict(row).items() if key not in ("total", "seq") and value is not None}
             for row in rows]
    result = {"items": items, "total": total}
    if kind == "report":
        result["pending"] = bool(db.execute("""SELECT 1 FROM code_roots b JOIN code_reports r ON r.root_id=b.id
            WHERE b.project_id=? AND b.active=1 AND r.state IN ('queued','running') LIMIT 1""", (project,)).fetchone())
    return result
