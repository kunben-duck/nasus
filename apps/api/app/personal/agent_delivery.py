"""Controller-only tools. State is persisted after planning and after each batch."""
from __future__ import annotations

import json
import re
from threading import Lock

from langchain_core.tools import tool

from . import agent_artifacts as items, agent_cases, agent_generation, agent_regression, provider
from . import case_output, case_quality, chat_cycle, code_git, code_index, code_tree, impact, node_output, project_context
from .design import Case
from .agent_budget import check_current
from .planning import BATCH_SIZE
from .storage import Conflict, encode, new_id, one

_TOOLS = {"design": "design_tests", "analyze": "analyze_changes", "supplement": "supplement_tests"}
_STAGED = re.compile(r"(?:先|只).{0,8}(?:测试点|测试范围)|确认.{0,4}(?:再|后).{0,5}(?:生成|写)|分阶段")
_ONLY = re.compile(r"只(?:看变更|分析|推荐|评估|需要分析)|(?:不|别|无需|不要|不用|先不)(?:再)?(?:生成|补齐|设计|创建|写|新增)")


def _preview(records):
    """Show a few validated titles only, never raw model JSON, sources or test data."""
    # Omit long titles rather than splitting a credential before output redaction.
    return "\n".join("· " + " ".join(row["title"].split()) for row in records[:6] if len(row["title"]) <= 80)


def _open_questions(db, tid):
    return [dict(r) for r in db.execute("""SELECT id,json_extract(body,'$.text') AS text
        FROM agent_items WHERE task_id=? AND kind='questions' AND json_extract(body,'$.answer')=''
        ORDER BY rowid""", (tid,))]


def _latest_report(db, tid):
    row = db.execute("""SELECT body FROM agent_items WHERE task_id=? AND kind='reports'
                        ORDER BY rowid DESC LIMIT 1""", (tid,)).fetchone()
    return json.loads(row[0]) if row else None


def _comparison_scope(ws, task, message, fallback, root_id=None):
    if "工作区" in message or "未提交" in message:
        return {"kind": "workspace"}
    commits = re.findall(r"(?<![a-f0-9])[a-f0-9]{40}(?![a-f0-9])", message, re.I)
    if len(commits) == 2:
        return {"kind": "commit", "base": commits[0], "target": commits[1], "direct": True}
    if "分支" not in message:
        return fallback
    with ws.transaction() as db:
        roots = db.execute("""SELECT * FROM code_roots WHERE active=1 AND project_id=?
                              AND (? IS NULL OR id=?)""", (task["project_id"], root_id, root_id)).fetchall()
    if len(roots) != 1:
        raise Conflict("请在比较范围里选择代码目录和分支。")
    binding = roots[0]
    branches = [r["ref"].removeprefix("refs/heads/") for r in code_git.refs(code_index.check(binding))
                if r["ref"].startswith("refs/heads/")]
    matches = [b for b in branches if re.search(r"(?<![\w./-])" + re.escape(b) + r"(?![\w./-])", message, re.ASCII)]
    if not matches and "主分支" in message:
        matches = [b for b in branches if b in ("main", "master")]
    if len(matches) == 1 and "当前分支" in message:
        return {"root_id": binding["id"], "kind": "branch", "base": matches[0], "target": "HEAD",
                "direct": "直接比较" in message}
    if fallback and fallback.get("kind") == "branch" and not matches and "主分支" not in message:
        return fallback
    raise Conflict("无法唯一确定分支方向，请在比较范围中指定基准分支和目标分支。")


def _save(db, task, progress):
    check_current(db, task)
    db.execute("UPDATE agent_work SET progress=? WHERE task_id=? AND turn_id=?",
               (encode(progress), task["id"], task["turn_id"]))


def _check_version(db, task, inputs):
    if inputs.get("design_id"):
        one(db, "SELECT id FROM designs WHERE id=? AND project_id=? AND revision=?",
            inputs["design_id"], task["project_id"], inputs["design_revision"])


