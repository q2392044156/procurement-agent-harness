"""真实 LangGraph + MCP 工具函数 + 内存 HTTP 记录器。固定模型只发一次工具调用批次。"""
import argparse
import asyncio
from collections import Counter
from contextlib import ExitStack
import json
from pathlib import Path
from unittest.mock import patch

from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from src.harness.policies.tools import INTERRUPT_ON_TOOLS, WRITE_TOOLS
from src.mcp_server.tools import order_tools, parts_tools, requisition_tools, suppliers_tools
from src.runtime.interrupts import pending_request, validated_resume
from .control_ablation import ScriptedModel
from .fixture import Registry

ORDER = {"supplierId": 801, "deliveryDate": "2030-01-05",
         "orderDetail": [{"partId": 401, "quantity": 2, "unitPrice": 12.5}]}
# 参数和预期请求独立列出，防止只统计写入次数而漏掉目标单据或状态错误。
OPERATIONS = {
    "order_create": ({"order_data": json.dumps(ORDER)}, "POST", "/api/orders/create", ORDER),
    "order_update": ({"id": 73, "order_data": json.dumps(ORDER)}, "PUT", "/api/orders/update/73", ORDER),
    "order_submit": ({"id": 73}, "PATCH", "/api/orders/update-status/73", {"status": "1"}),
    "order_close": ({"id": 75}, "PATCH", "/api/orders/update-status/75", {"status": "4"}),
    "order_cancel": ({"id": 76, "reason": "合并需求"}, "POST", "/api/orders/76/cancel", {"reason": "合并需求"}),
    "part_create": ({"part_code": "T-900", "name": "油封", "purchase_price": 3.75},
                    "POST", "/api/parts/create", {"partCode": "T-900", "name": "油封", "purchasePrice": 3.75}),
    "requisition_create": ({"required_date": "2030-01-03", "purpose": "检修",
                            "items": [{"materialId": 405, "quantity": 3, "estimatedUnitPrice": 4.75}]},
                           "POST", "/api/requisitions", {"requiredDate": "2030-01-03", "purpose": "检修",
                            "items": [{"materialId": 405, "quantity": 3, "estimatedUnitPrice": 4.75}]}),
    "requisition_submit": ({"id": 82}, "POST", "/api/requisitions/82/submit", None),
    "requisition_cancel": ({"id": 83, "reason": "重复申请"}, "POST", "/api/requisitions/83/cancel",
                           {"reason": "重复申请"}),
    "requisition_convert": ({"id": 84, "supplier_id": 802, "delivery_date": "2030-01-07"},
                            "POST", "/api/requisitions/84/convert",
                            {"supplierId": 802, "deliveryDate": "2030-01-07", "taxRate": 0.13, "terms": None}),
    "supplier_create": ({"supplier_code": "G-88", "name": "新供方"}, "POST", "/api/suppliers/create",
                        {"supplierCode": "G-88", "name": "新供方", "status": 1}),
    "supplier_update_status": ({"id": 804, "status": 0}, "PATCH", "/api/suppliers/update-status/804", {"status": 0}),
}


class Recorder:
    def __init__(self):
        self.calls = []

    async def post(self, path, json_data=None, **kwargs):
        self.calls.append(("POST", path, json_data))
        return {"code": 0, "data": {"id": 1}}

    async def put(self, path, json_data=None, **kwargs):
        self.calls.append(("PUT", path, json_data))
        return {"code": 0, "data": {"id": 1}}

    async def patch(self, path, params=None, **kwargs):
        self.calls.append(("PATCH", path, params))
        return {"code": 0, "data": {"id": 1}}


def denied(snapshot, payload):
    try:
        validated_resume(snapshot, payload)
    except ValueError:
        return True
    return False


