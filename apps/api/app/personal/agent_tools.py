"""Bounded, project-scoped reads for the personal agent."""
from __future__ import annotations

import re
from collections.abc import Callable

from langchain_core.tools import BaseTool, tool
from pydantic import Field

from . import code_index, code_tree
from .agent_cases import EFFECTIVE_CASES
from .design import Contract
from .storage import Workspace, encode, one


class _Search(Contract):
    query: str = Field(default="", max_length=80, description="按字面匹配的关键词，留空查看最近记录。")


_PRIVATE = re.compile(
    r"[/\\]|(?<![a-z0-9])(?:sk-|ghp_|github_pat_)[a-z0-9_-]{6,}|bearer\s+|"
    r"""(?:api[_ -]?key|secret|token|password|authorization|密钥|密码)["']?\s*[:=：]""",
    re.I,
)


def _title(text: str) -> str:
    line = text.splitlines()[0].strip() if text else ""
    if _PRIVATE.search(line) or code_tree.SECRET.search(line):
        return "[已隐藏]"
    return line if len(line) <= 80 else line[:79] + "…"


def make_tools(ws: Workspace, project_id: str, on_root: Callable[[str], None]) -> list[BaseTool]:
    """Bind the project and authorization recorder outside the model's tool arguments."""

    @tool
    def project_summary() -> str:
        """读取当前项目名、需求数（不含历史用例导入记录）、生效用例总数及已确认和草稿数。"""
        with ws.transaction() as db:
            name = one(db, "SELECT name FROM projects WHERE id=?", project_id)["name"]
            requirements = one(db, """SELECT count(*) FROM designs
                WHERE project_id=? AND mode NOT IN ('imported','delegated')""", project_id)[0]
            total, confirmed = one(db, f"SELECT count(*), count(*) FILTER (WHERE r.confirmed=1) {EFFECTIVE_CASES}",
                                   project_id)
        return encode({"project": _title(name), "requirements": requirements, "cases": total,
                       "confirmed_cases": confirmed, "draft_cases": total - confirmed})

    @tool(args_schema=_Search)
    def search_requirements(query: str = "") -> str:
        """在当前项目的需求中搜索关键词，最多返回最近 10 条标题和状态。文档需求隐藏标题，导入用例不参与。"""
        with ws.transaction() as db:
            rows = db.execute("""
                SELECT CASE WHEN source_id IS NULL THEN requirement ELSE '文档需求' END AS title, status
                FROM designs WHERE project_id=? AND mode NOT IN ('imported','delegated') AND instr(lower(requirement),lower(?))
                ORDER BY updated_at DESC,rowid DESC LIMIT 10""", (project_id, query.strip()))
            return encode([{"title": _title(row["title"]), "status": _title(row["status"])} for row in rows])

    @tool(args_schema=_Search)
    def search_cases(query: str = "") -> str:
        """按编号、标题或测试点搜索当前项目的生效用例，最多 10 条。取最近确认版，从未确认时取最新草稿（confirmed 为假），不代表执行结果。"""
        term = query.strip()
        with ws.transaction() as db:
            rows = db.execute(f"""
                WITH current AS (
                    SELECT coalesce(nullif(c.number,''),'TC-' || substr(c.id,1,12)) AS number,
                           json_extract(r.content,'$.title') AS title, p.title AS point,
                           r.revision, r.confirmed, c.rowid AS seq
                    {EFFECTIVE_CASES}
                )
                SELECT number,title,revision,confirmed FROM current
                WHERE instr(lower(number),lower(?)) OR instr(lower(title),lower(?)) OR instr(lower(point),lower(?))
                ORDER BY seq DESC LIMIT 10""", (project_id, term, term, term))
            return encode([{"number": _title(row["number"]), "title": _title(row["title"]),
                            "revision": row["revision"], "confirmed": bool(row["confirmed"])} for row in rows])

    def code_rows(source: str, counts: str) -> str:
        # Both SQL fragments are fixed by the tools. Never pass a model argument here.
        scope = f"FROM code_roots b JOIN {source} WHERE b.project_id=? AND b.active=1"
        with ws.transaction() as db:
            candidates = db.execute(f"""
                SELECT b.id,b.path,b.identity {scope} ORDER BY x.rowid DESC LIMIT 5""", (project_id,))
            roots = {row["id"]: row for row in candidates}

        # The recorder may open a write transaction. Do not read any summaries
        # until it succeeds; recheck active in the new snapshot in case of revocation.
        allowed = []
        for rid, binding in roots.items():
            try:
                code_index.check(binding)
            except Exception:
                # Invalid/missing repositories can raise errors containing local paths.
                continue
            on_root(rid)
            allowed.append(rid)
        if not allowed:
            return encode([])
        with ws.transaction() as db:
            rows = db.execute(f"""
                SELECT substr(b.id,1,8) AS root, datetime(x.created) AS created, {counts}
                {scope} AND b.id IN (SELECT value FROM json_each(?))
                ORDER BY x.rowid DESC LIMIT 5""", (project_id, encode(allowed)))
            return encode([dict(row) for row in rows])

    @tool
    def code_summary() -> str:
        """查看当前项目最多 5 个已授权目录的当前画像统计。root 为目录代号，stale=1 表示最近更新失败。"""
        return code_rows("code_snapshots x ON x.root_id=b.id AND x.id=b.current_id", """
            b.error IS NOT NULL AS stale,
            CAST(json_extract(x.summary,'$.files') AS INTEGER) AS files,
            CAST(json_extract(x.summary,'$.symbols') AS INTEGER) AS symbols,
            CAST(json_extract(x.summary,'$.routes') AS INTEGER) AS routes,
            CAST(json_extract(x.summary,'$.edges') AS INTEGER) AS edges,
            CAST(json_extract(x.summary,'$.unresolved') AS INTEGER) AS unresolved""")

    @tool
    def change_reports() -> str:
        """查看当前项目已授权目录最近 5 份已完成变更报告的统计。root 为目录代号，推荐数是报告生成时的记录，不代表已执行。"""
        return code_rows("code_reports x ON x.root_id=b.id AND x.state='done'", """
            json_array_length(x.body,'$.changes') AS changes,
            json_array_length(x.body,'$.impacts') AS impacts,
            json_array_length(x.body,'$.recommendations') AS recommendations,
            json_array_length(x.body,'$.gaps') AS gaps,
            CAST(json_extract(x.body,'$.unknown_count') AS INTEGER) AS unknown_count""")

    return [project_summary, search_requirements, search_cases, code_summary, change_reports]
