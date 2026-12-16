"""
历史会话管理
会话列表 / 消息查询 / 会话删除
"""
from fastapi import APIRouter, Header, HTTPException, Query

from src.runtime.sessions import agent_loader
from src.infrastructure.conversations import conversations

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("")
async def list_conversations(user_id: str = Query(default="default_user")):
    """获取会话列表"""
    conversations = await conversations.get_conversations(user_id)
    return {"conversations": conversations}


@router.get("/{thread_id}/messages")
async def get_messages(thread_id: str, user_id: str = Header(alias="X-User-Id")):
    if await conversations.get_conversation_user_id(thread_id) != user_id:
        raise HTTPException(404, "会话不存在")
    pending = await agent_loader.pending(thread_id, user_id)
    messages = await conversations.get_display_messages(thread_id)
    return {"thread_id": thread_id, "messages": messages,
            "interrupt": pending}


@router.delete("/{thread_id}")
async def delete_conversation(thread_id: str, user_id: str = Header(alias="X-User-Id")):
    if await conversations.get_conversation_user_id(thread_id) != user_id:
        raise HTTPException(404, "会话不存在")
    async with agent_loader.user_lock(user_id):
        await conversations.delete_conversation(thread_id)
    return {"success": True, "message": f"会话 {thread_id} 已删除"}
