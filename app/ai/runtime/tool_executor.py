"""单工具安全执行与权限/人工审批网关.

集中负责单个工具调用的超时保护、异常隔离、结果截断、``tool_call`` 流式审计事件、
权限判定 (allow / ask / deny) 与人工审批等待期间的并发槽挂起/恢复。
供 :mod:`app.ai.runtime.react_loop` 与 :mod:`app.ai.mcp.lazy_tools` 共同复用。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Dict, Tuple

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool
from loguru import logger

from app.ai.runtime.execution_context import get_execution_context
from app.ai.runtime.stream_sink import emit as emit_stream
from app.ai.tools.registry import get_meta
from app.core.ports import current_slot, get_approval_port


async def _invoke_tool(tool: BaseTool, args: Dict[str, Any]) -> str:
    """统一调用接口: 优先 ainvoke (异步, 带超时), 回退 invoke (同步).

    API/SSE 路径没有整任务 wait_for 兜底, 因此必须对单工具异步调用设超时,
    防止挂死的 MCP server 永久阻塞请求。
    """
    from app.core.config import settings as _settings

    if hasattr(tool, "ainvoke"):
        result = await asyncio.wait_for(
            tool.ainvoke(args), timeout=_settings.mcp_tool_timeout_sec
        )
    else:
        result = tool.invoke(args)
    return result if isinstance(result, str) else str(result)


async def _safe_invoke_tool(
    tool: BaseTool,
    tool_call: Dict[str, Any],
) -> ToolMessage:
    """异常隔离 + 结果截断 + 审计事件发射, 返回标准化 ToolMessage."""
    name = tool_call["name"]
    meta = get_meta(name)
    started = time.perf_counter()

    try:
        content = await _invoke_tool(tool, tool_call["args"])
    except Exception as exc:
        logger.warning(f"[ToolExecutor] tool {name!r} 执行失败: {type(exc).__name__}: {exc}")
        content = f"[执行失败: {type(exc).__name__}: {exc}]"

    elapsed_ms = (time.perf_counter() - started) * 1000

    if meta.max_result_chars and len(content) > meta.max_result_chars:
        truncated_len = len(content)
        content = (
            content[: meta.max_result_chars]
            + f"\n[truncated: original {truncated_len} chars, kept first {meta.max_result_chars}]"
        )
        logger.debug(
            f"[ToolExecutor] tool {name!r} 输出 {truncated_len} 字符, 截断到 {meta.max_result_chars}"
        )

    logger.info(
        f"[ToolExecutor] tool={name} "
        f"safe={meta.concurrency_safe} read_only={meta.read_only} "
        f"elapsed={elapsed_ms:.0f}ms result_chars={len(content)}"
    )
    await emit_stream(
        {
            "type": "tool_call",
            "name": name,
            "elapsed_ms": int(elapsed_ms),
            "read_only": bool(meta.read_only),
            "result_chars": len(content),
            "status": "failed" if content.startswith("[执行失败") else "ok",
        }
    )

    return ToolMessage(content=content, tool_call_id=tool_call["id"], name=name)


# 对外复用别名 (供 Lazy MCP 等共享超时/截断/tool_call 审计管道)
invoke_tool_safely = _safe_invoke_tool


def _impact_summary_for(tool_name: str, tool_args: Dict[str, Any]) -> str:
    """根据 ToolMeta 与入参构造人类可读的影响摘要, 供前端审批卡展示."""
    try:
        meta = get_meta(tool_name)
        risk = getattr(meta, "risk_level", "low")
        side = getattr(meta, "side_effect", "none")
        destructive = bool(getattr(meta, "destructive", False))
        bits = [f"风险等级 {risk}", f"副作用 {side}"]
        if destructive:
            bits.append("不可逆")
        if getattr(meta, "is_notification", False):
            bits.append("外发通知")
        if tool_args:
            preview_keys = list(tool_args.keys())[:3]
            bits.append("入参 keys: " + ", ".join(preview_keys))
        return " · ".join(bits)
    except Exception:
        return ""


async def resolve_tool_permission(
    tool_name: str,
    tool_args: Dict[str, Any],
    decision: Any,
) -> Tuple[bool, str]:
    """统一权限与人工审批门禁, 供 ReAct 循环与 Lazy MCP 共同复用.

    Returns:
        ``(allowed, rejection_message)``: allowed=True 时允许调用真实工具;
        否则把 ``rejection_message`` 回填给 LLM。
    """
    if decision is None or getattr(decision, "behavior", None) == "allow":
        return True, ""

    behavior = getattr(decision, "behavior", "deny")
    reason = getattr(decision, "reason", "") or ""
    reason_type = getattr(decision, "reason_type", "unknown")

    if behavior == "ask":
        from app.core.config import settings as _settings

        if _settings.approvals_enabled:
            try:
                approval_port = get_approval_port()
                if approval_port is None:
                    raise RuntimeError("审批端口尚未注册")

                impact = _impact_summary_for(tool_name, tool_args or {})
                ctx = get_execution_context()
                req_kwargs: Dict[str, Any] = {
                    "tool_name": tool_name,
                    "tool_args": tool_args or {},
                    "reason": reason,
                    "impact_summary": impact,
                }
                if ctx is not None:
                    if ctx.task_id:
                        req_kwargs["task_id"] = ctx.task_id
                    if ctx.incident_group_id:
                        req_kwargs["incident_group_id"] = ctx.incident_group_id

                req_id = await approval_port.create_request(**req_kwargs)
                await emit_stream(
                    {
                        "type": "tool_pending_approval",
                        "approval_id": req_id,
                        "tool": tool_name,
                        "reason": reason,
                        "impact": impact,
                        "timeout_sec": _settings.approvals_timeout_sec,
                    }
                )
                logger.info(
                    f"[ToolExecutor] tool={tool_name} ASK -> awaiting approval "
                    f"id={req_id} timeout={_settings.approvals_timeout_sec}s"
                )
                # 等待人工审批期间暂释分布式并发槽, 避免队头阻塞
                _slot = current_slot.get(None)
                if _slot is not None:
                    with contextlib.suppress(Exception):
                        await _slot.pause()
                try:
                    status = await approval_port.wait_for_decision(req_id)
                finally:
                    if _slot is not None:
                        with contextlib.suppress(Exception):
                            await _slot.resume()
                await emit_stream(
                    {
                        "type": "tool_approval_resolved",
                        "approval_id": req_id,
                        "tool": tool_name,
                        "status": status,
                    }
                )
                if status == "approved":
                    logger.info(
                        f"[ToolExecutor] tool={tool_name} ASK -> approved by human, executing"
                    )
                    return True, ""
                return (
                    False,
                    (
                        f"[审批未通过: {status}] 工具 {tool_name!r} 未获人工批准. "
                        f"原因: {reason}. 请改用其他方案."
                    ),
                )
            except Exception as exc:
                logger.warning(
                    f"[ToolExecutor] 审批通道异常, 降级到 ask=deny: "
                    f"{type(exc).__name__}: {exc}"
                )

        logger.info(
            f"[ToolExecutor] tool={tool_name} ASK -> deny (fallback) "
            f"reason_type={reason_type}"
        )
        return (
            False,
            (
                f"[需人工审批 - 通道不可用] 工具 {tool_name!r} 需要管理员确认才能调用. "
                f"原因: {reason}. 请改用其他工具或简化方案."
            ),
        )

    logger.info(
        f"[ToolExecutor] tool={tool_name} DENY reason_type={reason_type} reason={reason}"
    )
    return False, f"[拒绝] {reason}"
