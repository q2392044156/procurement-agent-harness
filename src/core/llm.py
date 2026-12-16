"""
LLM 工厂：DeepSeek 模型配置与实例化。

只负责「模型怎么造」，不负责业务运行的其它配置（库、端口、沙箱等见 settings.py）。
思考模式默认关闭：带工具调用时若 SDK 未回传 reasoning_content，DeepSeek 会返回 400；
分析/报告类调用可单独传 ``thinking=True``。
"""
from langchain_deepseek import ChatDeepSeek

from src.core.env import get_env, get_env_int

# ============ LLM 配置 ============
LLM_MODEL = get_env("LLM_MODEL", "deepseek-flash")
LLM_BASE_URL = get_env("LLM_BASE_URL", "https://api.deepseek.com")
LLM_API_KEY = get_env("DEEPSEEK_API_KEY", "")
LLM_TEMPERATURE = 0.1
LLM_MAX_TOKENS = get_env_int("LLM_MAX_TOKENS", 4096)
LLM_REASONING_EFFORT = get_env("LLM_REASONING_EFFORT", "high")
LLM_THINKING = get_env("LLM_THINKING", "false").strip().lower() in {"1", "true", "yes", "on"}
# 可选的请求追踪头：两个都配置后才生效（具体 header 名由调用方确认）。
DEEPSEEK_TRACKING_ID = get_env("DEEPSEEK_TRACKING_ID", "")
DEEPSEEK_TRACKING_HEADER = get_env("DEEPSEEK_TRACKING_HEADER", "")


class DeepSeekChatModel(ChatDeepSeek):
    """DeepSeek 聊天模型：不声明 json_schema 结构化输出能力。

    DeepSeek 兼容接口不支持 ``response_format={"type": "json_schema"}``，会返回
    400 "This response_format type is unavailable now"。langchain 依据模型的
    ``profile["structured_output"]`` 决定是否使用 ProviderStrategy（即 json_schema），
    这里显式置为 False，让需要结构化输出的内部组件（评审 grader）退回
    ToolStrategy（函数调用），DeepSeek 支持这条路径。
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        profile = dict(getattr(self, "profile", None) or {})
        profile["structured_output"] = False
        self.profile = profile


def get_llm(*, thinking: bool | None = None, timeout: float | None = None,
            max_retries: int = 2, max_tokens: int = LLM_MAX_TOKENS) -> DeepSeekChatModel:
    """获取 DeepSeek 模型实例。

    主 Agent 使用思考模式；需要强制结构化输出的内部评审器使用
    非思考模式，避免 DeepSeek 拒绝 ``tool_choice`` 参数。
    ``thinking=None`` 时读取 ``LLM_THINKING``（默认关闭）。
    """
    # 只有未指定时才读取全局开关（默认关闭），评审器显式传入的 False 必须保留。
    if thinking is None:
        thinking = LLM_THINKING

    common_kwargs = {
        "model": LLM_MODEL,
        "base_url": LLM_BASE_URL,
        "api_key": LLM_API_KEY,
        "max_tokens": max_tokens,
        "max_retries": max_retries,
    }
    if DEEPSEEK_TRACKING_ID and DEEPSEEK_TRACKING_HEADER:
        common_kwargs["default_headers"] = {
            DEEPSEEK_TRACKING_HEADER: DEEPSEEK_TRACKING_ID,
        }
    if timeout is not None:
        common_kwargs["timeout"] = timeout
    if thinking:
        return DeepSeekChatModel(
            **common_kwargs,
            reasoning_effort=LLM_REASONING_EFFORT,
            extra_body={"thinking": {"type": "enabled"}},
        )
    return DeepSeekChatModel(
        **common_kwargs,
        temperature=LLM_TEMPERATURE,
        extra_body={"thinking": {"type": "disabled"}},
    )
