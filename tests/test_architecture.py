"""Import constraints include lazy imports inside builders and middleware hooks."""
import ast
from pathlib import Path

SRC = Path(__file__).parents[1] / "src"


def imports(file):
    for node in ast.walk(ast.parse(file.read_text(encoding="utf8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)


def test_transport_direction():
    for file in SRC.rglob("*.py"):
        if file.relative_to(SRC).parts[0] != "server":
            for name in imports(file):
                assert not name.startswith(("src.server", "fastapi")), (file, name)


def test_control_plane_is_independent():
    for file in (SRC / "harness").rglob("*.py"):
        for name in imports(file):
            assert not name.startswith(("src.agent", "src.runtime", "src.infrastructure",
                                        "src.mcp_server", "src.sandbox")), (file, name)
    for file in (SRC / "core").rglob("*.py"):
        for name in imports(file):
            if name.startswith("src."):
                assert name.startswith("src.core"), (file, name)


def test_factory_does_not_define_execution_policy():
    names = set(imports(SRC / "agent/factory.py"))
    assert "src.harness.control" in names
    assert not any(n.startswith(("src.harness.review", "langchain.agents.middleware")) for n in names)
