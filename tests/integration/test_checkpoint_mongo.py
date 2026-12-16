"""Opt-in integration test. Always creates a dedicated ephemeral local MongoDB."""
import asyncio
import json
import os
import subprocess

import httpx
import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from src.core import settings
from src.harness.policies.tools import INTERRUPT_ON_TOOLS
from src.infrastructure import conversations as storage
from src.runtime import runner
from src.runtime.sessions import agent_loader
from src.server.main import app
from tests.review.test_review_chain import ToolModel


@pytest.mark.live
@pytest.mark.skipif(os.getenv("RUN_MONGO_TEST") != "1", reason="requires local mongo:8 image")
def test_checkpoint_resume_after_loader_restart(monkeypatch):
    container = subprocess.check_output([
        "docker", "run", "--pull=never", "--rm", "-d", "-p", "127.0.0.1::27017", "mongo:8"
    ], text=True).strip()
    try:
        address = subprocess.check_output(["docker", "port", container, "27017/tcp"], text=True).strip()
        assert address.startswith("127.0.0.1:")
        uri = "mongodb://" + address
        monkeypatch.setattr(settings, "MONGODB_URI", uri)
        monkeypatch.setattr(storage, "MONGODB_URI", uri)
        monkeypatch.setattr(storage, "_client", None)
        monkeypatch.setenv("AGENT_INTERNAL_TOKEN", "integration")
        monkeypatch.setattr(runner.sandbox_manager, "acquire_lease", lambda _: False)
        monkeypatch.setattr(runner, "finish_trace", lambda *_: None)
        calls = []

        @tool
        def order_submit(id: int):
            """Record a synthetic order submission."""
            calls.append(id)
            return "ok"

        def build(*args):
            responses = [AIMessage(content="submitted")]
            if not build.built:
                responses.insert(0, AIMessage(content="", tool_calls=[
                    {"name":"order_submit","args":{"id":i},"id":str(i)} for i in (7,8)]))
            build.built = True
            return create_agent(model=ToolModel(responses=responses), tools=[order_submit],
                                middleware=[HumanInTheLoopMiddleware(interrupt_on=INTERRUPT_ON_TOOLS)],
                                checkpointer=agent_loader._checkpointer)

        build.built = False
        monkeypatch.setattr(agent_loader, "_build_agent_for_user", build)

        async def scenario():
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                        base_url="http://test", headers={"X-User-Id":"1","X-Internal-Token":"integration"}) as client:
                    first = await client.post("/api/chat/stream", json={
                        "thread_id":"t", "message":"submit", "user_id":"1"})
                    assert "event: interrupt" in first.text, first.text
                    pending = next(json.loads(line[6:]) for line in first.text.splitlines()
                                   if line.startswith("data: ") and "interrupt_id" in line)
                    assert len(pending["actions"]) == 2 and not calls
                    agent_loader.close()
                    result = await client.get("/api/history/t/messages")
                    assert result.json()["interrupt"] == pending
                    payload = {"user_id":"1","resume":{"interrupt_id":pending["interrupt_id"],
                               "decisions":[{"type":"approve"},{"type":"reject"}]}}
                    denied = await client.post("/api/chat/t/resume", headers={"X-User-Id":"2"},
                                               json={**payload, "user_id":"2"})
                    assert denied.status_code == 404
                    resumed = await client.post("/api/chat/t/resume", json=payload)
                    assert "submitted" in resumed.text and calls == [7], resumed.text
                    duplicate = await client.post("/api/chat/t/resume", json=payload)
                    assert "event: error" in duplicate.text and calls == [7]
                    assert (await client.delete("/api/history/t")).is_success
                    assert not await storage.conversations.claim_conversation("t","2","reuse")
            finally:
                agent_loader.close()
                await storage.close_mongo_client()
        asyncio.run(scenario())
    finally:
        subprocess.run(["docker", "stop", "--time", "5", container], check=True)
