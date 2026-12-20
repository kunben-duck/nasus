"""Local comparison and regression selection. Only evidence is intended for a model."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Callable

from dulwich.graph import can_fast_forward
from dulwich.repo import Repo

from . import code_git, code_index, code_tree, impact
from .agent_cases import EFFECTIVE_CASES
from .storage import Conflict, Workspace, encode, one


class ChangeConfirmation(Exception):
    """A previous analysis is no longer a safe baseline for automatic refresh."""


def _digest(value):
    return code_tree.sha(encode(value).encode())


def _select(db, project, options):
    rid, report = options.get("root_id"), options.get("report_id")
    if report:
        row = one(db, """SELECT r.root_id FROM code_reports r JOIN code_roots b ON r.root_id=b.id
                         WHERE r.id=? AND r.state='done' AND b.project_id=? AND b.active=1""", report, project)
        if rid and rid != row["root_id"]:
            raise Conflict("变更报告与所选代码目录不匹配。")
        rid = row["root_id"]
    if not rid:
        rows = db.execute("SELECT id FROM code_roots WHERE project_id=? AND active=1 LIMIT 2",
                          (project,)).fetchall()
        if len(rows) != 1:
            raise Conflict("请先选择当前项目的一个已授权代码目录。")
        rid = rows[0]["id"]
    return dict(one(db, "SELECT * FROM code_roots WHERE id=? AND project_id=? AND active=1", rid, project))


def _comparison(rid, options):
    if options.get("report_id"):
        return None
    kind = options.get("kind") or "workspace"
    base, target = options.get("base") or "", options.get("target") or ""
    if kind == "workspace":
        base = target = ""
    elif not base or not target:
        raise Conflict("请选择两个比较端点。")
    if kind == "branch":
        def ref(name):
            return name if name == "HEAD" or name.startswith("refs/") else "refs/heads/" + name
        base, target = ref(base), ref(target)
    if kind == "commit" and not all(re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", s) for s in (base, target)):
        raise Conflict("请提供两个完整的提交 SHA。")
    return impact.Comparison(root_id=rid, mode=kind, base=base, target=target,
                             strategy="merge-base" if kind == "branch" and not options.get("direct") else "direct")


@dataclass
class _Source:
    binding: dict
    comparison: impact.Comparison | None
    lineage: str
    tips: list[str]
    version: str
    ignored: Callable[[str], bool]


def _source(ws, task, options):
    with ws.transaction() as db:
        binding = _select(db, task["project_id"], options)
        spec = _comparison(binding["id"], options)
        if spec and spec.mode == "snapshot":
            for sid in (spec.base, spec.target):
                one(db, "SELECT id FROM code_snapshots WHERE id=? AND root_id=?", sid, binding["id"])
    root = code_index.check(binding)
    files, read, _ = code_tree.read_directory(root)
    ignored = code_tree.rules(files, read, binding["exclusions"])
    scope = [binding["project_id"], binding["id"], binding["identity"],
             spec.model_dump() if spec else options["report_id"]]
    tips = []
    # Detect workspace edits even before the asynchronous snapshot worker publishes.
    # Do not parse source or read Git blobs just to check if an analysis is current.
    stamps = [(p, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for p, (_, s) in sorted(files.items())
              if p.split("/")[-1] == ".gitignore" or (spec and spec.mode == "workspace" and not ignored(p))]
    index = None
    if spec and spec.mode != "snapshot":
        with Repo(root) as repo:
            names = ["HEAD"] if spec.mode == "workspace" else [spec.base, spec.target]
            if "HEAD" in names:
                scope.append(repo.refs.follow(b"HEAD")[0][-1].hex())
            tips = [code_git.resolve(repo, name).decode() for name in names]
            if spec.mode == "workspace":
                entries = repo.open_index()
                if entries.has_conflicts():
                    raise Conflict("暂存区存在未合并冲突，请先处理。")
                index = _digest(sorted((name.hex(), item.mode, item.sha.hex()) for name, item in entries.items()))
    lineage = _digest(scope)
    version = _digest([lineage, tips, binding["exclusions"], stamps, index])
    return _Source(binding, spec, lineage, tips, version, ignored)


def _guard(db, source):
    binding = source.binding
    live = _select(db, binding["project_id"], {"root_id": binding["id"]})
    if any(live[key] != binding[key] for key in ("identity", "path", "exclusions")):
        raise Conflict("代码目录授权已变更，请重新分析。")
    code_index.check(live)


def _check_lineage(source, previous):
    if previous.get("lineage") != source.lineage:
        raise ChangeConfirmation("代码目录、分支或比较端点已切换，请确认后重新分析。")
    if previous.get("tips") != source.tips:
        try:
            with Repo(code_index.check(source.binding)) as repo:
                if all(can_fast_forward(repo, old.encode(), new.encode())
                       for old, new in zip(previous["tips"], source.tips, strict=True)):
                    return
        except (KeyError, ValueError):
            pass
        raise ChangeConfirmation("分支历史已变更，不能沿用上次分析，请确认新的比较基线。")


_CASES = EFFECTIVE_CASES + " ORDER BY c.id"


def _case_version(db, binding):
    cases = db.execute("SELECT c.id,r.revision " + _CASES, (binding["project_id"],))
    links = db.execute("SELECT case_id,path,revision FROM code_links WHERE root_id=? ORDER BY case_id,path",
                       (binding["id"],))
    return _digest([[tuple(r) for r in cases], [tuple(r) for r in links]])


def current(ws: Workspace, task: dict, options: dict, previous: dict | None) -> bool:
    """Check a saved result without rebuilding a diff; fail closed on missing access."""
    if not previous:
        return False
    try:
        source = _source(ws, task, options)
        if previous.get("gap_policy") != 2 or previous["version"] != source.version or previous["root_id"] != source.binding["id"]:
            return False
        with ws.transaction() as db:
            _guard(db, source)
            one(db, "SELECT id FROM code_reports WHERE id=? AND root_id=? AND state='done'",
                previous["report_id"], source.binding["id"])
            return previous["case_version"] == _case_version(db, source.binding)
    except Exception:
        return False


# A small vocabulary bridges common Chinese case steps and code identifiers.
# Vocabulary alone is never sufficient to assign a must-run priority.
_ALIASES = {
    "标题": "title", "文章": "article", "地址": "slug", "正文": "body", "订单": "order",
    "金额": "amount", "价格": "price", "余额": "balance", "支付": "pay", "退款": "refund",
    "登录": "login", "密码": "password", "角色": "role", "权限": "permission", "状态": "status",
    "删除": "delete", "保存": "save", "编辑": "update", "创建": "create", "取消": "cancel",
}
_NOISE = {"none", "null", "get", "set", "put", "post", "new", "old", "this", "else", "raise",
          "throw", "error", "message", "response", "失败", "提示", "返回", "操作", "请求", "异常"}
_ASSIGN = re.compile(r"(\w+)\s*(?:[+*/-]?=(?!=)|:(?!:))\s*(.+)")
_RESULT = re.compile(r"\b(return|raise|throw|yield)\b\s*(.+)")
_GUARD = re.compile(r"\b(?:if|elif|unless)\b\s*(.*)")
_LABELS = ("must", "should", "verify")


def _terms(text):
    words = impact.tokens(text) - _NOISE
    words.update(_ALIASES[w] for w in words & _ALIASES.keys())
    words.update(re.findall(r"(?<!\w)\d{2,6}(?!\w)", text))
    return words


def _behavior(hunk):
    """Keep action and observable effect in the same hunk, not merely the same file."""
    symbols = hunk["old_symbols"] + hunk["new_symbols"]
    subjects, effects, kinds = _terms(" ".join(symbols)), set(), set()
    for line in (hunk["minus"] + "\n" + hunk["plus"]).splitlines():
        if line.lstrip().startswith(("#", "//", "*", "/*")):
            continue
        code = re.sub(r"""(["']).*?\1""", " ", line)
        subjects.update(_terms(code))
        if result := _RESULT.search(line):
            kinds.add("异常" if result[1] in ("raise", "throw") else "返回值")
            effects.update(_terms(result[2]))
        elif guard := _GUARD.search(line):
            kinds.add("条件判断")
            effects.update(_terms(guard[1]))
        elif assignment := _ASSIGN.search(line):
            kinds.add("字段赋值")
            effects.update(_terms(assignment[1]))
            for literal in re.findall(r"""["'][^"']+["']|\b\d+\b""", assignment[2]):
                effects.update(_terms(literal))
    return subjects, effects, kinds


def _facts(body, reused):
    facts = defaultdict(list)
    words = defaultdict(set)
    evidence = []
    for change in body["changes"]:
        path = change["path"]
        if path not in reused:
            words[path].update(_terms(path))
        kinds, symbols = set(), set()
        for hunk in change["hunks"]:
            subjects, effects, actions = _behavior(hunk)
            if path not in reused:
                facts[path].append((subjects, effects))
                words[path].update(subjects | effects)
            kinds.update(actions)
            symbols.update(hunk["old_symbols"] + hunk["new_symbols"])
        if len(evidence) < 12:
            # No paths, diff text, case contents, Git refs or arbitrary literals.
            safe = [s for s in sorted(symbols) if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,39}", s)
                    and not code_tree.SECRET.search(s)
                    and not re.search("secret|password|key|token|credential|authorization", s, re.I)]
            kind = change["kind"] if change["kind"] in ("added", "modified", "deleted") else "unknown"
            evidence.append({"kind": kind, "hunks": len(change["hunks"]),
                             "behavior": sorted(kinds), "symbols": safe[:4]})
    return facts, words, evidence


