import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import interrupt

from src.runtime.interrupts import pending_request, validated_resume
from src.server.routes import chat
from src.core.contracts import ResumeRequest


def test_checkpoint_bound_approval():
    actions = [{"name": "order_submit", "args": {"id": i}} for i in [2, 3]]
    def ask(state):
        return {"answer": interrupt({"action_requests": actions})}
    graph = StateGraph(dict)
    graph.add_node("ask", ask)
    graph.add_edge(START, "ask")
    graph.add_edge("ask", END)
    app = graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "t"}}
    app.invoke({"x": 1}, config)
    snap = app.get_state(config)
    pending = pending_request(snap)
    assert pending["actions"] == actions
    payload = {"interrupt_id": pending["interrupt_id"], "decisions": [{"type": "approve"}, {"type": "reject"}]}
    for bad in [{"interrupt_id": "old"}, {"decisions": []}, {"decisions": [{"type": "edit"}]*2}]:
        with pytest.raises(ValueError):
            validated_resume(snap, {**payload, **bad})
    assert app.invoke(validated_resume(snap, payload), config)["answer"]["decisions"] == payload["decisions"]
    with pytest.raises(ValueError):
        validated_resume(app.get_state(config), payload)


def test_resume_rejects_different_user_or_missing_thread(monkeypatch):
    for owner in ("other", None):
        monkeypatch.setattr(chat.agent_loader, "initialize", AsyncMock())
        monkeypatch.setattr(chat.conversations, "get_conversation_user_id", AsyncMock(return_value=owner))
        with pytest.raises(HTTPException) as error:
            asyncio.run(chat.chat_resume("t", ResumeRequest(user_id="7", resume={}), "7"))
        assert error.value.status_code == 404


def test_supplement_cannot_approve():
    snap = SimpleNamespace(interrupts=[SimpleNamespace(id="key", value={"type": "order_info_request"})],
                           config={"configurable": {"checkpoint_id": "cp"}})
    key = pending_request(snap)["interrupt_id"]
    with pytest.raises(ValueError):
        validated_resume(snap, {"interrupt_id": key, "decisions": [{"type": "approve"}]})
    assert validated_resume(snap, {"interrupt_id": key, "supplement": "3"}).resume["key"]["supplement"] == "3"
