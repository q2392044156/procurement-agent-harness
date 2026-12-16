"""主 Agent 组装：create_main_agent() + precompute_agent_context()。

依赖方向固定为 core / sandbox / mcp_server 工具 → agent 装配，本模块只做编排，
不实现领域规则：LLM、后端、工具、子 Agent、中间件栈、系统提示词。
"""
from typing import Optional

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StoreBackend
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
    HumanInTheLoopMiddleware,
)

from src.agent.builders.sandbox import build_workspace
from src.agent.builders.tools import build_tools, build_delegates
from src.agent.builders.capabilities import build_capabilities, build_prompt
from src.core.llm import get_llm
from src.core.settings import (
    INTERRUPT_ON_TOOLS,
    skills_store_namespace,
    MAX_MODEL_CALLS,
    MAX_TOOL_CALLS,
)
from src.core.contracts import ProcurementContext
from src.core.logging import agent_logger
from src.agent.memory.config import DEFAULT_MEMORY_CONFIG
from src.agent.memory.keeper import MemoryKeeper


async def precompute_agent_context(
    user_id: str = "default_user",
    username: str = "用户",
    store=None,
) -> ProcurementContext:
    """
    预计算 Agent 上下文

    从 Store 加载用户历史偏好与 WARM 层记忆摘要，构造完整的 ProcurementContext。
    如果 Store 不可用则使用默认值。
    """
    preferences = {}
    warm_memory = ""

    if store is not None:
        try:
            namespace = ("user-preferences", user_id)
            items = store.search(namespace)
            for item in items:
                if item.key == "preferences" and isinstance(item.value, dict):
                    preferences.update(item.value)
            if preferences:
                agent_logger.info(f"Loaded preferences for {user_id}: {list(preferences.keys())}")
        except Exception as e:
            agent_logger.warning(f"Failed to load preferences: {e}")

        # WARM 层：语义记忆（偏好）+ 近期情节摘要，常驻注入系统提示词
        try:
            keeper = MemoryKeeper(store, user_id, DEFAULT_MEMORY_CONFIG)
            keeper.migrate_legacy_preferences()
            warm_memory = keeper.build_warm_brief()
            if not preferences:
                preferences.update(keeper.load_preferences())
        except Exception as e:
            agent_logger.warning(f"Failed to build warm memory: {e}")

    return ProcurementContext(
        user_id=user_id,
        username=username,
        preferences=preferences,
        warm_memory=warm_memory,
    )


def create_main_agent(
    user_context: Optional[ProcurementContext] = None,
    checkpointer=None,
    store=None,
):
    """
    创建主 Agent 实例

    组装顺序（严格遵循文档）：
    1. LLM（DeepSeek）
    2. CompositeBackend 三层路由（default=sandbox, /memories/=Store, /persisted-skills/=Store）
    3. 工具加载（MCP + chart + web_search + hitl）
    4. 子Agent配置（YAML声明式）
    5. 中间件栈（用户能力与评审控制）
    6. 创建 Agent

    Args:
        user_context: 用户上下文（含偏好）
        checkpointer: LangGraph checkpointer（会话持久化）
        store: LangGraph store（跨会话存储）

    Returns:
        CompiledStateGraph - 可执行的 Agent 图
    """
    if user_context is None:
        user_context = ProcurementContext()

    agent_logger.info(f"Creating main agent for user: {user_context.user_id}")

    # ===== 1. LLM =====
    llm = get_llm()
    grader_llm = get_llm(thinking=False)

    workspace = build_workspace(user_context.user_id)
    backend_routes = {}
    if store is not None:
        backend_routes["/memories/"] = StoreBackend(
            namespace=lambda _rt: (user_context.user_id,),
        )
        backend_routes["/persisted-skills/"] = StoreBackend(
            namespace=lambda _rt: skills_store_namespace(user_context.user_id),
        )
    composite_backend = CompositeBackend(
        default=workspace.backend,
        routes=backend_routes,
    )

    all_tools, catalog, readers = build_tools(user_context.user_id, store, workspace.managed)
    subagents, delegation_prompt = build_delegates(all_tools, catalog, readers)
    system_prompt = build_prompt(user_context, delegation_prompt)
    health, sync, restore = workspace.lifecycle(user_context.user_id, store)
    capabilities = build_capabilities(user_context.user_id, store, catalog, sync, restore)

    # Harness 阶段状态机 + 评审器（真 Harness 架构核心）
    from src.agent.review.phase import HarnessPhaseMiddleware, load_harness_config
    from src.agent.review.gate import ReviewExecutionGate, SafeRubricMiddleware

    # 读取 Harness DSL 配置中的评审迭代上限
    _harness_config = load_harness_config()
    _review_cfg = _harness_config.get("review", {}) if isinstance(_harness_config, dict) else {}
    _review_max_iterations = _review_cfg.get("max_iterations", 3)
    from src.agent.review.router import build_review_router
    router_llm = build_review_router(_review_cfg)

    middlewares = [
        health,
        HarnessPhaseMiddleware(router_model=router_llm),
        *capabilities,
        SafeRubricMiddleware(model=grader_llm, max_iterations=_review_max_iterations),
        ReviewExecutionGate(_harness_config),  # after_agent 逆序：先升级，再审查
        # 写操作人工确认：显式挂载，避免 create_deep_agent 内部装配差异导致静默失效
        HumanInTheLoopMiddleware(interrupt_on=INTERRUPT_ON_TOOLS),
        # --- 框架内置中间件（调用限制）---
        ModelCallLimitMiddleware(run_limit=MAX_MODEL_CALLS),          # 模型调用上限
        ToolCallLimitMiddleware(run_limit=MAX_TOOL_CALLS),            # 工具调用上限
    ]

    agent = create_deep_agent(
        model=llm,
        tools=all_tools,
        system_prompt=system_prompt,
        middleware=middlewares,
        subagents=subagents if subagents else None,
        skills=None,
        memory=["/workspace/src/src/agent/prompts/AGENTS.md"] if workspace.managed else None,
        backend=composite_backend,
        interrupt_on=None,
        checkpointer=checkpointer,
        store=store,
        name="procurement-main-agent",
    )

    agent_logger.info(
        f"Main agent created: {len(all_tools)} tools, "
        f"{len(subagents)} subagents, {len(middlewares)} middlewares"
    )
    return agent
