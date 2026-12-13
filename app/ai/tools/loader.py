"""基础工具加载器.

负责把"已连接的 MCP 远程工具"和"本地 @tool 工具"合并成统一的基础工具列表。
优先级策略: **MCP 优先, 本地兜底** —— 当独立 MCP 服务 (如 system_server) 已连接时,
使用远程/隔离进程提供的工具; MCP 未启动或未连接时, 同名本地工具自动兜底。
同时纳入已配置的 Prometheus 工具 (PROMETHEUS_URL 留空时返回空列表), 让 fast 与
deep 两条链路都能使用同一套基础工具。
"""

from typing import List

from langchain_core.tools import BaseTool
from loguru import logger

from app.ai.mcp.client import mcp_client_manager
from app.ai.tools.knowledge import search_knowledge_base
from app.ai.tools.prometheus import get_prom_tools
from app.ai.tools.system import (
    get_local_cpu_memory,
    get_local_disk_usage,
    get_local_system_overview,
    list_top_processes,
)
from app.ai.tools.time import get_current_time


def get_local_tools() -> List[BaseTool]:
    """返回所有本地 @tool 工具 (含按需启用的 Prometheus 工具).

    本机系统诊断工具 (get_local_*) 同时存在 MCP 与本地实现:
    ``get_base_tools()`` 按 MCP 优先、本地兜底去重, 确保 MCP 启用时不被本地静默遮蔽,
    离线或未启动 MCP 时也能无缝降级。
    """
    return [
        search_knowledge_base,
        get_current_time,
        *get_prom_tools(),
        get_local_system_overview,
        get_local_cpu_memory,
        get_local_disk_usage,
        list_top_processes,
    ]


def get_base_tools() -> List[BaseTool]:
    """返回已加载的 MCP 工具 + 本地工具 (按名称去重, MCP 优先, 本地兜底).

    注意: 应在 ``mcp_client_manager.connect()`` 之后调用以获得 MCP 工具;
    未连接 MCP 时自动退化为纯本地工具集。
    """
    mcp = mcp_client_manager.tools
    local = get_local_tools()

    # 同名去重: MCP 优先, 本地兜底 (LangChain 不允许同名工具)
    seen: set[str] = set()
    base_tools: list[BaseTool] = []
    local_shadowed = 0
    for t in list(mcp) + list(local):
        if t.name in seen:
            local_shadowed += 1
            continue
        seen.add(t.name)
        base_tools.append(t)
    if local_shadowed:
        logger.debug(
            f"基础工具集合: 跳过 {local_shadowed} 个本地重名兜底工具 (已由 MCP 提供)"
        )

    logger.info(
        f"基础工具集合: MCP={len(mcp)} + 本地={len(local)} "
        f"-> 去重后 {len(base_tools)} 个"
    )
    for t in base_tools:
        logger.debug(f"  tool: {t.name} - {(t.description or '')[:60]}")
    return base_tools


def get_all_tools() -> List[BaseTool]:
    """返回 Agent 可见的全部工具并检查元数据登记完整性 (未登记工具走 fail-closed 拦截)."""
    from app.ai.tools.registry import warn_unregistered_tools

    tools = get_base_tools()
    logger.info(f"工具目录: 共 {len(tools)} 个可用工具")
    warn_unregistered_tools([tool.name for tool in tools])
    return tools
