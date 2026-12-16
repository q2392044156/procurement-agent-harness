"""沙箱文件下载工具（Harness — 真实 Docker 文件提取）。

把沙箱容器里的文件（图表 PNG、报告 MD/HTML、CSV/JSON 等）读到宿主机
``data/download/`` 目录，返回相对 harness 的 HTTP 链接（``/api/download/<文件名>``），
浏览器侧由平台代理转成 ``/api/v1/ai/files/<文件名>`` 再取二进制。

取容器的方式很关键：必须用 **当前请求绑定的用户沙箱**（``src.sandbox.holder``
里的 ContextVar / 注册表）。早期实现直接在 Docker 里扫「第一个名字以
``erp-sandbox-`` 开头的运行中容器」，在有多用户或少预热池时会把 A 用户生成的
文件当成「不存在」（扫到的是别人的容器），于是模型只能用 ``execute`` 手工
base64 绕路，还撞上工具调用上限。
"""
from pathlib import Path
from urllib.parse import quote

from langchain_core.tools import tool

from src.agent.runtime import get_current_user_id
from src.core.logging import agent_logger
from src.sandbox.holder import get_sandbox

from src.infrastructure.artifacts import publish
from src.observability.trace import current_trace


def _get_bound_sandbox():
    """取当前请求绑定的沙箱；未绑定（脚本、单测）返回 None。"""
    try:
        return get_sandbox(get_current_user_id())
    except Exception as e:  # noqa: BLE001
        agent_logger.warning(f"Cannot resolve bound sandbox: {e}")
        return None


def _download_url(filename: str) -> str:
    """返回相对 harness 的下载地址。

    不能写死 ``http://localhost:8000``：浏览器走的是平台 nginx，平台会把
    ``/api/v1/ai/files/<name>`` 代理到 harness 的 ``/api/download/<name>``，
    前端识别出文件名后再换成带鉴权的平台地址。相对路径对直连 harness 的脚本
    同样可用。
    """
    return f"/api/download/{quote(filename)}"


@tool
def download_sandbox_file(remote_path: str, filename: str = "") -> str:
    """从沙箱容器中下载文件到宿主机，生成 HTTP 下载链接。

    Args:
        remote_path: 沙箱内的文件路径（如 /workspace/charts/chart.png）
        filename: 下载后的文件名（默认使用原文件名）

    Returns:
        下载链接和本地路径，或错误信息
    """
    filename = filename or Path(remote_path).name
    sandbox = _get_bound_sandbox()
    trace = current_trace()
    if sandbox is None or trace is None:
        return "无法导出，缺少当前会话或沙箱"
    try:
        content = sandbox.read_file_bytes(remote_path)
        key = publish(get_current_user_id(), trace.thread_id, filename, content)
    except Exception as exc:
        agent_logger.warning("Sandbox export failed: %s", exc)
        return "文件导出失败，请检查沙箱路径和文件名"
    return f"文件已从沙箱下载 ({len(content)} bytes)\n下载链接: {_download_url(key)}"


@tool
def list_sandbox_files(path: str = "/workspace") -> str:
    """列出沙箱内指定目录的文件。

    Args:
        path: 沙箱内的目录路径（默认 /workspace）

    Returns:
        文件列表
    """
    sandbox = _get_bound_sandbox()
    if sandbox is None:
        return "沙箱不可用"

    try:
        result = sandbox.execute(f"ls -lah '{path}'")
    except Exception as e:  # noqa: BLE001
        return f"列出目录失败: {e}"

    output = (getattr(result, "output", "") or "").strip()
    if getattr(result, "exit_code", 1) != 0:
        return f"列出目录失败: {path} — {output[:200]}"
    return f"沙箱目录 {path}:\n{output}" if output else f"目录为空: {path}"