def _score(steps, facts):
    partial = 0
    for n, (action, expected) in enumerate(steps, 1):
        for subjects, effects in facts:
            trigger, outcome = action & subjects, expected & effects
            if trigger and outcome and len(trigger | outcome) > 1:
                return [0, n]
            if not partial and (outcome or (trigger and expected & subjects)):
                partial = n
    return [1, partial] if partial else [2, 0]


def _match(path, score):
    level, n = score
    reason = (f"第 {n} 步操作与变更逻辑相符，预期涉及同一处变更的字段、条件或返回值。",
              f"第 {n} 步与变更行为部分相符，请复查预期。",
              "仅有用例文本与变更线索相符，需核实关联。")[level]
    return level, path, reason


def _rank(rows, links, body, reused):
    facts, words, evidence = _facts(body, reused)
    direct = {item["path"] for item in body["changes"]}
    indirect = {item["path"] for item in body["impacts"]}
    by_case = defaultdict(list)
    for link in links:
        if link["path"] in direct or link["path"] in indirect:
            by_case[link["case_id"]].append(link)
    by_term = defaultdict(set)
    for path, terms in words.items():
        for term in terms:
            by_term[term].add(path)
    # Only reuse complete per-file scores. Dependency reach and explicit
    # associations are always evaluated against the new report.
    existing = defaultdict(list)
    for path, scores in reused.items():
        for cid, score in scores.items():
            existing[cid].append(_match(path, score))
    cache = {**reused, **{path: {} for path in words}}
    capacity = 1000 - sum(len(scores) for scores in reused.values())
    recommendations, covered = [], set()
    for row in rows:
        content = json.loads(row["content"])
        matches = existing[row["id"]]
        for link in by_case[row["id"]]:
            path = link["path"]
            if link["revision"] != row["revision"]:
                matches.append((2, path, "关联的是旧修订，请核对当前步骤。"))
            elif path in direct:
                matches.append((1, path, "当前修订显式关联变更文件，需核对影响范围。"))
            else:
                matches.append((1, path, "当前修订关联的模块依赖变更代码。"))
        if by_term:
            description = _terms(" ".join([row["point"], content["title"], content["precondition"]]))
            steps = [(_terms(s["action"]), _terms(s["expected"])) for s in content["steps"]]
            terms = description.union(*(action | expected for action, expected in steps))
            candidates = set().union(*(by_term[t] for t in terms if t in by_term))
            for path in sorted(candidates):
                score = _score(steps, facts[path])
                matches.append(_match(path, score))
                if capacity:
                    cache[path][row["id"]] = score
                    capacity -= 1
                else:
                    cache.pop(path, None)
        if not matches:
            continue
        evidence_paths = sorted({path for rank, path, _ in matches if rank == 0 and row["confirmed"]})
        covered.update(evidence_paths)
        matches.sort()
        rank, _, reason = matches[0]
        recommendations.append({"case_id": row["id"], "revision": row["revision"], "title": content["title"],
                                "priority": _LABELS[rank], "reason": reason,
                                "paths": list(dict.fromkeys(m[1] for m in matches))[:5],
                                "confirmed": bool(row["confirmed"]), "evidence_paths": evidence_paths})
    recommendations.sort(key=lambda item: (_LABELS.index(item["priority"]), not item["confirmed"], item["case_id"]))
    return recommendations, sorted(direct - covered), evidence, cache