def _image_matches(ws, project, query, on_root):
    """Use matching structure, never code behavior as a requirement oracle."""
    terms = impact.tokens(query)
    for word, symbol in (("文章", "article"), ("标题", "title"), ("链接", "slug"),
                         ("订单", "order"), ("支付", "payment"), ("退款", "refund")):
        if word in query:
            terms.add(symbol)
    with ws.transaction() as db:
        roots = [dict(r) for r in db.execute("""SELECT * FROM code_roots WHERE active=1 AND project_id=?
            AND current_id IS NOT NULL AND error IS NULL ORDER BY rowid DESC LIMIT 4""", (project,))]
    matches = []
    for root in roots:
        try:
            path = code_index.check(root)
            files, read, _ = code_tree.read_directory(path)
            ignored = code_tree.rules(files, read, root["exclusions"])
        except (OSError, Conflict):
            continue
        with ws.transaction() as db:
            metadata = code_index.files(db, root)
        rows = []
        for name, info in metadata.items():
            if ignored(name) or code_tree.SECRET.search(name):
                continue
            for entry in info["routes"] + info["symbols"]:
                if terms & impact.tokens(entry[0]) and not code_tree.SECRET.search(entry[0]):
                    rows.append({"file": name, "line": entry[1], "symbol": entry[0][:120]})
                    if len(rows) == 6:
                        break
            if len(rows) == 6:
                break
        if rows:
            on_root(root["id"])
            matches.append({"snapshot": root["current_id"], "locations": rows})
    return matches


