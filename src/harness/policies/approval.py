"""Only accept decisions for the current checkpoint, without tool argument edits."""


def decision_for(pending, payload):
    if not pending or payload.get("interrupt_id") != pending["interrupt_id"]:
        raise ValueError("确认已失效，请重新加载会话")
    if pending["interrupt_type"] == "order_info_supplement":
        text = payload.get("supplement")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("缺少补充信息")
        response = {"supplement": text}
    else:
        # 决策与待确认操作按位置一一对应。整项比对也会拒绝夹带新工具参数的请求。
        decisions = payload.get("decisions")
        if (not isinstance(decisions, list) or len(decisions) != len(pending["actions"])
                or any(d not in ({"type": "approve"}, {"type": "reject"}) for d in decisions)):
            raise ValueError("请逐项批准或拒绝待确认的操作")
        response = {"decisions": decisions}
    return response
