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
    monkeypatch.setattr("src.agent.review.router.build_review_router", lambda _: None)
    monkeypatch.setattr(factory, "create_deep_agent", lambda **options: options)
    return factory.create_main_agent(checkpointer=InMemorySaver())


def test_real_graph_assembly_without_docker(monkeypatch):
    from deepagents import create_deep_agent
    options = assemble(monkeypatch, [])
    names = [type(m).__name__ for m in options["middleware"]]
    assert names.index("SafeRubricMiddleware") < names.index("ReviewExecutionGate") < names.index("HumanInTheLoopMiddleware")
    assert not {"generate_chart", "install_skill", "download_sandbox_file"} & {t.name for t in options["tools"]}
    assert create_deep_agent(**options).get_graph().nodes
