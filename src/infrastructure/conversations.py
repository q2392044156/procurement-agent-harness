"""
MongoDB 连接配置
Motor AsyncIOMotorClient 连接.
"""
from datetime import datetime

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import DuplicateKeyError
from src.core.settings import MONGODB_URI, MONGODB_DB_NAME

# 全局 Motor 客户端
_client: AsyncIOMotorClient = None


def get_mongo_client() -> AsyncIOMotorClient:
    """获取 MongoDB 异步客户端"""
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(MONGODB_URI)
    return _client


def get_db():
    """获取数据库实例"""
    return get_mongo_client()[MONGODB_DB_NAME]


async def close_mongo_client():
    """关闭 MongoDB 连接"""
    global _client
    if _client:
        _client.close()
        _client = None


class ConversationRepository:
    """MongoDB conversation ownership, history and audit storage."""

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

    async def save_conversation(self, thread_id: str, user_id: str):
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


conversations = ConversationRepository()
