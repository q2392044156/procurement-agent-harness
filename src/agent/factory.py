"""主 Agent 组装：create_main_agent() + precompute_agent_context()。

依赖方向固定为 core / sandbox / mcp_server 工具 → agent 装配，本模块只做编排，
不实现领域规则：LLM、后端、工具、子 Agent、中间件栈、系统提示词。
"""
from typing import Optional

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, StoreBackend
from src.harness.control import build_controls

from src.agent.builders.sandbox import build_workspace
from src.agent.builders.tools import build_tools, build_delegates
from src.agent.builders.capabilities import build_capabilities, build_prompt
from src.core.llm import get_llm
from src.core.settings import skills_store_namespace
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

    # 先读取旧命名空间中的偏好。迁移后仅在未读到偏好时，才从记忆模块补取。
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
    # 后续工作区、记忆和技能都按这个用户 ID 隔离。
    if user_context is None:
        user_context = ProcurementContext()

    agent_logger.info(f"Creating main agent for user: {user_context.user_id}")

    # ===== 1. LLM =====
    llm = get_llm()
    grader_llm = get_llm(thinking=False)

    workspace = build_workspace(user_context.user_id)
    # 仅在有 Store 时把记忆和持久化技能分流到独立命名空间，其余路径交给工作区。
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

    # 先按工作区能力加载 MCP 和本地工具，再从可用工具中选择子 Agent 能调用的子集。
    all_tools, catalog, readers = build_tools(user_context.user_id, store, workspace.managed)
    subagents, delegation_prompt = build_delegates(all_tools, catalog, readers)
    system_prompt = build_prompt(user_context, delegation_prompt)
    health, sync, restore = workspace.lifecycle(user_context.user_id, store)
    capabilities = build_capabilities(user_context.user_id, store, catalog, sync, restore)

    # 人工确认已由 Harness 中间件接管，下面的 interrupt_on 保持关闭，避免重复询问。
    middlewares = build_controls(health, capabilities, grader_llm)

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
