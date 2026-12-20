"""Validated test-point scope and independently recoverable generation batches."""
from __future__ import annotations

import json

from pydantic import Field

from .case_quality import check_batch, group_readback
from .design import Case, Contract, GENERATE, REVIEW, Text
from .storage import Conflict, encode, enqueue, insert_case, new_id, one, transition

BATCH_SIZE = 3
OUTLINE = (
    '仅设计测试点，不要生成用例。格式 {"points":[{"title":"要验证的具体行为","criteria":[1]}]}。'
    "criteria 是对应条件编号的整数数组。从 1 开始，必须覆盖全部条件且不得越界。"
    "合并同一行为的重复条件，标题简洁且互不重复，不超过 20 个测试点。"
)
BATCH = (
    '仅为本批次 points 中的测试点生成手工测试用例。返回 {"items":[{"number":1,'
    '"cases":[{"title":"用例标题","precondition":"前置条件","steps":[{"action":"操作及具体输入",'
    '"expected":"可观察的预期"}]}]}]}。number 必须原样使用本批次给出的整数编号，不能重新编号。'
    "每个编号正好一项，每项 1 到 3 条互不重复的用例，每步都要有预期。"
    "仅依据对应的条件，不引入未选择的测试点、额外角色、字段和规则。"
    "若有 background，它只用于理解共享前置条件、测试数据和范围，不要为其他条件生成用例。"
    "不得编造订单状态等业务枚举。条件未指定具体值时使用通称。"
    "严格遵守 JSON：每个 case 只能有 title、precondition、steps 三个键。"
    "expected 只能放在 steps 的每一步内，禁止附加用例级 expected、编号、优先级或其他字段。"
)
PROMPTS = {"review": (REVIEW, 1800), "outline": (OUTLINE, 3000),
           "generate": (GENERATE, 5600), "batch": (BATCH, 5600)}


class ScopePoint(Contract):
    title: Text
    criteria: list[int] = Field(min_length=1, max_length=20)
    included: bool = True


class Outline(Contract):
    points: list[ScopePoint] = Field(min_length=1, max_length=24)

    def validate_links(self, count: int, *, generated=False):
        allowed = set(range(1, count + 1))
        links = set()
        titles = set()
        for point in self.points:
            if not set(point.criteria) <= allowed or len(set(point.criteria)) != len(point.criteria):
                raise Conflict("请检查测试点关联的条件编号。")
            if point.included:
                if point.title in titles:
                    raise Conflict("请为选中的测试点使用不同标题。")
                titles.add(point.title)
                links.update(point.criteria)
        if generated and (links != allowed or len(titles) != len(self.points)):
            raise ValueError("模型遗漏了需求条件")


class BatchItem(Contract):
    number: int
    cases: list[Case] = Field(min_length=1, max_length=10)


class Batch(Contract):
    items: list[BatchItem] = Field(min_length=1, max_length=BATCH_SIZE)


def set_outline(db, identifier, scope: Outline, confirm: bool):
    item = one(db, "SELECT criteria FROM designs WHERE id=?", identifier)
    criteria = json.loads(item["criteria"])
    scope.validate_links(len(criteria))
    if confirm and not any(p.included for p in scope.points):
        raise Conflict("请至少选择一个测试点。")
    db.execute("UPDATE designs SET scope=?, scope_confirmed=? WHERE id=?",
               (encode([p.model_dump() for p in scope.points]), confirm, identifier))
    if not confirm:
        transition(db, identifier, "scope")


def schedule_batch(db, identifier, model_id):
    item = one(db, "SELECT * FROM designs WHERE id=?", identifier)
    if not item["scope_confirmed"]:
        raise Conflict("尚未确认范围。")
    scope = json.loads(item["scope"])
    included = [p for p in scope if p["included"]]
    completed = one(db, "SELECT count(*) FROM points WHERE design_id=?", identifier)[0]
    pending = included[completed:completed + BATCH_SIZE]
    if not pending:
        transition(db, identifier, "ready")
        return None
    criteria = json.loads(item["criteria"])
    inputs = {"points": [{"number": i, "title": p["title"],
                          "conditions": [criteria[n - 1] for n in p["criteria"]]}
                         for i, p in enumerate(pending, completed + 1)]}
    # Shared setup can be absent from the verbatim acceptance criteria. Never
    # reintroduce the full requirement after a point was deleted or deselected.
    original = one(db, """SELECT reply FROM jobs WHERE design_id=? AND phase='outline'
                          AND state='done' ORDER BY rowid DESC LIMIT 1""", identifier)
    links = [p["criteria"] for p in json.loads(original["reply"])["points"]]
    if len(included) == len(scope) and [p["criteria"] for p in scope] == links:
        inputs["background"] = [item["requirement"], *(d["answer"] for d in json.loads(item["dialogue"]))]
    return enqueue(db, identifier, "batch", model_id, inputs)


def receive_outline(db, job):
    scope = Outline.model_validate_json(job["reply"])
    scope.validate_links(len(json.loads(job["input"])["criteria"]), generated=True)
    item = one(db, "SELECT mode FROM designs WHERE id=?", job["design_id"])
    auto = item["mode"] == "auto"
    set_outline(db, job["design_id"], scope, auto)
    if auto:
        schedule_batch(db, job["design_id"], job["model_id"])


def receive_batch(db, job):
    batch = Batch.model_validate_json(job["reply"])
    expected = json.loads(job["input"])["points"]
    by_number = {x.number: [group_readback(c) for c in x.cases] for x in batch.items}
    if len(by_number) != len(batch.items) or sorted(by_number) != [p["number"] for p in expected]:
        raise ValueError("回复未对应本批次编号")
    item = one(db, "SELECT scope FROM designs WHERE id=?", job["design_id"])
    included = [p for p in json.loads(item["scope"]) if p["included"]]
    previous = db.execute("""SELECT r.content FROM revisions r
                             JOIN cases c ON c.id=r.case_id JOIN points p ON p.id=c.point_id
                             WHERE p.design_id=? AND r.revision=1""", (job["design_id"],))
    check_batch((c for group in by_number.values() for c in group),
                [Case.model_validate_json(row[0]) for row in previous])
    for number in sorted(by_number):
        point = included[number - 1]
        pid = new_id()
        db.execute("INSERT INTO points VALUES(?,?,?,?,?)",
                   (pid, job["design_id"], job["id"], point["title"], encode(point["criteria"])))
        for case in by_number[number]:
            insert_case(db, pid, case)
    schedule_batch(db, job["design_id"], job["model_id"])
