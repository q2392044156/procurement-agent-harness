"""User-scoped capabilities, ordered by hook dependencies."""
from src.agent.memory.middlewares.consolidation import MemoryConsolidationMiddleware
from src.agent.memory.middlewares.update import MemoryUpdateMiddleware
from src.agent.memory.middlewares.warm import WarmMemoryMiddleware, WARM_MEMORY_SLOT
from src.agent.memory.config import DEFAULT_MEMORY_CONFIG
from src.agent.middlewares.model_usage import ModelUsageMiddleware
from src.agent.middlewares.tools_summarization import ToolsSummarizationMiddleware
from src.agent.prompts.main import MAIN_SYSTEM_PROMPT, MEMORY_USAGE_PROMPT
from src.agent.skills.catalog import ProgressiveSkillsMiddleware, SLOT
from src.sandbox.breaker_middleware import SandboxCircuitBreakerMiddleware


def build_capabilities(user_id, store, catalog, sync, restore):
    return [
        ModelUsageMiddleware(user_id=user_id),
        WarmMemoryMiddleware(store=store, user_id=user_id),
        ProgressiveSkillsMiddleware(catalog),
        sync, restore,
        ToolsSummarizationMiddleware(),
        MemoryUpdateMiddleware(store=store, user_id=user_id),
        MemoryConsolidationMiddleware(store=store, user_id=user_id),
        SandboxCircuitBreakerMiddleware(failure_threshold=3, recovery_timeout=60),
    ]


def build_prompt(user_context, delegation_prompt):
    system_prompt = MAIN_SYSTEM_PROMPT.format(
        user_id=user_context.user_id,
        username=user_context.username,
        preferences="以本次动态加载的记忆为准",
        warm_memory=WARM_MEMORY_SLOT,
    )
    if DEFAULT_MEMORY_CONFIG.memory_tools_enabled:
        system_prompt += MEMORY_USAGE_PROMPT
    # 注入子Agent委派上下文协议
    if delegation_prompt:
        system_prompt += delegation_prompt

    # ===== 6.5 仅注入动态目录占位符，正文/资源由只读工具按需返回 =====
    system_prompt += "\n" + SLOT

    return system_prompt
