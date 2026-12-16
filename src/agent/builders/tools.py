"""Load only tools supported by the current workspace."""
from src.agent.memory.config import DEFAULT_MEMORY_CONFIG
from src.agent.skills.catalog import SkillCatalog, attach_to_subagents
from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools, get_delegation_context_prompt
from src.core.paths import SKILLS_DIR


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
    attach_to_subagents(specs, catalog, readers)
    return specs, get_delegation_context_prompt(configs)
