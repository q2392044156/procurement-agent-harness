"""User sessions and graph lifecycle, independent of the HTTP transport."""
import asyncio
import uuid
import time
from weakref import WeakValueDictionary
from contextlib import asynccontextmanager
from src.core.env import get_env_int
from src.agent.tools.mcp_loader import invalidate_cache, tools_available
from src.sandbox.holder import set_sandbox, get_sandbox
from dataclasses import dataclass
from typing import Any

from src.core.logging import web_logger
from src.core.contracts import ProcurementContext


@dataclass
class AgentSession:
    """一个用户独享的 Agent、稳定沙箱 Proxy 与串行运行锁。"""

    user_id: str
    username: str
    agent: Any
    last_used: float
    refresh_at: float


class AgentLoader:
    """Agent 加载器单例 - 管理 Agent 生命周期."""

    def __init__(self):
        self.idle_seconds = max(1, get_env_int("AGENT_SESSION_IDLE_SECONDS", 1800))
        self.max_sessions = max(1, get_env_int("AGENT_MAX_SESSIONS", 64))
        self._locks = WeakValueDictionary()
        self._checkpointer = None
        self._store = None
        self._mongo_client = None
        self._sessions: dict[str, AgentSession] = {}
        self._resources_lock: asyncio.Lock | None = None
        web_logger.info("AgentLoader initialized")

    async def _ensure_resources(self):
        """初始化所有用户共享的 MongoDB Store / Checkpointer。"""
        if self._store is not None:
            return

        if self._resources_lock is None:
            self._resources_lock = asyncio.Lock()

        async with self._resources_lock:
            if self._store is not None:
                return
            await asyncio.to_thread(self._initialize_resources_sync)

    def _initialize_resources_sync(self):
        """阻塞式资源初始化，调用方须放在线程池中。"""
        web_logger.info("Initializing shared Agent resources...")
        try:
            from langgraph.checkpoint.mongodb import MongoDBSaver
            from src.infrastructure.mongo_store import MongoDBStore
            from src.core.settings import MONGODB_URI, MONGODB_DB_NAME

            # 生产级存储：MongoDB 持久化
            from pymongo import MongoClient
            mongo_client = MongoClient(MONGODB_URI)
            self._checkpointer = MongoDBSaver(mongo_client)
            self._mongo_client = mongo_client
            self._store = MongoDBStore(
                uri=MONGODB_URI,
                db_name=MONGODB_DB_NAME,
                collection_name="langgraph_store",
            )
            web_logger.info("Shared Agent resources initialized")
        except Exception as e:
            web_logger.error(f"Failed to initialize shared Agent resources: {e}")
            raise

    async def initialize(self):
        await self._ensure_resources()

    def user_lock(self, user_id):
        # 同一用户的多个会话共用 Agent 和沙箱，需按用户串行。等待者持有锁的强引用，
        # 无人持有或等待时，弱引用字典允许回收这把锁。
        return self._locks.setdefault(user_id, asyncio.Lock())

    def discard(self, user_id):
        self._sessions.pop(user_id, None)
        invalidate_cache(user_id)
        set_sandbox(None, user_id)

    def evict_idle(self):
        now = time.monotonic()
        for session in sorted(self._sessions.values(), key=lambda s: s.last_used):
            if self.user_lock(session.user_id).locked():
                continue
            if now - session.last_used >= self.idle_seconds or len(self._sessions) > self.max_sessions:
                self.discard(session.user_id)

    @asynccontextmanager
    async def session(self, user_id, username="用户"):
        """Serialize the entire turn, including construction and history reads."""
        await self._ensure_resources()
        async with self.user_lock(user_id):
            existing = self._sessions.get(user_id)
            if not existing or time.monotonic() >= existing.refresh_at:
                if existing:
                    self.discard(user_id)
                build = asyncio.create_task(asyncio.to_thread(self._build_agent_for_user, user_id, username))
                try:
                    agent = await asyncio.shield(build)
                except asyncio.CancelledError:
                    # 取消协程不会停止构建线程。等它完成沙箱注册后再清理，期间保持用户锁。
                    try:
                        await build
                    finally:
                        self.discard(user_id)
                    raise
                except Exception:
                    self.discard(user_id)
                    raise
                now = time.monotonic()
                ready = tools_available(user_id) and get_sandbox(user_id) is not None
                # 工具或沙箱未就绪时缩短刷新间隔，让后续请求尽早重新尝试构建完整的 Agent。
                existing = AgentSession(user_id, username, agent, now, now + (300 if ready else 30))
                self._sessions[user_id] = existing
            self.evict_idle()
            try:
                yield existing
            finally:
                existing.last_used = time.monotonic()

    def close(self):
        for user_id in list(self._sessions):
            self.discard(user_id)
        if self._store is not None:
            self._store.close()
        if self._mongo_client is not None:
            self._mongo_client.close()
        self._store = self._mongo_client = self._checkpointer = None

    def _build_agent_for_user(self, user_id: str, username: str):
        """在线程池中构建 Agent；其中包含 Docker/Mongo 同步 I/O。"""
        from src.agent.factory import create_main_agent

        context = ProcurementContext(user_id=user_id, username=username)
        return create_main_agent(
            user_context=context,
            checkpointer=self._checkpointer,
            store=self._store,
        )

    @property
    def store(self):
        """供请求级工具上下文读取的共享 Store。"""
        return self._store

    def create_config(self, thread_id: str, user_id: str = "default_user") -> dict:
        """创建 LangGraph 运行配置"""
        return {
            "configurable": {
                "thread_id": thread_id,
                "user_id": user_id,
            }
        }

    def generate_thread_id(self) -> str:
        """生成新的会话线程ID"""
        return str(uuid.uuid4())

    async def pending(self, thread_id, user_id):
        from src.runtime.interrupts import pending_request
        async with self.session(user_id) as session:
            return pending_request(await session.agent.aget_state(self.create_config(thread_id, user_id)))

# 全局单例
agent_loader = AgentLoader()