def _delta(body, previous, acknowledged):
    files = {c["path"]: _digest([c["before"], c["after"]]) for c in body["changes"]}
    old = previous.get("files", {}) if previous else {}
    updated = {p for p in old.keys() & files.keys() if old[p] != files[p]}
    added, removed = files.keys() - old.keys(), old.keys() - files.keys()
    delta = {"added": len(added), "removed": len(removed), "updated": len(updated)}
    churn = sum(delta.values())
    changed = updated | added
    lines = sum(h["added"] + h["removed"] for c in body["changes"] if c["path"] in changed
                for h in c["hunks"])
    # A large replacement of the analysis scope is not a routine incremental edit.
    if previous and not acknowledged and (lines >= 1000 or
                                          (churn >= 10 and churn * 2 >= max(len(old), len(files)))):
        raise ChangeConfirmation("本次变更范围与上次分析差异较大，请确认后重新分析。")
    return files, delta


def _report_cases(rows, links, recommendations, files):
    """Project effective revisions into the existing local report viewer's schema."""
    cases = {row["id"]: row for row in rows}
    bound = {(link["case_id"], link["revision"], link["path"]) for link in links}
    for item in recommendations:
        cid, revision, path = item["case_id"], item["revision"], item["paths"][0]
        row = cases[cid]
        level = "review"
        if (cid, revision, path) in bound:
            level = "direct" if path in files else "dependency"
        yield {"id": cid, "revision": revision, "title": item["title"], "confirmed": item["confirmed"],
               "number": row["number"] or "TC-" + cid[:12], "design": row["design"], "point": row["point"],
               "path": path, "level": level, "reason": item["reason"], "evidence_paths": item["evidence_paths"]}


