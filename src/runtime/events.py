"""Translate LangGraph streams to progress events. Draft text never leaves the graph."""
from datetime import datetime
import json
import uuid

# 评审 grader 的结构化输出走工具调用（langchain ToolStrategy），属于内部机制，
# 不能作为业务工具事件出现在前端。
_INTERNAL_TOOL_NAMES = frozenset({"GraderResponse"})


def _is_internal_tool(namespace, name: str | None = None) -> bool:
    """判断是否是内部（评审/路由）产生的工具事件。"""
    if name and name in _INTERNAL_TOOL_NAMES:
        return True
    return any("rubric_grader" in str(part) for part in (namespace or ()))


# 只有模型自己说的话才推给前端。human / system 消息是内部注入的提示词与评审反馈
# （rubric middleware 会追加一段 "Address every failing criterion…"），tool 消息
# 走 tool_result 事件，它们都不该出现在助手气泡里。
_USER_FACING_MESSAGE_TYPES = frozenset({"ai", "AIMessageChunk", "AIMessage"})


def visible_text_content(token) -> str:
    """返回可以当作助手正文流式输出的文本，内部消息一律返回空串。"""
    if getattr(token, "type", "") not in _USER_FACING_MESSAGE_TYPES:
        return ""
    content = getattr(token, "content", "")
    if not isinstance(content, str) or not content.strip():
        return ""
    return content


# Harness 阶段 → 前端展示文案
PHASE_LABELS = {
    "planning": "📝 规划中",
    "executing": "⚙️ 执行中",
    "reviewing": "🔍 审查中",
    "result": "📊 已完成",
    "thinking": "💭 思考中",
}


class EventProcessor:
    def __init__(self):
        self.calls = []
        self.trace = []
        self.phase = None
        self.todos = None
        self.decision = None
        self.chunks = {}

    def record(self, kind, data):
        self.trace.append({"type": kind, **data, "timestamp": datetime.now().isoformat()})

    def process(self, namespace, mode, chunk):
        if _is_internal_tool(namespace):
            return
        if mode == "messages":
            yield from self.message(namespace, *chunk)
        elif mode == "values" and not namespace and isinstance(chunk, dict):
            decision = chunk.get("review_decision")
            if decision and self.decision != decision:
                self.decision = decision
                self.record("review_decision", decision)
            yield from self.change_phase(chunk.get("phase"))
            todos = chunk.get("todos")
            if todos is not None and todos != self.todos:
                self.todos = todos
                yield "todo_update", {"phase": "planning", "todos": [
                    {"id": f"todo-{i}", "content": task.get("content", ""),
                     "status": task.get("status", "pending")} for i, task in enumerate(todos)]}
        elif mode == "custom" and isinstance(chunk, dict):
            if chunk.get("type") == "rubric_evaluation_start":
                yield from self.change_phase("reviewing")
            elif chunk.get("type") == "rubric_evaluation_end":
                result = {"verdict": chunk.get("result"), "explanation": chunk.get("explanation", ""),
                          "criteria": chunk.get("criteria", []), "iteration": chunk.get("iteration", 0)}
                self.record("review", result)
                yield "review_result", result

    def change_phase(self, phase):
        if phase and phase != self.phase:
            self.phase = phase
            data = {"phase": phase, "label": PHASE_LABELS.get(phase, phase)}
            self.record("phase", data)
            yield "phase", data

    def message(self, namespace, token, metadata):
        if "review_router" in (metadata.get("tags") or []):
            return
        for part in getattr(token, "tool_call_chunks", None) or []:
            # 不同子图的工具调用序号可能相同，拼接参数片段时必须同时区分图路径。
            index = (tuple(namespace), part.get("index"))
            name = part.get("name")
            if name:
                self.chunks.pop(index, None)
                if _is_internal_tool(namespace, name):
                    continue
                call = {"id": part.get("id") or str(uuid.uuid4()), "name": name,
                        "args": "", "status": "running"}
                self.calls.append(call)
                self.chunks[index] = call
                yield "tool_start", {"name": name, "id": call["id"]}
            call = self.chunks.get(index)
            if call and part.get("args"):
                call["args"] += part["args"]
                yield "tool_args", {"id": call["id"], "args": part["args"]}
        if getattr(token, "type", "") != "tool" or _is_internal_tool(namespace, token.name):
            return
        content = token.content if isinstance(token.content, str) else json.dumps(token.content, ensure_ascii=False)
        for call in self.calls:
            if call["id"] == token.tool_call_id:
                call.update(result=content[:1000], status="done")
                break
        yield "tool_result", {"id": token.tool_call_id, "name": token.name, "content": content[:2000]}
        yield "tool_end", {"id": token.tool_call_id}
