"""Chat transport and SSE encoding."""
from contextlib import aclosing
import json
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import StreamingResponse

from src.core.contracts import ChatRequest, ResumeRequest
from src.runtime.runner import AgentRunner
from src.runtime.sessions import agent_loader
from src.infrastructure.conversations import conversations

router = APIRouter(prefix="/api/chat", tags=["chat"])
runner = AgentRunner(agent_loader, conversations)


async def stream_chat_response(**kwargs):
    async with aclosing(runner.run(**kwargs)) as events:
        async for kind, payload in events:
            yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/stream")
async def chat_stream(request: ChatRequest, principal: str = Header(alias="X-User-Id")):
    """SSE 流式对话端点"""
    if not principal.strip() or request.user_id != principal:
        raise HTTPException(403, "会话身份不一致")
    await agent_loader.initialize()

    thread_id = request.thread_id or agent_loader.generate_thread_id()
    existing_owner = await conversations.get_conversation_user_id(thread_id)
    if existing_owner and existing_owner != request.user_id:
        raise HTTPException(status_code=403, detail="该会话不属于当前用户")

    # 在流开始时就记录归属，确保在中断后 resume 能找到同一个用户沙箱。
    title = request.message[:20] + "..." if len(request.message) > 20 else request.message
    if not await conversations.claim_conversation(thread_id, request.user_id, title):
        raise HTTPException(403, "会话不可用")

    return StreamingResponse(
        stream_chat_response(
            message=request.message,
            thread_id=thread_id,
            user_id=request.user_id,
            username=request.username,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{thread_id}/resume")
async def chat_resume(thread_id: str, request: ResumeRequest, principal: str = Header(alias="X-User-Id")):
    """中断恢复端点"""
    if not principal.strip() or request.user_id != principal:
        raise HTTPException(403, "会话身份不一致")
    await agent_loader.initialize()
    user_id = request.user_id
    if await conversations.get_conversation_user_id(thread_id) != user_id:
        raise HTTPException(404, "会话不存在")

    return StreamingResponse(
        stream_chat_response(
            message="",
            thread_id=thread_id,
            user_id=user_id,
            username=request.username,
            resume_data=request.resume,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Thread-Id": thread_id,
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{thread_id}/state")
async def chat_state(thread_id: str, user_id: str = Header(alias="X-User-Id")):
    if await conversations.get_conversation_user_id(thread_id) != user_id:
        raise HTTPException(404, "会话不存在")
    pending = await agent_loader.pending(thread_id, user_id)
    return {"thread_id": thread_id, "interrupted": bool(pending), "interrupt": pending}


@router.get("/{thread_id}/history")
async def chat_history(thread_id: str, user_id: str = Header(alias="X-User-Id")):
    if await conversations.get_conversation_user_id(thread_id) != user_id:
        raise HTTPException(404, "会话不存在")
    messages = await conversations.get_display_messages(thread_id)
    return {"thread_id": thread_id, "messages": messages}