def _result(ws, source, body, report_id, previous, acknowledged, *, publish):
    paths = [c["path"] for c in body["changes"] + body["impacts"]]
    if any(source.ignored(p) or ":" in p or code_tree.SECRET.search(p) for p in paths):
        raise Conflict("报告包含当前已排除的路径，请重新比较。")
    files, delta = _delta(body, previous, acknowledged)
    binding = source.binding
    with ws.transaction() as db:
        _guard(db, source)
        cases = db.execute("SELECT c.id,c.number,d.id AS design,p.title AS point,r.content,r.revision,r.confirmed "
                           + _CASES,
                           (binding["project_id"],)).fetchall()
        links = code_index.links(db, binding["id"])
        case_version = _case_version(db, binding)
    incremental = previous and previous.get("lineage") == source.lineage
    reused = {}
    if incremental and previous.get("case_version") == case_version:
        reused = {path: scores for path, scores in previous.get("scores", {}).items()
                  if path in files and previous["files"].get(path) == files[path]}
    recommendations, gaps, evidence, scores = _rank(cases, links, body, reused)
    if publish:
        # impact.build uses the draft head. Never publish that over an approval.
        body["recommendations"] = list(_report_cases(cases, links, recommendations, files))
        body["gaps"] = gaps
    counts = Counter(item["priority"] for item in recommendations)
    summary = (f"变更 {len(files)} 个文件，间接影响 {len(body['impacts'])} 个文件，"
               f"建议必测 {counts['must']} 条、应测 {counts['should']} 条、待核实 {counts['verify']} 条，"
               f"缺少已确认行为匹配的文件 {len(gaps)} 个，未解析线索 {int(body['unknown_count'])} 条。")
    if incremental and sum(delta.values()):
        summary += f"与上次相比：新增 {delta['added']}、更新 {delta['updated']}、移出 {delta['removed']} 个变更文件。"
    return {"report_id": report_id, "root_id": binding["id"], "summary": summary, "gap_policy": 2,
            "recommendations": recommendations, "gaps": gaps, "selected": [],
            "evidence": {"summary": summary, "changes": evidence, "truncated": len(files) > len(evidence)},
            "lineage": source.lineage, "tips": source.tips, "version": source.version,
            "case_version": case_version, "files": files, "scores": scores, "delta": delta}


