from deepagents.backends import StateBackend
from langgraph.checkpoint.memory import InMemorySaver
from src.agent import factory
from src.agent.builders.sandbox import Workspace
from tests.review.test_review_chain import ToolModel
from langchain_core.messages import AIMessage


def assemble(monkeypatch, tools):
    monkeypatch.setattr(factory, "build_workspace", lambda _: Workspace(StateBackend()))
    monkeypatch.setattr("src.agent.tools.mcp_loader.load_mcp_tools_sync", lambda _: tools)
    monkeypatch.setattr(factory, "get_llm", lambda **_: ToolModel(responses=[AIMessage(content="ok")]))
    monkeypatch.setattr("src.harness.review.router.build_review_router", lambda _: None)
    monkeypatch.setattr(factory, "create_deep_agent", lambda **options: options)
    return factory.create_main_agent(checkpointer=InMemorySaver())


def test_real_graph_assembly_without_docker(monkeypatch):
    from deepagents import create_deep_agent
    options = assemble(monkeypatch, [])
    names = [type(m).__name__ for m in options["middleware"]]
    assert names.index("SafeRubricMiddleware") < names.index("ReviewExecutionGate") < names.index("HumanInTheLoopMiddleware")
    assert not {"generate_chart", "install_skill", "download_sandbox_file"} & {t.name for t in options["tools"]}
    assert create_deep_agent(**options).get_graph().nodes


def test_delegated_order_pauses_before_execution(monkeypatch):
    from deepagents import create_deep_agent
    from langchain_core.tools import tool
    from src.runtime.interrupts import pending_request, validated_resume

    calls = []

    @tool
    def order_submit(id: int):
        """Submit order."""
        calls.append(id)
        return "submitted"

    options = assemble(monkeypatch, [order_submit])
    delegates = {s["name"]: s for s in options["subagents"]}
    for name, spec in delegates.items():
        assert ("order_submit" in {t.name for t in spec["tools"]}) == (name == "procurement-order")
    options["model"] = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name":"task", "id":"task1", "args":{
            "subagent_type":"procurement-order", "description":"submit"}}]),
        AIMessage(content="finished")])
    delegates["procurement-order"]["model"] = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name":"order_submit", "args":{"id":7}, "id":"w1"}]),
        AIMessage(content="submitted")])
    # Isolate the real task middleware + child HITL from model-based grading.
    options["middleware"] = []
    graph = create_deep_agent(**options)
    config = {"configurable": {"thread_id": "delegation"}, "recursion_limit": 35}
    graph.invoke({"messages": [{"role":"user", "content":"submit"}]}, config)
    snap = graph.get_state(config)
    pending = pending_request(snap)
    assert pending["tool_name"] == "order_submit" and not calls
    graph.invoke(validated_resume(snap, {"interrupt_id":pending["interrupt_id"],
                 "decisions":[{"type":"approve"}]}), config)
    assert calls == [7]
