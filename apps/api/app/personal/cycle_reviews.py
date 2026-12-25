"""Optional read-only, concurrent reviews of anonymous functional check outcomes."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from . import model_logs, node_output, provider
from .storage import encode, new_id

_ROLES = (
    ("失败归因复核", "区分断言失败、未验证与尚未执行的步骤。指出建议核对的用例序号和证据缺口，不能猜测根因。"),
    ("回归覆盖复核", "关注优先回归项、未覆盖步骤及通过与失败并存的用例。列出建议复查的范围及顺序。"),
)
_RULES = (
    "你是 nasus 的只读测试复核员。以下是本轮按授权顺序匿名编号的执行状态，步骤顺序从 1 开始。"
    "passed 表示通过，failed 表示断言不符，unverified 表示未验证。"
    "browser 为浏览器操作与断言，http 为接口测试。分别核对两种执行方式的证据。"
    "只给出简短中文建议，不输出思考过程，不调用工具，不宣称已处理缺陷、执行操作或批准准出。"
)


def _summary(cycle, run):
    # Never include identifiers, targets, request bodies, descriptions, free text
    # or values from assertions. Even imported case numbers can contain user data.
    def status(item):
        value = item.get("status")
        return value if value in ("passed", "failed") else "unverified"

    results = {}
    for result in run["results"]:
        cid = result["case_id"]
        results[cid] = {} if cid in results else result
    records = []
    for i, case in enumerate(cycle["cases"], 1):
        current = results.get(case["case_id"], {})
        mode = "browser" if case.get("auto_ui") or (case["steps"] and case["steps"][0].get("method") == "UI") else "http"
        records.append(dict(index=i, mode=mode, priority=case["case_id"] in run.get("priority", []),
                            planned=len(case["steps"]), status=status(current),
                            assertions=[status(s) for s in current.get("steps", [])]))
    return encode(dict(total=len(records), counts=Counter(r["status"] for r in records), cases=records))


def review(ws, cycle: dict, run: dict, emit: Callable) -> list[str]:
    if not cycle.get("parallel_review"):
        return []
    summary = _summary(cycle, run)

    def analyst(job):
        label, instruction = job
        identifier = new_id()

        def send(**fields):
            fields.update(activity_id=identifier, parent_activity_id=run["id"], role="analyst", label=label)
            emit(**fields)

        def failed(message):
            send(kind="activity.failed", text=message)
            return f"{label} · {message}"

        send(kind="activity.started", text="复核匿名执行摘要，仅提供建议")
        send(kind="activity.dependencies", text="依赖执行结果归类",
             detail=encode({"requires": [run["triage_id"]]}))
        try:
            from . import agent_model, agent_service
            reference = cycle["_model"]
            with ws.transaction() as db:
                model = agent_service.load_model(db, reference)
            # The OS credential prompt and HTTP request must not hold a transaction.
            key = ws.model_keys.get(reference)
            if not key and not model.is_local:
                raise ValueError
        except Exception:
            return failed("分析模型或本机凭据不可用，已跳过本项复核。")

        recorder = node_output.Recorder(identifier, send)
        recorder.protect(key)
        body = {"messages": [{"role": "system", "content": _RULES + instruction},
                             {"role": "user", "content": summary}], "max_tokens": 768}
        try:
            with (recorder.bind(), node_output.message() as output,
                  model_logs.bind(ws, source="cycle", project_id=cycle.get("project_id", ""),
                                  task_id=cycle.get("id", ""), turn_id=run["id"], run_id=run["id"],
                                  activity_id=identifier, model_id=reference, role="analyst", label=label)):
                reply = agent_model._complete(model, key, body, role="analyst")
                text = recorder.safe(reply.text).strip()
                if reply.tool_calls or not text:
                    model_logs.failure("review", "未取得有效的只读复核建议。")
                    return failed("未取得有效的只读复核建议，未自动重发。")
                output.complete(text)
        except provider.ModelError as error:
            if error.unknown:
                return failed("复核请求结果未知，可能已计费，未自动重发。")
            return failed("分析模型未返回有效复核建议，未自动重发。")
        except Exception:
            return failed("本项复核中断，未自动重发。")
        send(kind="activity.completed", text="已完成只读复核")
        return f"{label} · {text}"

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="nasus-cycle-review") as pool:
        return list(pool.map(analyst, _ROLES))