def _compare(ws, task, options, previous, acknowledged):
    source = _source(ws, task, options)
    explicit = options.get("report_id")
    if previous and not acknowledged and not (explicit and explicit == previous["report_id"]):
        _check_lineage(source, previous)
    binding = source.binding
    # A deterministic primary key makes even simultaneous retries of this turn
    # idempotent. A new workspace/index version must not reuse stale evidence.
    report_id = explicit or _digest(["agent-regression", task.get("id"), task["turn_id"], source.version])[:32]
    if not explicit and previous and previous.get("version") == source.version:
        report_id = previous["report_id"]
    with ws.transaction() as db:
        _guard(db, source)
        saved = db.execute("""SELECT body FROM code_reports WHERE id=? AND root_id=? AND state='done'""",
                           (report_id, binding["id"])).fetchone()
        if explicit and not saved:
            raise Conflict("请选择当前项目已完成的变更报告。")
    body = json.loads(saved["body"]) if saved else impact.build(ws, binding, source.comparison)
    result = _result(ws, source, body, report_id, previous, acknowledged, publish=not saved)
    if _source(ws, task, options).version != source.version:
        raise Conflict("比较过程中代码或授权范围发生变化，请重新分析。")
    with ws.transaction(write=not saved) as db:
        _guard(db, source)
        if _case_version(db, binding) != result["case_version"]:
            raise Conflict("分析期间用例或关联已变化，请重新分析。")
        if not saved:
            db.execute("""INSERT INTO code_reports(id,root_id,args,fingerprint,state,body)
                          VALUES(?,?,?,?,'done',?) ON CONFLICT(id) DO NOTHING""",
                       (report_id, binding["id"], source.comparison.model_dump_json(),
                        binding["current_id"] or source.version, encode(body)))
        one(db, "SELECT id FROM code_reports WHERE id=? AND root_id=? AND state='done'", report_id, binding["id"])
    return result


def compare(ws: Workspace, task: dict, options: dict, previous: dict | None, *, acknowledged=False) -> dict:
    """Compare workspace, branch, commit or snapshot endpoints, or rerank an explicit report_id.

    Branch comparisons use the merge base unless direct=True. Keep the whole
    result locally for current()/refresh; only evidence is model-facing.
    """
    try:
        return _compare(ws, task, options, previous, acknowledged)
    except (Conflict, ChangeConfirmation):
        raise
    except Exception:
        # Repository, validation and filesystem errors can contain private paths.
        raise Conflict("无法分析变更，请核对本地代码目录、比较端点和报告。") from None
