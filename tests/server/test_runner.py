import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.graph import StateGraph, MessagesState, START, END
from langgraph.checkpoint.memory import InMemorySaver

from src.runtime import runner
from src.runtime.output import final_answer


def test_grounded_current_turn_only():
    answer = AIMessage(content="制度规定")
    evidence = ToolMessage(name="kb_search", tool_call_id="kb", content=[
        {"type": "text", "text": '{"data":{"results":[{"title":"采购制度","page":3}]}}'}])
    assert final_answer({"messages": [evidence, answer]}) == "制度规定\n\n依据：《采购制度》第3页"
    assert final_answer({"messages": [evidence, answer], "_review_start": 1}) == "制度规定"
    bad = AIMessage(content="未验证的正文《某制度》第2页")
    assert "未验证" not in final_answer({"messages": [evidence, bad]})
    empty = ToolMessage(name="kb_search", tool_call_id="kb", content="{}")
    assert final_answer({"messages": [empty, bad]}) == "知识库中没有找到依据"
    assert "制度规定" not in final_answer({"messages": [answer], "review_result": {"verdict": "failed"}})


def test_stream_publishes_only_final_root_answer(monkeypatch):
    graph = StateGraph(MessagesState)
    graph.add_node("draft", lambda state: {"messages": [AIMessage(content="draft")]})
    graph.add_node("review", lambda state: {"messages": [AIMessage(content="final")]})
    graph.add_edge(START, "draft")
    graph.add_edge("draft", "review")
    graph.add_edge("review", END)
    app = graph.compile(checkpointer=InMemorySaver())
    lock = asyncio.Lock()
    session = SimpleNamespace(agent=app, run_lock=lock)
    @asynccontextmanager
    async def use_session(*args):
        async with lock:
            yield session
    loader = SimpleNamespace(session=use_session, store=None,
        get_conversation_user_id=AsyncMock(return_value="7"), get_display_messages=AsyncMock(return_value=[]),
        create_config=lambda t,u: {"configurable":{"thread_id":t}},
        save_display_messages=AsyncMock(), save_harness_trace=AsyncMock(), save_conversation=AsyncMock())
    monkeypatch.setattr(runner.sandbox_manager, "acquire_lease", lambda _: False)
    monkeypatch.setattr(runner, "finish_trace", lambda *_: None)

    async def run():
        return [event async for event in runner.AgentRunner(loader, loader).run("question","thread","7")]
    events = asyncio.run(run())
    assert [d["content"] for k,d in events if k=="token"] == ["final"], events
    assert loader.save_display_messages.await_args.args[1][-1]["content"] == "final"
    assert not lock.locked()
    loader.get_display_messages.side_effect = RuntimeError("storage")
    assert asyncio.run(run())[-1][1]["failed"]
    assert not lock.locked()
