"""RAG Chat Stage 3: 工具增强回合与纯流式 LLM 执行器.

从 ``app/services/rag_service.py`` 拆分出来, 让主服务保持清晰的"改写 → 检索/联网 →
回答流 → 记忆/统计"编排结构, 本模块专注承载只读工具选择、统一 ExecutionContext
绑定、无损 stream_sink 消费与纯流式退化路径。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, AsyncIterator

from langchain_core.messages import HumanMessage, SystemMessage
from loguru import logger

from app.ai.llm.factory import get_chat_llm
from app.ai.llm.parser import content_to_text
from app.ai.runtime.policy import get_agent_harness
from app.services.chat import prompts as chat_prompts
from app.ai.runtime.execution_context import open_execution_context
from app.ai.runtime.permissions import PermissionMode
from app.ai.runtime.stream_sink import put_bounded
from app.ai.runtime.tool_filter import evaluate_tools_for_allowlist
from app.ai.runtime.react_loop import run_parallel_agent
from app.ai.tools.loader import get_base_tools
from app.ai.tools.registry import get_meta
from app.services.chat.message_utils import history_to_messages

# RAG chat 不允许 LLM 调重复检索 / 写工具 / 元工具,
# 只暴露"看一眼系统状态"这种纯只读工具, 并由 READ_ONLY 权限模式兜底。
_RAG_TOOL_EXCLUDE = {
    "search_knowledge_base",
    "web_search",
    "get_current_time",
    "mcp_search_tools",
    "mcp_execute_tool",
}


@dataclass
class RagStreamMetrics:
    full_answer: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    tool_calls_count: int = 0
    tool_ms: int = 0
    failed: bool = False


def select_rag_tools() -> tuple[list[Any], dict[str, Any]]:
    """挑出 RAG chat 可用的只读工具, 并经统一 PermissionMode.READ_ONLY 评估."""
    try:
        all_tools = get_base_tools()
    except Exception as exc:
        logger.warning(
            f"[rag] get_base_tools 失败, 退化为无工具模式: {type(exc).__name__}: {exc}"
        )
        return [], {}
    candidates = [
        t
        for t in all_tools
        if get_meta(t.name).read_only and t.name not in _RAG_TOOL_EXCLUDE
    ]
    if not candidates:
        return [], {}
    return evaluate_tools_for_allowlist(
        candidates,
        allowed_names={t.name for t in candidates},
        mode=PermissionMode.READ_ONLY,
        include_auto_readonly=False,
        allow_lazy_mcp=False,
    )


async def stream_rag_answer(
    *,
    session_id: str,
    recent_messages: list[dict[str, Any]],
    user_prompt: str,
    rag_tools: list[Any],
    rag_decisions: dict[str, Any],
    metrics: RagStreamMetrics,
) -> AsyncIterator[dict[str, Any]]:
    """执行 Stage 3 LLM 生成 (支持工具增强回合与纯流式退化), 实时产出事件并填充 metrics."""
    harness = get_agent_harness()
    tools_enabled = bool(rag_tools)
    llm = get_chat_llm(
        model=harness.rag_chat_model(),
        temperature=0.3,
        streaming=True,
        thinking=True,
    )

    if tools_enabled:
        sink_q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2048)
        sentinel = object()

        history_msgs: list[tuple[str, str]] = []
        for m in history_to_messages(recent_messages):
            role = "user" if isinstance(m, HumanMessage) else "assistant"
            history_msgs.append((role, content_to_text(m.content)))
        history_msgs.append(("user", user_prompt))

        async def _runner() -> dict[str, Any]:
            try:
                policy = harness.rag_tool_policy()
                return await run_parallel_agent(
                    llm=llm,
                    tools=rag_tools,
                    system_prompt=chat_prompts.rag_system_prompt(tools_enabled=True),
                    inputs={"messages": history_msgs},
                    max_iters=policy.max_iters,
                    max_parallel=policy.max_parallel,
                    decisions=rag_decisions,
                )
            finally:
                await put_bounded(sink_q, {"__sentinel__": sentinel})

        with open_execution_context(
            run_kind="rag_chat",
            session_id=session_id,
            permission_mode=PermissionMode.READ_ONLY,
            token_limit=harness.max_total_tokens(),
            time_limit_ms=harness.max_total_ms(),
            sink_queue=sink_q,
            block_on_full=True,
        ):
            runner_task = asyncio.create_task(_runner())

        try:
            while True:
                ev = await sink_q.get()
                if ev.get("__sentinel__") is sentinel:
                    break
                etype = ev.get("type")
                if etype == "step_token":
                    content = ev.get("content", "")
                    if content:
                        metrics.full_answer += content
                        yield {"type": "token", "content": content}
                elif etype == "tool_call":
                    metrics.tool_calls_count += 1
                    name = ev.get("name") or "?"
                    elapsed_ms = int(ev.get("elapsed_ms") or 0)
                    metrics.tool_ms += elapsed_ms
                    status = ev.get("status") or "?"
                    yield {
                        "type": "progress",
                        "stage": "tool_call",
                        "label": f"调用工具 {name}",
                        "detail": f"{elapsed_ms}ms · {status}",
                        "elapsed_ms": elapsed_ms,
                        "data": {
                            "name": name,
                            "elapsed_ms": elapsed_ms,
                            "status": status,
                            "result_chars": ev.get("result_chars"),
                            "read_only": ev.get("read_only", True),
                        },
                    }
                elif etype == "usage":
                    metrics.input_tokens += int(ev.get("input_tokens") or 0)
                    metrics.output_tokens += int(ev.get("output_tokens") or 0)
                    metrics.total_tokens += int(ev.get("total_tokens") or 0)

            try:
                result = await runner_task
            except Exception as exc:
                logger.exception(f"[rag] tool runner 异常: {exc}")
                metrics.failed = True
                yield {
                    "type": "error",
                    "message": f"工具回合失败: {type(exc).__name__}: {exc}",
                }
                return

            last_msg = result.get("messages", [])
            answer_from_result = ""
            if last_msg:
                tail = last_msg[-1]
                answer_from_result = content_to_text(getattr(tail, "content", "")) or ""
            if not metrics.full_answer and answer_from_result:
                metrics.full_answer = answer_from_result
                yield {"type": "token", "content": answer_from_result}
            elif not metrics.full_answer and not answer_from_result:
                fallback = (
                    "已调用工具采集实时数据, 但模型未给出文字总结. "
                    "请在后续问题里要求'综合上面工具结果给我一段总结'."
                )
                metrics.full_answer = fallback
                yield {"type": "token", "content": fallback}
        except Exception as exc:
            logger.exception(f"[rag] 工具回合主循环异常: {exc}")
            metrics.failed = True
            yield {
                "type": "error",
                "message": f"工具回合失败: {type(exc).__name__}: {exc}",
            }
            return
        finally:
            if not runner_task.done():
                runner_task.cancel()
            try:
                await runner_task
            except (asyncio.CancelledError, Exception):
                pass

        if metrics.total_tokens == 0:
            metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
        return

    # 退化路径: 无工具时纯流式输出
    messages = [
        SystemMessage(content=chat_prompts.rag_system_prompt(tools_enabled=False)),
        *history_to_messages(recent_messages),
        HumanMessage(content=user_prompt),
    ]
    try:
        async for chunk in llm.astream(messages):
            ak = getattr(chunk, "additional_kwargs", None)
            reasoning = (
                ak.get("reasoning_content") if isinstance(ak, dict) else None
            )
            if reasoning:
                yield {"type": "thinking", "content": reasoning}
            content = content_to_text(chunk.content)
            if content:
                metrics.full_answer += content
                yield {"type": "token", "content": content}
            um = getattr(chunk, "usage_metadata", None)
            if um:
                metrics.input_tokens = max(
                    metrics.input_tokens, int(um.get("input_tokens") or 0)
                )
                metrics.output_tokens = max(
                    metrics.output_tokens, int(um.get("output_tokens") or 0)
                )
                metrics.total_tokens = max(
                    metrics.total_tokens, int(um.get("total_tokens") or 0)
                )
        if metrics.total_tokens == 0:
            metrics.total_tokens = metrics.input_tokens + metrics.output_tokens
    except Exception as exc:
        logger.exception(f"[rag] LLM 调用失败: {exc}")
        metrics.failed = True
        yield {
            "type": "error",
            "message": f"LLM 调用失败: {type(exc).__name__}: {exc}",
        }
