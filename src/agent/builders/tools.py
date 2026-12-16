"""Load only tools supported by the current workspace."""
from src.agent.memory.config import DEFAULT_MEMORY_CONFIG
from src.agent.skills.catalog import SkillCatalog, attach_to_subagents
from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools, get_delegation_context_prompt
from src.core.paths import SKILLS_DIR
from src.harness.control import call_limits
from src.harness.policies.tools import WRITE_TOOLS


def build_tools(user_id, store, managed):
    from src.agent.tools.mcp_loader import load_mcp_tools_sync
    from src.agent.tools.charts import generate_chart
    from src.agent.tools.web_search import web_search
    from src.agent.tools.web_fetch import web_fetch
    from src.agent.skills.installer import install_skill
    from src.agent.skills.tools import list_user_skills
    from src.agent.tools.hitl import request_order_info
    from src.agent.tools.sandbox_files import download_sandbox_file, list_sandbox_files
    from src.agent.tools.documents import generate_document, generate_table_report

    tools = list(load_mcp_tools_sync(user_id))
    tools.extend([web_search, web_fetch, list_user_skills, request_order_info])
    if managed:
        tools.extend([generate_chart, install_skill, download_sandbox_file, list_sandbox_files,
                      generate_document, generate_table_report])
    if DEFAULT_MEMORY_CONFIG.memory_tools_enabled:
        from src.agent.tools.memory import read_memory, remember
        tools.extend([read_memory, remember])
    catalog = SkillCatalog(SKILLS_DIR, store=store, user_id=user_id, sandbox=managed)
    readers = catalog.tools()
    tools.extend(readers)
    return tools, catalog, readers


def build_delegates(tools, catalog, readers):
    configs = load_subagent_configs()
    specs = resolve_subagent_tools(configs, tools)
    # 委派的写权限只留给采购下单子 Agent，且仅限订单操作。
    for spec in specs:
        for tool in spec["tools"]:
            if tool.name in WRITE_TOOLS and not (
                spec["name"] == "procurement-order" and tool.name.startswith("order_")
            ):
                raise ValueError(f"Unexpected delegated write: {tool.name}")
    # 显式声明通用子 Agent，避免框架自动创建的默认子 Agent 继承主 Agent 的全部工具。
    specs.append({
        "name": "general-purpose",
        "description": "只用于整理已提供的长材料，不能查询、变更采购业务。",
        "system_prompt": "整理输入材料并明确引用出处。不得执行采购操作。",
        "tools": [],
    })
    attach_to_subagents(specs, catalog, readers)
    for spec in specs:
        spec["middleware"].extend(call_limits())
    return specs, get_delegation_context_prompt(configs)
