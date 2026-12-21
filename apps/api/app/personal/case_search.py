"""Local, revision-scoped inverted index. No embedding service or SQLite extension."""
from __future__ import annotations

import json
import re

from .case_quality import normalized

_STOP = {"测试", "用例", "操作", "用户", "显示", "结果", "成功", "进行", "请为", "检查",
         "需求", "需要", "验证", "返回", "查看", "可以", "the", "and", "test", "case", "tc"}
_ALIASES = (("登录", "登陆", "login"), ("标题", "title"), ("文章", "article"),
            ("链接", "地址", "slug"), ("正文", "body"), ("提交", "保存", "save"),
            ("订单", "order"), ("支付", "付款", "payment"), ("退款", "退费", "refund"),
            ("删除", "移除", "delete"), ("修改", "编辑", "update"), ("搜索", "检索", "search"))
_RELATED = {word: group for group in _ALIASES for word in group}


def terms(text):
    words = normalized(re.sub(r"([a-z])([A-Z])", r"\1 \2", text))
    result = set(re.findall(r"[a-z0-9]+(?:[._-][a-z0-9]+)+|[a-z0-9]+", words))
    result.update(re.findall(r"[a-z0-9]{2,}", words))
    for group in re.findall(r"[\u3400-\u9fff]+", words):
        result.update(group[i:i+2] for i in range(len(group)-1))
    return {w for w in result - _STOP if 1 < len(w) <= 120 or w.isdigit()}


def index(db, cid, revision, content, number):
    fields = [(number or "TC-" + cid[:12], 20), (content.get("title", ""), 6),
              (content.get("precondition", ""), 2)]
    for step in content.get("steps", []):
        fields.extend(((step["action"], 5), (step["expected"], 5)))
    weights = {}
    for value, weight in fields:
        for term in terms(value):
            weights[term] = max(weights.get(term, 0), weight)
    db.executemany("INSERT INTO case_terms VALUES(?,?,?,?)",
                   ((term, cid, revision, weight) for term, weight in weights.items()))


def upgrade(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("""CREATE TABLE case_terms (
            term TEXT NOT NULL, case_id TEXT NOT NULL, revision INTEGER NOT NULL, weight INTEGER NOT NULL,
            PRIMARY KEY(term,case_id,revision),
            FOREIGN KEY(case_id,revision) REFERENCES revisions(case_id,revision) ON DELETE CASCADE
        ) WITHOUT ROWID""")
        for row in db.execute("SELECT r.case_id,r.revision,r.content,c.number FROM revisions r JOIN cases c ON c.id=r.case_id"):
            index(db, row[0], row[1], json.loads(row[2]), row[3])
        db.execute("PRAGMA user_version=6")
        db.commit()
    finally:
        db.rollback()


def ranked(db, project, query, *, limit=24, generation=False, confirmed_only=False):
    from .agent_cases import VISIBLE_REVISION, _SELECT, _item
    # Very short or stop-word identifiers (e.g. "A", "TC") still have an exact lookup.
    exact = normalized(query)
    if not exact:
        return []
    scope = " AND (r.confirmed=1 OR (d.mode='imported' AND r.revision=1))" if generation else ""
    if confirmed_only:
        scope = " AND r.confirmed=1"
    exact_rows = db.execute(_SELECT + scope + """
        AND lower(coalesce(nullif(c.number,''),'TC-'||substr(c.id,1,12)))=?
        ORDER BY r.confirmed DESC,c.rowid DESC LIMIT ?""", (project, exact, limit)).fetchall()
    if exact_rows:
        return [_item(row) for row in exact_rows]
    words = terms(query)
    if not words:
        return []
    weights = {alt: 1 for word in words for alt in _RELATED.get(word, ())}
    weights.update({word: 3 for word in words})
    # Rank only the visible revision, using project-local document frequencies.
    # A rare step or exact case number should outrank many generic title matches.
    sql = """
        WITH hits AS (
            SELECT r.case_id, r.revision, t.term,
                   t.weight*q.value AS score, count(*) OVER (PARTITION BY t.term) AS df
            FROM json_each(?) q JOIN case_terms t ON t.term=q.key
            JOIN revisions r ON r.case_id=t.case_id AND r.revision=t.revision
            JOIN cases c ON c.id=r.case_id JOIN points p ON p.id=c.point_id
            JOIN designs d ON d.id=p.design_id
            WHERE d.project_id=? AND d.status IN ('ready','confirmed')
              AND """ + VISIBLE_REVISION + scope + """
        ), top AS (
            SELECT case_id,revision,sum(score*1.0/(1+df*0.1)) AS relevance
            FROM hits GROUP BY case_id,revision
        )
        SELECT c.id AS case_id,c.number,d.id AS design_id,d.mode,r.revision,r.confirmed,r.content
        FROM top JOIN cases c ON c.id=top.case_id JOIN points p ON p.id=c.point_id
        JOIN designs d ON d.id=p.design_id JOIN revisions r ON r.case_id=c.id AND r.revision=top.revision
        WHERE relevance >= (SELECT max(relevance) FROM top) * 0.05
        ORDER BY relevance DESC,r.confirmed DESC,c.rowid DESC LIMIT ?
    """
    rows = db.execute(sql, (json.dumps(weights, ensure_ascii=False), project, limit))
    return [_item(row) for row in rows]
