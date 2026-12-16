"""Run one turn under a user lease. Events are (kind, payload) pairs."""
from contextlib import ExitStack
from datetime import datetime
import uuid

from src.agent.runtime import bind_runtime, reset_runtime
from src.core.logging import web_logger
from src.observability.trace import finish_trace, reset_trace, start_trace
from src.sandbox.holder import bind_sandbox, reset_sandbox
from src.sandbox.manager import sandbox_manager
from src.runtime.interrupts import pending_request, validated_resume
from src.runtime.events import EventProcessor
from src.runtime.output import final_answer


class AgentRunner:
    def __init__(self, loader, conversations):
        self.conversations = conversations
        self.loader = loader

    async def run(self, message, thread_id, user_id, username="用户", resume_data=None):
        trace, trace_token = start_trace(thread_id, user_id)
        status = "cancelled"
        try:
            async with self.loader.session(user_id, username) as session:
                # 流式响应可能在任意一次 yield 后被取消，退出时仍需还原上下文并释放沙箱租约。
                with ExitStack() as cleanup:
                    if sandbox_manager.acquire_lease(user_id):
                        cleanup.callback(sandbox_manager.release_lease, user_id)
                    cleanup.callback(reset_sandbox, bind_sandbox(user_id))
                    cleanup.callback(reset_runtime, bind_runtime(user_id, self.loader.store))
                    async for kind, payload in self.execute(session.agent, message, thread_id, user_id, resume_data):
                        if kind == "interrupt":
                            trace.mark_interrupt()
                        if kind == "done":
                            status = "interrupted" if payload["interrupted"] else "ok"
                        yield kind, payload
        except Exception as exc:
            status = "error"
            web_logger.exception(f"Stream error for thread {thread_id}")
            yield "error", {"message": str(exc) if isinstance(exc, TurnRejected) else "处理失败，请刷新会话后核对执行结果"}
            yield "done", {"thread_id": thread_id, "interrupted": False, "failed": True}
        finally:
            try:
                finish_trace(trace, status)
            finally:
                reset_trace(trace_token)

    async def execute(self, graph, message, thread_id, user_id, resume_data):
        repo = self.conversations
        if await repo.get_conversation_user_id(thread_id) != user_id:
            raise TurnRejected("会话已失效")
        config = self.loader.create_config(thread_id, user_id)
        # 检查点决定图从哪里继续，展示历史只用于聊天界面。恢复操作不会再追加一条用户消息。
        snapshot = await graph.aget_state(config)
        history = await repo.get_display_messages(thread_id)
        if resume_data is not None:
            try:
                inputs = validated_resume(snapshot, resume_data)
            except ValueError as exc:
                raise TurnRejected(str(exc)) from exc
        else:
            if pending_request(snapshot):
                raise TurnRejected("请先处理待确认的操作")
            history.append(display("user", message))
            inputs = {"messages": [{"role": "user", "content": message}]}

        events = EventProcessor()
        yield "thinking", {"status": "start"}
        async for event in graph.astream(input=inputs, config=config,
                                         stream_mode=["messages", "values", "custom"], subgraphs=True):
            for progress in events.process(*event):
                yield progress
        # 流中可能出现子任务输出和评审前的草稿。等图停下后，从最新检查点取待确认项或最终答复。
        snapshot = await graph.aget_state(config)
        pending = pending_request(snapshot)
        answer = "" if pending else final_answer(snapshot.values)
        if answer:
            history.append(display("assistant", answer, toolCalls=events.calls or None))
        await repo.save_display_messages(thread_id, history)
        await repo.save_harness_trace(thread_id, events.trace)
        await repo.save_conversation(thread_id, user_id)
        yield "thinking", {"status": "end"}
        if pending:
            yield "interrupt", pending
        elif answer:
            yield "token", {"content": answer, "source": "main"}
        yield "done", {"thread_id": thread_id, "interrupted": bool(pending)}


class TurnRejected(ValueError):
    pass


def display(role, content, **extra):
    return {"id": str(uuid.uuid4()), "role": role, "content": content,
            "timestamp": datetime.now().isoformat(), **extra}
