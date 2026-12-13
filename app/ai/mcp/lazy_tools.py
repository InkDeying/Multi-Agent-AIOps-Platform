"""MCP Lazy Tools 两阶段发现/执行包装.

安全不变式:
  即使开启 ``MCP_LAZY_TOOLS_ENABLED=true``, ``mcp_execute_tool`` 也必须严格复用
  ``tool_runner`` 的 ``resolve_tool_permission`` (权限/审批门禁) 与
  ``invoke_tool_safely`` (单工具超时、输出截断、``tool_call`` 审计事件), 绝不绕过
  权限或审计边界。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from langchain_core.tools import BaseTool, StructuredTool
from loguru import logger

from app.ai.mcp.client import mcp_client_manager


def expose_tools_with_lazy_mcp(
    tools: Sequence[BaseTool],
    allowed_tool_names: Set[str],
    *,
    enabled: bool,
    decisions: Optional[Mapping[str, Any]] = None,
) -> List[BaseTool]:
    """按开关把 MCP 工具替换为两阶段发现/执行元工具, 并透传权限决策."""
    if not enabled:
        return [tool for tool in tools if tool.name in allowed_tool_names]

    mcp_tool_names = {tool.name for tool in mcp_client_manager.tools}
    direct_tools = [
        tool
        for tool in tools
        if tool.name in allowed_tool_names and tool.name not in mcp_tool_names
    ]
    lazy_mcp_allowed = allowed_tool_names & mcp_tool_names
    if lazy_mcp_allowed:
        direct_tools.extend(
            create_lazy_mcp_tools(lazy_mcp_allowed, decisions=decisions)
        )
    return direct_tools


def create_lazy_mcp_tools(
    allowed_tool_names: Set[str],
    *,
    decisions: Optional[Mapping[str, Any]] = None,
) -> List[BaseTool]:
    allowed = set(allowed_tool_names)
    decision_map: Dict[str, Any] = dict(decisions or {})

    async def mcp_search_tools(query: str = "") -> str:
        """搜索当前允许调用的 MCP 工具, 用于按需发现远程工具能力."""
        query_text = (query or "").lower().strip()
        rows = []
        for tool in mcp_client_manager.tools:
            if tool.name not in allowed:
                continue
            desc = (tool.description or "").replace("\n", " ").strip()
            haystack = f"{tool.name} {desc}".lower()
            if query_text and query_text not in haystack:
                continue
            rows.append(f"- {tool.name}: {desc[:180] or '无描述'}")

        if not rows:
            return "未找到当前允许的匹配 MCP 工具。"
        return "当前可按需调用的 MCP 工具:\n" + "\n".join(rows)

    async def mcp_execute_tool(tool_name: str, arguments_json: str = "{}") -> str:
        """按名称执行当前允许的 MCP 工具 (统一经过权限、审批、超时与审计)."""
        if tool_name not in allowed:
            logger.warning(f"[LazyMCP] 工具不在允许列表中: {tool_name}")
            return f"Guardrails 拒绝执行 MCP 工具: {tool_name} 不在当前允许列表中。"

        tool = mcp_client_manager.get_tool(tool_name)
        if tool is None:
            return f"未找到 MCP 工具: {tool_name}。请先调用 mcp_search_tools 确认可用工具。"

        try:
            arguments = json.loads(arguments_json or "{}")
            if not isinstance(arguments, dict):
                return "arguments_json 必须是 JSON object 字符串。"
        except json.JSONDecodeError as e:
            return f"arguments_json 不是合法 JSON: {e}"

        from app.ai.runtime.tool_executor import (
            invoke_tool_safely,
            resolve_tool_permission,
        )

        # 复用统一权限/审批门禁: ask 工具等待人工审批, deny 工具直接拒绝
        decision = decision_map.get(tool_name)
        is_allowed, rejection = await resolve_tool_permission(
            tool_name, arguments, decision
        )
        if not is_allowed:
            return rejection

        logger.info(f"[LazyMCP] 执行工具: {tool_name} args={arguments}")
        tool_msg = await invoke_tool_safely(
            tool,
            {
                "id": f"lazy_{uuid.uuid4().hex[:8]}",
                "name": tool_name,
                "args": arguments,
            },
        )
        content = getattr(tool_msg, "content", "")
        if isinstance(content, str):
            return content
        return json.dumps(content, ensure_ascii=False, default=str)

    return [
        StructuredTool.from_function(
            coroutine=mcp_search_tools,
            name="mcp_search_tools",
            description="搜索当前允许的 MCP 工具。先用它发现工具名和用途, 再用 mcp_execute_tool 执行。",
        ),
        StructuredTool.from_function(
            coroutine=mcp_execute_tool,
            name="mcp_execute_tool",
            description="按名称执行当前允许的 MCP 工具。tool_name 必须来自 mcp_search_tools, arguments_json 必须是 JSON object 字符串。",
        ),
    ]
