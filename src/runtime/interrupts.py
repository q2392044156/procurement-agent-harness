"""Bind approval to the exact persisted graph checkpoint, including its arguments."""
from hashlib import sha256
import json

from langgraph.types import Command
from src.harness.policies.approval import decision_for


def pending_request(snapshot):
    if not snapshot or not snapshot.interrupts:
        return None
    # 并行分支可能同时挂起。每次只展示一个，恢复时再用它的原始 ID 定位分支。
    item = snapshot.interrupts[0]
    value = item.value
    checkpoint = snapshot.config["configurable"]["checkpoint_id"]
    # 把检查点和操作参数一起纳入前端确认标识，避免旧页面误批同一会话里的新操作。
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
    response = decision_for(pending, payload)
    return Command(resume={snapshot.interrupts[0].id: response})
