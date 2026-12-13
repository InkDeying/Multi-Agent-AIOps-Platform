"""四个专业 Agent 的工具装载.

统一复用 ``app.ai.tools.loader.get_base_tools()`` (MCP 优先 + 本地兜底),
按各专业 Agent 的显式只读工具白名单切片, 保持与 fast 共用同一基础工具目录,
同时保留延迟导入以避免构图阶段拉起完整依赖。
"""

from __future__ import annotations

from typing import Any, List, Sequence

KNOWLEDGE_TOOL_NAMES: tuple[str, ...] = ("search_knowledge_base",)

# Prom 工具排在前: LLM 看到工具列表会优先尝试真指标, 失败或未配置再走本机
METRIC_TOOL_NAMES: tuple[str, ...] = (
    "prom_query",
    "prom_query_range",
    "prom_active_alerts",
    "prom_label_values",
    "get_local_system_overview",
    "get_local_cpu_memory",
    "get_local_disk_usage",
    "list_top_processes",
)

# Infra 允许的本机与只读 MCP 工具 (写操作如 docker_restart 明确不在内)
MCP_INFRA_TOOL_NAMES = {
    "docker_ps",
    "docker_stats",
    "docker_logs",
    "docker_inspect",
    "dns_lookup",
    "http_check",
    "check_port",
}

INFRA_TOOL_NAMES: tuple[str, ...] = (
    "get_local_system_overview",
    "get_local_disk_usage",
    "list_top_processes",
    "docker_ps",
    "docker_stats",
    "docker_logs",
    "docker_inspect",
    "dns_lookup",
    "http_check",
    "check_port",
)


def _select_ordered_tools(ordered_names: Sequence[str]) -> List[Any]:
    """从统一基础工具目录按指定顺序选取存在的工具."""
    from app.ai.tools.loader import get_base_tools

    by_name = {
        getattr(tool, "name", ""): tool
        for tool in get_base_tools()
        if getattr(tool, "name", "")
    }
    return [by_name[name] for name in ordered_names if name in by_name]


def load_knowledge_tools() -> List[Any]:
    """log / runbook 共用: 知识库检索工具, 靠 scoped prompt 区分职责."""
    return _select_ordered_tools(KNOWLEDGE_TOOL_NAMES)


def load_metric_tools() -> List[Any]:
    """Prometheus (已配置时优先) + 本机 system 工具兜底."""
    return _select_ordered_tools(METRIC_TOOL_NAMES)


def load_infra_tools() -> List[Any]:
    """本机 system 工具 + 已连接的只读 Docker / Network MCP 工具."""
    return _select_ordered_tools(INFRA_TOOL_NAMES)
