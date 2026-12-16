"""从所有 MCP 工具实现反查业务写入，避免只验证手写名单。"""
import ast
from pathlib import Path
from types import SimpleNamespace

from src.harness.policies.tools import INTERRUPT_ON_TOOLS, MCP_TOOLS, READ_TOOLS, WRITE_TOOLS
from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools
from src.harness.review.gate import execution_signals


def test_registered_tools_have_a_consistent_policy():
    found = set()
    writes = set()
    for file in (Path(__file__).parents[2] / "src/mcp_server/tools").glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not any(ast.unparse(d).startswith("mcp.tool(") for d in node.decorator_list):
                continue
            assert node.name not in found
            found.add(node.name)
            if any(isinstance(call, ast.Call) and ast.unparse(call.func) in {
                "erp_client.post", "erp_client.put", "erp_client.patch", "erp_client.delete"
            } for call in ast.walk(node)):
                writes.add(node.name)
    assert not READ_TOOLS & WRITE_TOOLS
    assert found == MCP_TOOLS
    assert writes == WRITE_TOOLS == set(INTERRUPT_ON_TOOLS)
    for name in found:
        _, blocked = execution_signals({"messages": [SimpleNamespace(tool_calls=[{"name": name}])]})
        assert blocked == (name in writes), name
    specs = resolve_subagent_tools(load_subagent_configs(), [SimpleNamespace(name=n) for n in found])
    assert specs
    for spec in specs:
        assert all(spec["interrupt_on"][n] is True for n in writes)


if __name__ == "__main__":
    test_registered_tools_have_a_consistent_policy()
    print("HITL SCOPE: PASS")
