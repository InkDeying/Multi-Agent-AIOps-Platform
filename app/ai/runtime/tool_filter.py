"""Skill 工具过滤 + Permission 决策.

职责: 在 Executor 调用 LLM 前, 把全量工具收窄成"当前 Skill 在当前 Mode 下能用的工具",
并产出每个工具的 PermissionDecision (allow/ask/deny + reason_type) 给 tool_runner 使用.

设计原则 (§1 cc-haha 借鉴):
  - 三层防御: Skill allowlist (硬墙) → Mode 限制 → Guardrails 黑名单
  - 决策可解释: 每个工具都生成 PermissionDecision, 失败时带 reason_type
  - 暴露策略: allow + ask 工具都给 LLM 看到 (ask 在运行时再走审批);
              deny 工具直接不给 LLM 看, LLM 想都想不到去调
"""

from typing import Dict, List, Optional, Tuple

from langchain_core.tools import BaseTool
from loguru import logger

from app.core.config import settings
from app.ai.runtime.permissions import (
    PermissionDecision,
    PermissionMode,
    evaluate_permission,
)
from app.ai.skills.registry import get_skill_registry
from app.ai.mcp.lazy_tools import expose_tools_with_lazy_mcp
from app.ai.tools.registry import (
    HIGH_RISK_TOOLS,
    NOTIFICATION_TOOLS,
    RiskLevel,
    get_meta,
)

# 这两个集合和风险等级类型的定义已上移到 tools/meta.py (它们是 TOOL_META 的派生视图),
# 这里只转出, 保持既有导入路径可用。
__all__ = [
    "HIGH_RISK_TOOLS",
    "NOTIFICATION_TOOLS",
    "RiskLevel",
    "evaluate_tools_for_allowlist",
    "filter_tools_for_skill",
]


def _tool_risk(tool_name: str) -> RiskLevel:
    return get_meta(tool_name).risk_level


def evaluate_tools_for_allowlist(
    tools: List[BaseTool],
    *,
    allowed_names: set[str],
    mode: PermissionMode = PermissionMode.NORMAL,
    include_auto_readonly: bool = False,
    allow_lazy_mcp: bool = False,
) -> Tuple[List[BaseTool], Dict[str, PermissionDecision]]:
    """统一的工具筛选 + PermissionMode 决策入口.

    供 fast Skill 过滤、deep 专业 Agent 和 RAG Chat 共用, 确保所有工具执行面都
    经过同一套 fail-closed 权限评估, 不再出现 ``decisions=None`` 旁路。
    """
    candidates: List[BaseTool] = []
    seen_names: set[str] = set()
    for tool in tools:
        if tool.name in seen_names:
            continue
        if tool.name in allowed_names or (
            include_auto_readonly and get_meta(tool.name).read_only
        ):
            candidates.append(tool)
            seen_names.add(tool.name)

    decisions: Dict[str, PermissionDecision] = {
        tool.name: evaluate_permission(
            tool.name,
            tool_input=None,
            skill_allowed=allowed_names,
            mode=mode,
            block_high_risk=settings.guardrails_block_high_risk_tools,
            allow_notification=settings.guardrails_allow_notification_tools,
        )
        for tool in candidates
    }
    visible_tools = [
        t for t in candidates if decisions[t.name].behavior in ("allow", "ask")
    ]
    if allow_lazy_mcp:
        visible_tools = expose_tools_with_lazy_mcp(
            visible_tools,
            {t.name for t in visible_tools},
            enabled=settings.mcp_lazy_tools_enabled,
            decisions=decisions,
        )
        # Lazy MCP 元工具由系统注入, 其内部 mcp_execute_tool 会对真实目标工具再做
        # resolve_tool_permission 校验; 外层元工具本身允许被 LLM 调用以进入内部校验。
        if settings.mcp_lazy_tools_enabled:
            for meta_name in ("mcp_search_tools", "mcp_execute_tool"):
                if any(t.name == meta_name for t in visible_tools):
                    decisions.setdefault(
                        meta_name,
                        PermissionDecision(behavior="allow", reason_type="ok"),
                    )
    return visible_tools, decisions


# ============================================================
# 主入口: 给 fast Executor 用
# ============================================================
def filter_tools_for_skill(
    selected_skill_name: Optional[str],
    tools: List[BaseTool],
    *,
    mode: PermissionMode = PermissionMode.NORMAL,
) -> Tuple[List[BaseTool], Dict[str, PermissionDecision]]:
    """按 Skill + PermissionMode 过滤工具集, 同时返回每个工具的权限决策.

    返回值是元组 (visible_tools, decisions):
      - visible_tools: 给 LLM bind_tools 用 (allow + ask 都暴露, deny 不给看)
      - decisions:     运行时 tool_runner 用 (ask -> 走审批, allow -> 直接调)
    """
    registry = get_skill_registry()
    skill = registry.get_or_generic(selected_skill_name)
    allowed = set(skill.allowed_tools)

    if not allowed:
        logger.warning(
            f"[Harness] Skill {skill.name} 未配置 allowed_tools, 拒绝暴露工具给 Executor"
        )
        return [], {}

    available_names = {tool.name for tool in tools}
    auto_readonly_added = [
        tool.name
        for tool in tools
        if tool.name not in allowed and get_meta(tool.name).read_only
    ]

    visible_tools, decisions = evaluate_tools_for_allowlist(
        tools,
        allowed_names=allowed,
        mode=mode,
        include_auto_readonly=True,
        allow_lazy_mcp=True,
    )

    deny_names = sorted(
        name for name, d in decisions.items() if d.behavior == "deny"
    )
    ask_names = sorted(
        name for name, d in decisions.items() if d.behavior == "ask"
    )

    missing = sorted(allowed - available_names)
    skill_filtered_out = sorted(t.name for t in tools if t.name not in allowed)
    enabled_risks = {tool.name: _tool_risk(tool.name) for tool in visible_tools}

    logger.info(
        f"[Harness] Skill={skill.name} mode={mode.value} risk={skill.risk_level} "
        f"visible={[t.name for t in visible_tools]} "
        f"deny={deny_names} ask={ask_names} "
        f"skill_filtered={skill_filtered_out} "
        f"auto_readonly={auto_readonly_added} "
        f"enabled_risks={enabled_risks} mcp_lazy={settings.mcp_lazy_tools_enabled}"
    )
    if missing:
        logger.warning(f"[Harness] Skill={skill.name} 配置了未加载工具: {missing}")
    for name in deny_names:
        d = decisions[name]
        logger.info(f"[Harness] deny tool={name} reason_type={d.reason_type} reason={d.reason}")
    for name in ask_names:
        d = decisions[name]
        logger.info(f"[Harness] ask  tool={name} reason_type={d.reason_type} reason={d.reason}")

    return visible_tools, decisions
