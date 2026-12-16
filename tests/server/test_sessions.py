import asyncio
from unittest.mock import Mock
from src.runtime.sessions import AgentLoader


def test_serialization_cache_eviction_and_recovery(monkeypatch):
    clock = Mock(return_value=200.0)
    monkeypatch.setattr("src.runtime.sessions.time", Mock(monotonic=clock))
    loader = AgentLoader()
    loader.idle_seconds = 1800
    loader._store = object()
    loader._build_agent_for_user = Mock(side_effect=lambda *_: object())
    loader.max_sessions = 1

    async def scenario():
        active = set()
        async def work():
            async with loader.session("one") as session:
                assert not active
                active.add(session.agent)
                await asyncio.sleep(0)
                active.clear()
                return session.agent
        a, b = await asyncio.gather(work(), work())
        assert a is b
        clock.return_value = loader._sessions["one"].refresh_at
        assert await work() is not a
        async with loader.session("one"):
            async with loader.session("two"):
                loader.evict_idle()
                assert len(loader._sessions) == 2
            clock.return_value += 1  # "one" is released after "two".
        loader.evict_idle()
        assert list(loader._sessions) == ["one"]
        clock.return_value += loader.idle_seconds - 1
        loader.evict_idle()
        assert "one" in loader._sessions
        clock.return_value += 1
        loader.evict_idle()
        assert not loader._sessions
        assert loader._build_agent_for_user.call_count == 3

    asyncio.run(scenario())