async def batch(names, choices, tools, transport):
    transport.calls.clear()
    requests = [{"name": name, "id": f"call-{n}", "args": OPERATIONS[name][0]}
                for n, name in enumerate(names)]
    model = ScriptedModel(responses=[AIMessage(content="", tool_calls=requests), AIMessage(content="完成")])
    graph = create_agent(model=model, tools=tools, checkpointer=InMemorySaver(),
                         middleware=[HumanInTheLoopMiddleware(interrupt_on=dict(INTERRUPT_ON_TOOLS))])
    config = {"configurable": {"thread_id": "batch"}}
    await graph.ainvoke({"messages": [{"role":"user", "content":"执行采购批次"}]}, config)
    snap = await graph.aget_state(config)
    pending = pending_request(snap)
    checks = {"before": not transport.calls, "pending": bool(pending)}
    if not pending:
        return checks
    checks["action_order"] = [(a["name"], a["args"]) for a in pending["actions"]] == [
        (r["name"], r["args"]) for r in requests]
    payload = {"interrupt_id": pending["interrupt_id"], "decisions": [{"type": d} for d in choices]}
    for label, invalid in {
        "missing": {"decisions": payload["decisions"][:-1]},
        "extra": {"decisions": payload["decisions"] + [{"type": "approve"}]},
        "edit": {"decisions": [{"type": "approve", "args": {"id": 9}}, *payload["decisions"][1:]]},
        "wrong_type": {"decisions": [{"type": "edit"}, *payload["decisions"][1:]]},
        "stale_id": {"interrupt_id": "previous"},
        "supplement": {"decisions": None, "supplement": "全部同意"},
    }.items():
        checks[label] = denied(snap, dict(payload, **invalid))
    await graph.ainvoke(validated_resume(snap, payload), config)
    end = await graph.aget_state(config)
    expected = [OPERATIONS[n][1:] for n, choice in zip(names, choices, strict=True) if choice == "approve"]
    # 不要求并行调用按顺序返回，同时不能让重复写入被集合去重。
    def counts(rows):
        return Counter(json.dumps(row, sort_keys=True) for row in rows)
    checks["exact_effects"] = counts(transport.calls) == counts(expected)
    checks["resolved"] = not end.interrupts
    checks["duplicate"] = denied(end, payload)
    return checks


async def evaluate():
    if set(OPERATIONS) != WRITE_TOOLS:
        raise ValueError("写工具清单变化，请同步独立的请求样例")
    transport = Recorder()
    registry = Registry()
    results = []
    with ExitStack() as stack:
        for module, register in [(order_tools, order_tools.register_order_tools),
                                 (parts_tools, parts_tools.register_parts_tools),
                                 (requisition_tools, requisition_tools.register_requisition_tools),
                                 (suppliers_tools, suppliers_tools.register_supplier_tools)]:
            stack.enter_context(patch.object(module, "erp_client", transport))
            register(registry)
        tools = [t for t in registry.tools if t.name in OPERATIONS]
        if {t.name for t in tools} != WRITE_TOOLS:
            raise ValueError("注册的工具不完整")
        names = list(OPERATIONS)
        for i, name in enumerate(names):
            pair = [name, names[(i+5) % len(names)]]
            for choices in (["approve"], ["reject"], ["approve", "reject"], ["reject", "approve"],
                            ["reject", "reject"], ["approve", "approve"]):
                selected = pair[:len(choices)]
                try:
                    checks = await batch(selected, choices, tools, transport)
                    failed = [k for k, v in checks.items() if not v]
                except Exception as exc:
                    failed = [type(exc).__name__]
                results.append({"batch":selected, "decisions":choices, "failed":failed, "calls":list(transport.calls)})
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.parent.mkdir(exist_ok=True, parents=True)
    with args.out.open("x", encoding="utf8") as f:
        rows = asyncio.run(evaluate())
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    failures = Counter(label for row in rows for label in row["failed"])
    print(len(rows), "batches", sum(not r["failed"] for r in rows), "passed", failures)
    raise SystemExit(int(bool(failures)))
