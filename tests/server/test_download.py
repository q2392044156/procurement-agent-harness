"""Only an authenticated platform proxy may retrieve a live, owned artifact."""
from unittest.mock import AsyncMock
from pathlib import Path
from tempfile import TemporaryDirectory
import pytest
from fastapi.testclient import TestClient

from src.infrastructure import artifacts
from src.server.main import app, conversations


@pytest.fixture
def files(monkeypatch):
    monkeypatch.setenv("AGENT_INTERNAL_TOKEN", "test-token")
    monkeypatch.setattr(conversations, "get_conversation_user_id", AsyncMock(return_value="7"))
    with TemporaryDirectory(dir=Path.cwd()) as root:
        monkeypatch.setattr(artifacts, "ROOT", Path(root))
        yield TestClient(app), {"X-User-Id": "7", "X-Internal-Token": "test-token"}


def test_chinese_and_same_names(files):
    client, headers = files
    first, second = [artifacts.publish("7", "thread", "测试 图表.png", data) for data in (b"A", b"B")]
    assert first != second
    path = "/api/download/" + first
    assert client.get(path).status_code == 401
    assert client.get(path, headers={**headers, "X-User-Id": "8"}).status_code == 404
    response = client.get(path, headers=headers)
    assert response.content == b"A"
    assert response.headers["content-type"] == "image/png"
    assert "filename*=UTF-8" in response.headers["content-disposition"]
    conversations.get_conversation_user_id.return_value = None
    assert client.get(path, headers=headers).status_code == 404


def test_expiry_and_cleanup(files, monkeypatch):
    monkeypatch.setattr(artifacts, "TTL_SECONDS", -1)
    key = artifacts.publish("7", "thread", "report.csv", b"data")
    assert not artifacts.resolve("7", key)
    artifacts.cleanup()
    assert not list(artifacts.directory("7").iterdir())


@pytest.mark.parametrize("name", ["../file", "x:y", "a/b", "a\\b", ".."])
def test_unsafe_filenames(files, name):
    with pytest.raises(ValueError):
        artifacts.publish("7", "thread", name, b"data")


def test_unbound_request_never_uses_default_sandbox(monkeypatch):
    from src.sandbox import holder
    monkeypatch.setattr(holder, "_sandboxes_by_user", {"default_user": object()})
    token = holder.bind_sandbox("missing")
    try:
        assert holder.get_sandbox() is None
    finally:
        holder.reset_sandbox(token)
