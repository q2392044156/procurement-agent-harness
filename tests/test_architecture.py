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