class Delivery:
    def __init__(self, ws, task, prompt, model, meter, emit, on_root, resolve_key):
        self.ws, self.task, self.prompt = ws, task, prompt
        self.resolve_key = resolve_key
        self.tid, self.turn = task["id"], task["turn_id"]
        self.model, self.meter, self.emit, self.on_root = model, meter, emit, on_root
        self.lock = Lock()
        with ws.transaction(write=True) as db:
            # A pre-v5 task may resume with no delivery row.
            if not db.execute("SELECT 1 FROM agent_work WHERE turn_id=?", (self.turn,)).fetchone():
                items.start_work(db, self.tid, self.turn, {"intent": "auto", "requirement": prompt})
            self.inputs, self.progress = items.work(db, self.tid, self.turn)
            self.questions = _open_questions(db, self.tid)
            self.previous = _latest_report(db, self.tid)
            self.project_name = one(db, "SELECT name FROM projects WHERE id=?", task["project_id"])[0]
            self.history = [dict(row) for row in db.execute("""
                SELECT turn_id, substr(json_extract(inputs,'$.requirement'),1,220) AS excerpt
                FROM agent_work WHERE task_id=? AND turn_id!=? ORDER BY rowid DESC LIMIT 16
                """, (self.tid, self.turn))]
            self.pending_scopes = db.execute("""SELECT count(*) FROM agent_items WHERE task_id=?
                AND kind='scopes' AND NOT json_extract(body,'$.confirmed')""", (self.tid,)).fetchone()[0]
            self.pending_drafts = db.execute("""SELECT count(*) FROM agent_items WHERE task_id=?
                AND kind='drafts' AND json_extract(body,'$.status')='draft'""", (self.tid,)).fetchone()[0]
        intent = self.inputs["intent"]
        self.only = intent == "analyze" or (intent == "auto" and bool(_ONLY.search(prompt)) and not _STAGED.search(prompt))
        # Only an explicit artifact decision fixes the next tool. Legacy client intent is a hint.
        decision = any(self.inputs.get(k) for k in ("scope_id", "acknowledged", "answer"))
        self.force = _TOOLS.get(intent) if decision else None
        # Decisions reuse the original inputs, but must not trigger another paid review.
        self.parallel_review = bool(self.inputs.get("parallel_review") and self.inputs["origin_turn"] == self.turn)

    def user_prompt(self):
        if self.inputs.get("source_id") and not (self.inputs.get("attached_document")
                or self.inputs.get("design_id") or self.inputs.get("answer")):
            # Old clients sent the document itself as the message.
            return "请根据所附需求文档设计用例。"
        return self.prompt

    def context(self):
        selected = self.inputs.get("design_id") or self.inputs.get("source_id")
        data = {"项目": self.project_name, "任务模式": self.task["mode"], "请求偏好": self.inputs["intent"],
                "历史需求引用": self.history, "待确认范围数": self.pending_scopes,
                "待审核草稿数": self.pending_drafts,
                "待澄清": {n: q["text"] for n, q in enumerate(self.questions, 1)},
                "已选比较范围": self.inputs.get("comparison")}
        if selected:
            data["引用资料"] = self.inputs["requirement"]
            data["历史澄清"] = self.inputs.get("clarifications", [])
        # A delegated cycle advances outside the model graph. Only provide
        # aggregate results, never its target, login, raw evidence or authorization.
        with self.ws.transaction() as db:
            if proposal := chat_cycle.latest(db, self.task):
                data["最近全程测试记录"] = proposal.get("summary", "尚未授权执行")
        project_context.add_context(data, self.inputs)
        return encode(data)

    def tools(self):
        @tool
        def recall_task(query: str) -> str:
            """在当前任务中按原词或轮次 ID 找回原文，供追问、纠偏或续接；不会修改任务。"""
            term = query.strip()[:200]
            if not term:
                return "请输入要查找的词或轮次 ID。"
            with self.ws.transaction() as db:
                check_current(db, self.task)
                rows = db.execute("""SELECT m.turn_id,m.role,substr(coalesce(
                    CASE WHEN m.role='assistant' THEN json_extract(w.progress,'$.test_proposal.summary') END,
                    m.content),1,1400) AS message,
                    CASE WHEN m.role='user' THEN substr(json_extract(w.inputs,'$.requirement'),1,1800) END AS source
                    FROM agent_messages m LEFT JOIN agent_work w ON w.turn_id=m.turn_id AND w.task_id=m.task_id
                    WHERE m.task_id=? AND m.turn_id!=? AND (m.turn_id=? OR instr(m.content,?)>0 OR
                    (m.role='user' AND instr(json_extract(w.inputs,'$.requirement'),?)>0))
                    ORDER BY m.rowid DESC LIMIT 4""", (self.tid, self.turn, term, term, term))
                return encode([dict(r) for r in rows])

        @tool
        def draft_requirement(content: str) -> str:
            """仅当本轮用户明确要求编写、整理或保存独立需求文档时调用。传完整正文（最多 16000 字），不确认需求或用例。"""
            return self.execute("requirement", rule=content)

        @tool
        def design_tests(requirement_turn: str = "", additional_rule: str = "") -> str:
            """按需求生成草稿。用户指代之前给出的需求时，传历史需求的 turn_id；若本轮补充规则，additional_rule 必须逐字引用本轮原话。"""
            return self.execute("design", reference=requirement_turn, rule=additional_rule)

        @tool
        def analyze_changes() -> str:
            """仅比较本任务选定的代码并保存分级回归建议，不生成用例。"""
            return self.execute("analyze")

        @tool
        def supplement_tests() -> str:
            """仅当明确要求根据变更补齐用例时使用。先分析代码与回归范围，再按用户规则准备草稿。"""
            return self.execute("supplement")

        @tool
        def answer_question(number: int) -> str:
            """用户在本轮回答了某个待澄清项。指定其序号，仅补这一项，不能代用户作答。"""
            return self.execute("answer", number)

        available = [design_tests, analyze_changes, supplement_tests, draft_requirement]
        if self.force:
            return [t for t in available if t.name == self.force]
        if self.only:
            return [analyze_changes, recall_task]
        if self.questions:
            available.append(answer_question)
        return [*available, recall_task]

    def execute(self, intent, number=0, reference="", rule=""):
        with self.lock:
            if "receipt" in self.progress:
                return self.progress["receipt"]
            try:
                receipt = self._execute(intent, number, reference, rule)
                if intent == "requirement":
                    node_output.publish("artifact.updated", "已将需求草稿保存到需求库，等待核对。",
                                        detail=f"正文共 {len(rule.strip())} 个字符")
                return receipt
            except Conflict as exc:
                raise provider.ModelError(str(exc)) from None

    def _execute(self, intent, number, reference, rule):
        with self.ws.transaction(write=True) as db:
            check_current(db, self.task)
            if intent == "requirement":
                if self.only or self.force or self.progress.get("operation"):
                    raise Conflict("本轮已有指定操作，请另发消息整理需求。")
                text = rule.strip()
                if not text or len(text) > 16000:
                    raise Conflict("需求正文不能为空，最多 16000 个字符。")
                _check_version(db, self.task, self.inputs)
                # Publish only a draft. The source, receipt and draft commit together
                # so a resumed tool call cannot produce a second library entry.
                identifier = new_id()
                db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES(?,?,?,'draft')",
                           (identifier, self.task["project_id"], text))
                self.progress.update(operation=intent, requirement_id=identifier)
                return self._finish(db, "需求草稿已保存到本项目的需求库，请核对内容。\n\n" + text)
            if not self.progress.get("operation"):
                if intent == "design" and reference and not (self.inputs.get("design_id") or self.inputs.get("source_id")):
                    if reference == self.turn or self.force:
                        raise Conflict("请使用本轮固定的需求输入。")
                    prior, progress = items.work(db, self.tid, reference)
                    if identifier := progress.get("requirement_id"):
                        draft = one(db, "SELECT requirement,revision FROM designs WHERE id=? AND project_id=?",
                                    identifier, self.task["project_id"])
                        prior.update(requirement=draft["requirement"], design_id=identifier,
                                     design_revision=draft["revision"], clarifications=[])
                        prior.pop("source_id", None)
                    # Only carry facts, never replay approvals, comparison targets or old scope decisions.
                    for field in ("requirement", "origin_turn", "design_id", "design_revision", "source_id",
                                  "clarifications", "answer", "question"):
                        if field in prior:
                            self.inputs[field] = prior[field]
                    db.execute("UPDATE agent_work SET inputs=? WHERE turn_id=?", (encode(self.inputs), self.turn))
                if intent == "design" and rule:
                    if self.force or rule not in self.prompt:
                        raise Conflict("新增规则必须直接引用本轮输入。")
                    if rule not in self.inputs["requirement"]:
                        self.inputs.setdefault("clarifications", []).append({"questions": [], "answer": rule})
                        db.execute("UPDATE agent_work SET inputs=? WHERE turn_id=?", (encode(self.inputs), self.turn))
                if intent == "answer":
                    if not 1 <= number <= len(self.questions):
                        return "请在对应的待澄清卡片补充业务规则。"
                    qid = self.questions[number - 1]["id"]
                    q, origin = items.get(db, self.tid, "questions", qid)
                    base, _ = items.work(db, self.tid, origin)
                    base.pop("scope_id", None)
                    base.pop("acknowledged", None)
                    answers = db.execute("""SELECT i.body FROM agent_items i JOIN agent_work w ON w.turn_id=i.turn_id
                        WHERE i.task_id=? AND i.kind='questions' AND json_extract(i.body,'$.answer')!=''
                        AND json_extract(w.inputs,'$.origin_turn')=? ORDER BY i.rowid""",
                        (self.tid, base.get("origin_turn", origin)))
                    notes = list(base.get("clarifications", []))
                    for raw, in answers:
                        entry = json.loads(raw)
                        note = {"questions": [entry["text"]], "answer": entry["answer"]}
                        if note not in notes:
                            notes.append(note)
                    base["clarifications"] = notes
                    base.update(question=q["text"], answer=self.prompt, intent="design")
                    if self.inputs.get("resources"):
                        base["resources"] = self.inputs["resources"]
                    self.inputs = base
                    q["answer"] = self.prompt
                    items.update(db, self.tid, qid, q)
                    db.execute("UPDATE agent_work SET inputs=? WHERE turn_id=?", (encode(base), self.turn))
                self.progress["operation"] = intent
                _save(db, self.task, self.progress)
            intent = self.progress["operation"]
            _check_version(db, self.task, self.inputs)
        report = None
        requires = ()
        if intent in ("analyze", "supplement"):
            with node_output.activity("tool", "比较代码与分析回归范围") as activity:
                options = self._comparison_options()
                try:
                    report = self._compare(options)
                except agent_regression.ChangeConfirmation as exc:
                    with self.ws.transaction(write=True) as db:
                        # The next turn contains the confirmation, not the original branch/commit names.
                        self.inputs["comparison"] = options
                        db.execute("UPDATE agent_work SET inputs=? WHERE task_id=? AND turn_id=?",
                                   (encode(self.inputs), self.tid, self.turn))
                        items.put(db, self.task, "warning", text=str(exc), intent=intent)
                        receipt = self._finish(db, "比较依据变化，已暂停。请核对变化后点击确认。")
                    node_output.publish("artifact.updated", receipt)
                    activity.waiting("等待确认比较依据")
                    return receipt
            requires = (activity.identifier,)
        if intent != "analyze":
            self._design(report, requires=requires)
        with self.ws.transaction(write=True) as db:
            rows = db.execute("""SELECT kind,body FROM agent_items WHERE turn_id=? ORDER BY rowid""", (self.turn,))
            summary = {"任务仍待澄清": [q["text"] for q in _open_questions(db, self.tid)],
                       "新增草稿": [], "候选修订": [], "可复用": []}
            for kind, raw in rows:
                body = json.loads(raw)
                if kind == "drafts":
                    if "original" in body:
                        summary["候选修订"].append({"原用例": body["point"], "新依据": body["source"],
                                                    "原因": body["reason"]})
                    else:
                        summary["新增草稿"].append(body["content"]["title"])
                elif kind == "scopes" and not body["confirmed"]:
                    summary["需确认测试点"] = [p["title"] for p in body["points"]]
                elif kind == "reuse":
                    summary["可复用"].append(body["title"])
            if report:
                summary["影响"] = report["evidence"]
                summary["回归建议摘要"] = [
                    {k: c[k] for k in ("title", "priority", "reason", "revision", "confirmed")}
                    for c in report["recommendations"][:8]]
            return self._finish(db, encode(summary))

    def _finish(self, db, message):
        self.progress["receipt"] = message
        _save(db, self.task, self.progress)
        return message

    def response(self, answer):
        """Do not let free text declare a proposal approved or clear outstanding work."""
        saved = self.progress.get("receipt")
        if not saved:
            return answer
        if not saved.startswith("{"):
            return saved
        data = json.loads(saved)
        if "任务仍待澄清" not in data:
            return answer
        lines = []
        if "影响" in data:
            lines.append(data["影响"]["summary"])
            lines.append("回归优先级是建议，不代表用例已执行或业务已覆盖。")
        for label in ("需确认测试点", "新增草稿", "可复用", "候选修订", "任务仍待澄清"):
            entries = data.get(label) or []
            if entries:
                titles = [entry["原因"] if isinstance(entry, dict) else entry for entry in entries]
                lines.append(f"**{label}（{len(entries)}）**\n" + "\n".join("- " + t for t in titles))
        if data["候选修订"] or data["新增草稿"]:
            lines.append("请在下方审阅草稿。用例库会同步显示草稿，确认后才成为已确认版本。")
        return "\n\n".join(lines) or answer

    def _comparison_options(self):
        if self.inputs.get("comparison"):
            return self.inputs["comparison"]
        targets = [r for r in self.inputs.get("resources", ()) if r["kind"] in ("code", "report")]
        if len(targets) > 1:
            raise Conflict("本轮引用了多份代码或回归资料，请在比较范围中指定一项。")
        if targets and targets[0]["kind"] == "report":
            return {"report_id": targets[0]["id"]}
        # Only the current user's words can select a branch or commit, never quoted materials.
        message = self.prompt if self.inputs.get("resources") else self.inputs["requirement"]
        if targets:
            root = targets[0]["id"]
            return {**_comparison_scope(self.ws, self.task, message, {"kind": "workspace"}, root), "root_id": root}
        return _comparison_scope(self.ws, self.task, message, (self.previous or {}).get("options", {}))

    def _compare(self, options):
        self.emit("compare", "核对授权目录、代码差异和历史用例")
        previous = self.previous
        if agent_regression.current(self.ws, self.task, options, previous):
            self.on_root(previous["root_id"])
            node_output.publish("artifact.updated", "已复用当前回归报告", detail=previous["summary"])
            return previous
        report = agent_regression.compare(self.ws, self.task, options, previous,
                                          acknowledged=self.inputs.get("acknowledged", False))
        self.on_root(report["root_id"])
        selected = {(r["case_id"], r["revision"]) for r in previous["recommendations"]
                    if r["case_id"] in previous["selected"]} if previous else set()
        report.update(options=options, selected=[r["case_id"] for r in report["recommendations"]
                                                if (r["case_id"], r["revision"]) in selected])
        with self.ws.transaction(write=True) as db:
            check_current(db, self.task)
            for recommendation in report["recommendations"]:
                ref = one(db, """SELECT c.number,p.design_id FROM cases c JOIN points p ON p.id=c.point_id
                               JOIN designs d ON d.id=p.design_id WHERE c.id=? AND d.project_id=?""",
                          recommendation["case_id"], self.task["project_id"])
                recommendation.update(design_id=ref["design_id"], number=ref["number"])
            old = db.execute("""SELECT id FROM agent_items WHERE kind='reports' AND task_id=?
                AND json_extract(body,'$.report_id')=?""", (self.tid, report["report_id"])).fetchone()
            if old:
                items.update(db, self.tid, old["id"], report)
            else:
                items.put(db, self.task, "reports", **report)
            db.execute("DELETE FROM agent_items WHERE task_id=? AND kind='warning'", (self.tid,))
            self.progress["report_id"] = report["report_id"]
            _save(db, self.task, self.progress)
        self.emit("compare", report["summary"])
        recommendations = report["recommendations"]
        node_output.publish("artifact.updated", f"已保存回归报告，含 {len(recommendations)} 条回归建议",
                            detail=_preview(recommendations))
        self.previous = report
        return report

    def _design(self, report, *, requires=()):
        inputs, progress = self.inputs, self.progress
        key = self.resolve_key("generator")
        context = {"report": report["evidence"]} if report else {}
        project_context.add_context(context, inputs)
        requirement = inputs["requirement"]
        if inputs.get("clarifications"):
            requirement += "\n" + "\n".join(" / ".join(d.get("questions", [])) + "：" + d["answer"]
                for d in inputs["clarifications"] if d.get("answer"))
        if "points" in progress:
            case_output.resume_pending(self.ws, self.task)
        elif inputs.get("scope_id"):
            with node_output.activity("generator", "接收已确认的测试范围", requires=requires) as scope_node:
                revisions = []
                with self.ws.transaction(write=True) as db:
                    check_current(db, self.task)
                    scope, origin = items.get(db, self.tid, "scopes", inputs["scope_id"])
                    _, planned = items.work(db, self.tid, origin)
                    proposals = planned.get("proposed_revisions", {})
                    selected = []
                    for index, point in enumerate(scope["points"]):
                        proposal = proposals.get(str(index))
                        if proposal is None:
                            selected.append(point)
                        elif point["included"]:
                            items.put(db, self.task, "drafts", **{**proposal, "point": point["title"]})
                            revisions.append(proposal["content"])
                    progress.update(scope_id=inputs["scope_id"], points=selected, staged=False)
                    _save(db, self.task, progress)
                if revisions:
                    node_output.publish("artifact.updated", f"已保存 {len(revisions)} 条入选的修订草稿",
                                        detail=_preview(revisions))
            requires = (scope_node.identifier,)
            case_output.handoff(self.ws, self.task, scope_node.identifier, "入选修订 · 候选脚本")
        with self.ws.transaction() as db:
            check_current(db, self.task)
            history = agent_cases.history(db, self.task["project_id"], requirement + " " + inputs.get("answer", ""))
        history = project_context.prioritize_cases(inputs, history)
        if "points" not in progress:
            with (node_output.activity("generator", "规划测试点", requires=requires) as activity,
                  node_output.model_call("generator")):
                if not report and not any(r["kind"] in ("code", "report") for r in inputs.get("resources", ())):
                    context["structure"] = _image_matches(self.ws, self.task["project_id"], requirement, self.on_root)
                reference = f"已选取 {len(history)} 条历史用例作为参考" if history else "本轮未选取历史用例"
                self.emit("plan", f"{reference}，正在按需求原文整理测试点和待澄清项")
                plan = agent_generation.plan(self.model, key, self.meter, requirement=requirement,
                    answer=inputs.get("answer", ""), question=inputs.get("question", ""), history=history, context=context)
                self._save_plan(plan, history)
                summary = (f"新增测试点 {len(plan['points'])} 个，建议复用 {len(plan['reuse'])} 条、"
                           f"修订 {len(plan['revisions'])} 条，识别待澄清项 {len(plan['questions'])} 个")
                node_output.publish("artifact.updated", summary, detail=_preview(progress["points"]))
                if progress["staged"] and progress["points"]:
                    activity.waiting("等待确认范围")
                elif not progress["points"] and plan["questions"]:
                    activity.waiting("等待补充澄清项")
            requires = (activity.identifier,)
            case_output.handoff(self.ws, self.task, activity.identifier, "历史用例 · 候选脚本")
        if progress["staged"]:
            return
        points = [p for p in progress["points"] if p["included"]]
        total_batches = (len(points) + BATCH_SIZE - 1) // BATCH_SIZE
        while (start := progress.get("through", 0)) < len(points):
            batch = points[start:start + BATCH_SIZE]
            with self.ws.transaction() as db:
                previous = [Case.model_validate_json(r[0]) for r in db.execute(
                    """SELECT json_extract(body,'$.content') FROM agent_items
                       WHERE task_id=? AND turn_id=? AND kind='drafts' ORDER BY rowid""", (self.tid, self.turn))]
            group = f"第 {start // BATCH_SIZE + 1}/{total_batches} 批"
            with (node_output.activity("generator", f"生成用例 · {group}", requires=requires) as generation,
                  node_output.model_call("generator")):
                span = str(start + 1) if len(batch) == 1 else f"{start + 1} 至 {start + len(batch)}"
                self.emit("generate", f"正在为第 {span} 个测试点生成用例，共 {len(points)} 个测试点")
                results = agent_generation.generate(self.model, key, self.meter, points=batch,
                    context={**context, "history": history, "previous": [c.title for c in previous],
                             "requirement": requirement, "answer": inputs.get("answer", "")})
                drafts = [case for group in results for case in group]
                node_output.publish("progress", "已核对预期结果的需求依据，正在核对重复标题和操作场景")
                try:
                    case_quality.check_batch((Case.model_validate(c) for c in drafts), previous)
                except ValueError as exc:
                    raise provider.ModelError(str(exc) + "，已保留此前的批次。") from None
                with self.ws.transaction(write=True) as db:
                    _check_version(db, self.task, inputs)
                    for point, cases in zip(batch, results, strict=True):
                        for case in cases:
                            items.put(db, self.task, "drafts", point=point["title"], source=point["source"],
                                      content=case, status="draft")
                    progress["through"] = start + len(batch)
                    _save(db, self.task, progress)
                node_output.publish("artifact.updated",
                                    f"本批已保存 {len(drafts)} 条用例草稿，累计完成 {progress['through']}/{len(points)} 个测试点",
                                    detail=_preview(drafts))
            # The next batch consumes previous cases for duplicate detection,
            # but neither batch depends on the other group's candidate script.
            requires = (generation.identifier,)
            case_output.handoff(self.ws, self.task, generation.identifier, f"候选脚本 · {group}")

    def _save_plan(self, plan, history):
        request = self.prompt if self.inputs.get("resources") else self.inputs["requirement"]
        staged = self.task["mode"] == "staged" or bool(_STAGED.search(request))
        points = [dict(p, included=True) for p in plan["points"]]
        known = {c["case_id"]: c for c in history}
        with self.ws.transaction(write=True) as db:
            _check_version(db, self.task, self.inputs)
            questions = {q["text"] for q in _open_questions(db, self.tid)}
            for text in plan["questions"]:
                if text not in questions:
                    items.put(db, self.task, "questions", text=text, answer="")
            for reuse in plan["reuse"]:
                case = known[reuse["case_id"]]
                items.put(db, self.task, "reuse", title=case["content"]["title"], revision=case["revision"],
                          design_id=case["design_id"], confirmed=case["confirmed"], **reuse)
            for revision in plan["revisions"]:
                case = known[revision["case_id"]]
                proposal = dict(point=case["content"]["title"], revision=case["revision"],
                                original=case["content"], design_id=case["design_id"], status="draft", **revision)
                if staged:
                    self.progress.setdefault("proposed_revisions", {})[str(len(points))] = proposal
                    points.append({"title": "修订：" + proposal["point"], "source": proposal["source"], "included": True})
                else:
                    items.put(db, self.task, "drafts", **proposal)
            if points:
                self.progress["scope_id"] = items.put(db, self.task, "scopes", points=points, confirmed=not staged,
                                                     automatic=not staged)
            self.progress.update(points=points, staged=staged)
            _save(db, self.task, self.progress)
