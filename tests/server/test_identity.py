from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.server.main import app
from src.mcp_server.http_base import authenticated_headers


def test_auth_precedes_chat_and_storage(monkeypatch):
    client = TestClient(app)
    body = {"message":"hello", "user_id":"8"}
    headers = {"X-Internal-Token":"test", "X-User-Id":"7"}
    monkeypatch.delenv("AGENT_INTERNAL_TOKEN", raising=False)
    assert client.post("/api/chat/stream", headers=headers, json=body).status_code == 503
    monkeypatch.setenv("AGENT_INTERNAL_TOKEN", "test")
    assert client.post("/api/chat/stream", json=body).status_code == 401
    assert client.post("/api/chat/stream", headers=headers, json=body).status_code == 403
    assert client.post("/api/chat/t/resume", headers=headers,
                       json={"user_id":"8", "resume":{}}).status_code == 403


def test_mcp_requires_supplied_identity(monkeypatch):
    monkeypatch.setenv("AGENT_INTERNAL_TOKEN", "test")
    with patch("fastmcp.server.dependencies.get_http_headers") as read:
        for headers in ({}, {"X-User-Id":"7"}, {"X-Internal-Token":"test"},
                        {"X-User-Id":"7","X-Internal-Token":"invalid"}):
            read.return_value = headers
            with pytest.raises(PermissionError):
                authenticated_headers()
        read.return_value = {"X-User-Id":"7","X-Internal-Token":"test"}
        assert authenticated_headers()["X-User-Id"] == "7"
