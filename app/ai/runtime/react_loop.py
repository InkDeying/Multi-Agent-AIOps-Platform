"""带只读并发分批的轻量 ReAct 多轮执行循环.

设计要点:
  - 一次 LLM 往返可能产生多个 tool_calls (如并行查询指标 + 日志 + 知识库)
  - 按 ``ToolMeta.concurrency_safe`` 将相邻只读调用合批 ``asyncio.gather()`` 并行执行
  - 遇到写操作/未登记工具立即切批串行, 保护顺序语义
  - 结合 ``ExecutionContext.budget`` 在每轮前后强制执行 token / 耗时硬上限
  - 权限校验与单工具执行统一委托给 :mod:`app.ai.runtime.tool_executor`
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import BaseTool
from loguru import logger

from app.ai.llm.parser import content_to_text
from app.ai.runtime.execution_context import get_execution_context
from app.ai.runtime.stream_sink import emit as emit_stream
from app.ai.runtime.stream_sink import in_scoped_check
from app.ai.runtime.tool_executor import _safe_invoke_tool, resolve_tool_permission
from app.ai.tools.registry import get_meta

DEFAULT_MAX_ITERS = 6      # LLM <-> tool 往返上限 (防死循环)
DEFAULT_MAX_PARALLEL = 6   # 单批并发上限


def _normalize_tool_call(tc: Any) -> Optional[Dict[str, Any]]:
    """统一 LangChain ToolCall TypedDict / dict 为 ``{"id", "name", "args"}``."""
    if isinstance(tc, dict):
        tid = tc.get("id") or tc.get("tool_call_id")
        name = tc.get("name")
        args = tc.get("args") or tc.get("arguments") or {}
    else:
        tid = getattr(tc, "id", None)
        name = getattr(tc, "name", None)
        args = getattr(tc, "args", None) or getattr(tc, "arguments", None) or {}

    if not name or not tid:
        return None
    if not isinstance(args, dict):
        try:
            args = json.loads(args) if isinstance(args, str) else {}
        except Exception:
            args = {}
    return {"id": tid, "name": name, "args": args}


def partition_tool_calls(
    tool_calls: Sequence[Dict[str, Any]],
    max_parallel: int = DEFAULT_MAX_PARALLEL,
) -> List[Tuple[bool, List[Dict[str, Any]]]]:
    """把 tool_calls 切成批: 相邻 concurrency_safe 工具合批并行, 否则独立串行."""
    batches: List[Tuple[bool, List[Dict[str, Any]]]] = []
    for tc in tool_calls:
        meta = get_meta(tc["name"])
        is_safe = meta.concurrency_safe
        if (
            batches
            and batches[-1][0]
            and is_safe
            and len(batches[-1][1]) < max_parallel
        ):
            batches[-1][1].append(tc)
        else:
            batches.append((is_safe, [tc]))
    return batches


async def run_parallel_agent(
    *,
    llm: BaseChatModel,
    tools: Sequence[BaseTool],
    system_prompt: str,
    inputs: Dict[str, Any],
    max_iters: int = DEFAULT_MAX_ITERS,
    max_parallel: int = DEFAULT_MAX_PARALLEL,
    decisions: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """带 read-only 并行分批的 ReAct 执行循环.

    Args:
        llm: 已配置的 BaseChatModel (内部调用 bind_tools)
        tools: 已通过权限过滤的工具集合 (allow + ask)
        system_prompt: 系统提示
        inputs: ``{"messages": [...]}``
        max_iters: LLM <-> tool 往返上限
        max_parallel: 单批并行执行上限 (传 1 即全串行)
        decisions: 工具权限决策映射 ``tool_name -> PermissionDecision``

    Returns:
        ``{"messages": [完整对话历史]}``
    """
    if not tools:
        raise ValueError("[ParallelAgent] tools 不能为空")
    decisions = decisions or {}

    tools_by_name: Dict[str, BaseTool] = {t.name: t for t in tools}
    bound_llm = llm.bind_tools(list(tools))

    # 组装初始 messages
    raw_msgs = inputs.get("messages") or []
    messages: List[BaseMessage] = [SystemMessage(content=system_prompt)]
    for m in raw_msgs:
        if isinstance(m, BaseMessage):
            messages.append(m)
        elif isinstance(m, tuple) and len(m) == 2:
            role, content = m
            if role == "user":
                messages.append(HumanMessage(content=content))
            elif role == "system":
                messages.append(SystemMessage(content=content))
            elif role == "assistant":
                messages.append(AIMessage(content=content))
            else:
                messages.append(HumanMessage(content=str(content)))
        elif isinstance(m, dict):
            role = m.get("role", "user")
            content = m.get("content", "")
            cls = {"system": SystemMessage, "user": HumanMessage, "assistant": AIMessage}.get(
                role, HumanMessage
            )
            messages.append(cls(content=content))
        else:
            messages.append(HumanMessage(content=str(m)))

    exec_ctx = get_execution_context()
    for round_idx in range(max_iters):
        if exec_ctx is not None:
            budget_reason = exec_ctx.budget.exceeded_reason()
            if budget_reason:
                logger.warning(
                    f"[ParallelAgent] 命中运行硬预算 ({budget_reason}), "
                    f"提前终止 round={round_idx + 1}"
                )
                await emit_stream(
                    {
                        "type": "budget_stop",
                        "reason": budget_reason,
                        "total_tokens": exec_ctx.budget.total_tokens,
                        "elapsed_ms": exec_ctx.budget.elapsed_ms,
                    }
                )
                messages.append(
                    AIMessage(
                        content=(
                            f"[已达运行预算硬上限 ({budget_reason}), 已中止后续工具/模型调用。"
                            "请基于已采集信息总结结论。]"
                        )
                    )
                )
                break

        acc: Optional[AIMessage] = None
        try:
            async for chunk in bound_llm.astream(messages):
                acc = chunk if acc is None else (acc + chunk)  # type: ignore[operator]
                text = getattr(chunk, "content", "")
                if isinstance(text, list):
                    text = content_to_text(text)
                if text:
                    await emit_stream({"type": "step_token", "content": text})
        except Exception:
            acc = await bound_llm.ainvoke(messages)

        ai_msg = acc if isinstance(acc, AIMessage) else AIMessage(
            content=getattr(acc, "content", str(acc))
        )
        messages.append(ai_msg)

        usage_meta = getattr(ai_msg, "usage_metadata", None) or {}
        resp_meta = getattr(ai_msg, "response_metadata", None) or {}
        raw_usage = (resp_meta.get("token_usage") if isinstance(resp_meta, dict) else None) or {}
        if in_scoped_check() and exec_ctx and not (
            usage_meta.get("total_tokens") or usage_meta.get("input_tokens") or
            raw_usage.get("total_tokens") or raw_usage.get("prompt_tokens")
        ):
            exec_ctx.budget.usage_missing = True
        if usage_meta or raw_usage:
            payload = {
                "type": "usage",
                "round": round_idx + 1,
                "input_tokens": int(
                    usage_meta.get("input_tokens") or raw_usage.get("prompt_tokens") or 0
                ),
                "output_tokens": int(
                    usage_meta.get("output_tokens") or raw_usage.get("completion_tokens") or 0
                ),
                "total_tokens": int(
                    usage_meta.get("total_tokens") or raw_usage.get("total_tokens") or 0
                ),
            }
            cache_hit = raw_usage.get("prompt_cache_hit_tokens")
            cache_miss = raw_usage.get("prompt_cache_miss_tokens")
            if cache_hit is not None or cache_miss is not None:
                payload["cache_hit_tokens"] = int(cache_hit or 0)
                payload["cache_miss_tokens"] = int(cache_miss or 0)
            model_name = resp_meta.get("model_name") if isinstance(resp_meta, dict) else None
            if model_name:
                payload["model"] = model_name
            if exec_ctx is not None:
                exec_ctx.budget.record_usage(
                    input_tokens=payload["input_tokens"],
                    output_tokens=payload["output_tokens"],
                    total_tokens=payload["total_tokens"],
                )
            await emit_stream(payload)

        raw_calls = getattr(ai_msg, "tool_calls", None) or []
        normalized = [tc for tc in (_normalize_tool_call(c) for c in raw_calls) if tc]

        if not normalized:
            logger.debug(f"[ParallelAgent] round {round_idx + 1}: 无 tool_calls, 退出 loop")
            break

        if exec_ctx is not None:
            budget_reason = exec_ctx.budget.exceeded_reason()
            if budget_reason:
                logger.warning(
                    f"[ParallelAgent] 本轮后命中运行硬预算 ({budget_reason}), 跳过工具执行"
                )
                await emit_stream(
                    {
                        "type": "budget_stop",
                        "reason": budget_reason,
                        "total_tokens": exec_ctx.budget.total_tokens,
                        "elapsed_ms": exec_ctx.budget.elapsed_ms,
                    }
                )
                break

        valid_calls: List[Dict[str, Any]] = []
        invalid_results: List[ToolMessage] = []
        for tc in normalized:
            name = tc["name"]
            if name not in tools_by_name:
                logger.warning(
                    f"[ParallelAgent] LLM 试图调用未授权工具 {name!r}, 拒绝并回填错误"
                )
                invalid_results.append(
                    ToolMessage(
                        content=f"[拒绝] 工具 {name!r} 不在当前允许的工具列表中.",
                        tool_call_id=tc["id"],
                        name=name,
                    )
                )
                continue

            allowed, rejection = await resolve_tool_permission(
                name, tc.get("args") or {}, decisions.get(name)
            )
            if allowed:
                valid_calls.append(tc)
            else:
                invalid_results.append(
                    ToolMessage(
                        content=rejection,
                        tool_call_id=tc["id"],
                        name=name,
                    )
                )

        if invalid_results:
            messages.extend(invalid_results)

        if not valid_calls:
            continue

        batches = partition_tool_calls(valid_calls, max_parallel=max_parallel)
        logger.info(
            f"[ParallelAgent] round {round_idx + 1}: {len(valid_calls)} tool_calls -> "
            f"{len(batches)} batches, "
            f"safe_batch_sizes={[len(b) for s, b in batches if s]} "
            f"serial={[b[0]['name'] for s, b in batches if not s]}"
        )

        for is_safe, batch in batches:
            if is_safe and len(batch) > 1:
                t0 = time.perf_counter()
                tool_msgs = await asyncio.gather(
                    *(_safe_invoke_tool(tools_by_name[tc["name"]], tc) for tc in batch),
                    return_exceptions=False,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000
                logger.info(
                    f"[ParallelAgent] parallel batch ({len(batch)}) done in {elapsed_ms:.0f}ms: "
                    f"{[tc['name'] for tc in batch]}"
                )
            else:
                tool_msgs = []
                for tc in batch:
                    tool_msgs.append(await _safe_invoke_tool(tools_by_name[tc["name"]], tc))

            messages.extend(tool_msgs)
    else:
        logger.warning(
            f"[ParallelAgent] 达到 max_iters={max_iters}, 强制退出 loop. "
            f"最后一条 AIMessage 可能仍有 pending tool_calls."
        )

    return {"messages": messages}
