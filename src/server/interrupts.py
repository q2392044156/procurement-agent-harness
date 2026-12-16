"""Bind approval to the exact persisted graph checkpoint, including its arguments."""
from hashlib import sha256
import json

from langgraph.types import Command


def pending_request(snapshot):
    if not snapshot or not snapshot.interrupts:
        return None
    # Parallel branches are resolved one at a time by LangGraph interrupt id.
    item = snapshot.interrupts[0]
    value = item.value
    checkpoint = snapshot.config["configurable"]["checkpoint_id"]
    ref = json.dumps([checkpoint, item.id, value], sort_keys=True, ensure_ascii=False)
    key = sha256(ref.encode()).hexdigest()
    if value.get("type") == "order_info_request":
        return {"interrupt_id": key, "interrupt_type": "order_info_supplement",
                "message": value.get("message", ""), "missing_fields": value.get("missing_fields", []),
                "extracted_data": value.get("current_data", {})}
    actions = value.get("action_requests")
    if not actions:
        raise ValueError("未知中断类型，已停止执行")
    return {"interrupt_id": key, "interrupt_type": "hitl_approval",
            "actions": actions, "tool_name": actions[0]["name"],
            "tool_args": actions[0]["args"], "order_data": actions[0]["args"]}


def validated_resume(snapshot, payload):
    pending = pending_request(snapshot)
    if not pending or payload.get("interrupt_id") != pending["interrupt_id"]:
        raise ValueError("确认已失效，请重新加载会话")
    if pending["interrupt_type"] == "order_info_supplement":
        text = payload.get("supplement")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("缺少补充信息")
        response = {"supplement": text}
    else:
        decisions = payload.get("decisions")
        if (not isinstance(decisions, list) or len(decisions) != len(pending["actions"])
                or any(d not in ({"type": "approve"}, {"type": "reject"}) for d in decisions)):
            raise ValueError("请逐项批准或拒绝待确认的操作")
        response = {"decisions": decisions}
    return Command(resume={snapshot.interrupts[0].id: response})
