"""
AgentLoader 单例
持有 agent 实例、MongoDB 连接、create_config、save/get_display_messages
"""
import asyncio
import uuid
import time
from weakref import WeakValueDictionary
from contextlib import asynccontextmanager
from src.core.env import get_env_int
from src.agent.tools.mcp_loader import invalidate_cache, tools_available
from src.sandbox.holder import set_sandbox, get_sandbox
from dataclasses import dataclass
from pymongo.errors import DuplicateKeyError
from typing import Any, Optional
from datetime import datetime

from src.core.logging import web_logger
from src.core.contracts import ProcurementContext
from src.server.settings import get_db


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
            from src.server.settings import MONGODB_URI, MONGODB_DB_NAME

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
        # Single event loop. Waiting callers keep a strong reference to this lock.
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
                    # The worker can still register a sandbox. Keep the user lock until it stops.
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

    async def save_display_messages(self, thread_id: str, messages: list):
        """保存前端展示消息到 MongoDB"""
        db = get_db()
        await db.display_messages.update_one(
            {"thread_id": thread_id},
            {"$set": {"messages": messages, "updated_at": datetime.now().isoformat()}},
            upsert=True,
        )

    async def get_display_messages(self, thread_id: str) -> list:
        """获取前端展示消息"""
        db = get_db()
        doc = await db.display_messages.find_one({"thread_id": thread_id})
        return doc.get("messages", []) if doc else []

    async def claim_conversation(self, thread_id, user_id, title):
        db = get_db()
        if not getattr(self, "_indexed", False):
            await db.conversations.create_index("thread_id", unique=True)
            self._indexed = True
        try:
            await db.conversations.update_one(
                {"thread_id": thread_id, "user_id": user_id, "deleted": {"$ne": True}},
                {"$setOnInsert": {"title": title, "created_at": datetime.now().isoformat(),
                                  "updated_at": datetime.now().isoformat()}}, upsert=True)
        except DuplicateKeyError:
            return False
        return True

    async def pending(self, thread_id, user_id):
        from src.server.interrupts import pending_request
        async with self.session(user_id) as session:
            return pending_request(await session.agent.aget_state(self.create_config(thread_id, user_id)))

    async def save_conversation(self, thread_id: str, user_id: str, title: str = "新对话"):
        """保存/更新会话记录"""
        db = get_db()
        await db.conversations.update_one(
            {"thread_id": thread_id, "user_id": user_id, "deleted": {"$ne": True}},
            {"$set": {"updated_at": datetime.now().isoformat()}},
        )

    async def get_conversations(self, user_id: str) -> list:
        """获取用户的会话列表"""
        db = get_db()
        cursor = db.conversations.find({"user_id": user_id, "deleted": {"$ne": True}}).sort("updated_at", -1)
        conversations = []
        async for doc in cursor:
            doc["_id"] = str(doc["_id"])
            conversations.append(doc)
        return conversations

    async def get_conversation_user_id(self, thread_id: str) -> str | None:
        """查询会话归属，供 resume/state 选择正确的用户 Agent。"""
        db = get_db()
        doc = await db.conversations.find_one({"thread_id": thread_id, "deleted": {"$ne": True}}, {"user_id": 1})
        return doc.get("user_id") if doc else None

    async def delete_conversation(self, thread_id: str):
        """删除会话"""
        db = get_db()
        # Never reassign an old LangGraph thread to another principal.
        await db.conversations.update_one({"thread_id": thread_id},
            {"$set": {"deleted": True}, "$unset": {"title": "", "user_id": ""}})
        await db.display_messages.delete_one({"thread_id": thread_id})
        await db.harness_traces.delete_one({"thread_id": thread_id})

    async def save_harness_trace(self, thread_id: str, trace: list):
        """保存 Harness 阶段流转 trace 到 MongoDB（可观测/审计）

        记录 Planning → Executing → Review → Result 各阶段的流转时间线，
        以及评审器的结构化判定结果，支持事后审计"哪一步卡住了"。
        """
        db = get_db()
        await db.harness_traces.update_one(
            {"thread_id": thread_id},
            {"$set": {"trace": trace, "updated_at": datetime.now().isoformat()}},
            upsert=True,
        )


# 全局单例
agent_loader = AgentLoader()
