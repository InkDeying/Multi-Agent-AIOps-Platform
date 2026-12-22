"""共享诊断图运行器.

API SSE 流服务与后台 Worker 审计包装的统一图执行入口:
  - 负责 fast / deep 诊断图的懒编译缓存与模式决议
  - 负责预加载 deep 任务上下文或 fast Wiki 经验并注入 State
  - 在统一 ``ExecutionContext`` 下执行图流并转发结构化 ``RuntimeEvent``
  - 诊断完成后通过 ``wiki_hooks`` 在受控后台任务中沉淀经验

本模块不感知 HTTP、SSE、Redis 队列或 Postgres 审计写入。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from loguru import logger

from app.ai.runtime.budget import HarnessUsageStats
from app.ai.runtime.execution_context import open_execution_context
from app.ai.runtime.permissions import parse_permission_mode
from app.ai.runtime.policy import get_agent_harness
from app.ai.runtime.stream_sink import put_bounded
from app.domain.incidents.models import DiagnosisMode, parse_diagnosis_mode
from app.workflows.diagnosis.event_mapper import (
    RuntimeEvent,
    convert_node_event,
    make_event,
)
from app.workflows.diagnosis.wiki_hooks import (
    drain_background_wiki_tasks,
    schedule_wiki_ingest,
)
from app.workflows.transitions import ROUTER_OUT_OF_SCOPE

ReportHook = Callable[[str, RuntimeEvent], Awaitable[None]]

_graph_plain = None
_deep_graph_plain = None
_investigation_graph = None


async def get_diagnosis_graph():
    """返回进程级缓存的 fast 诊断图 (懒构建)."""
    global _graph_plain
    if _graph_plain is None:
        from app.workflows.fast import build_fast_graph

        _graph_plain = build_fast_graph()
    return _graph_plain


async def get_deep_diagnosis_graph(*, investigate=False):
    """返回进程级缓存的 deep 诊断图 (懒构建)."""
    global _deep_graph_plain, _investigation_graph
    if investigate:
        if _investigation_graph is None:
            from app.workflows.deep import build_deep_graph

            _investigation_graph = build_deep_graph(investigate=True)
        return _investigation_graph
    if _deep_graph_plain is None:
        from app.workflows.deep import build_deep_graph

        _deep_graph_plain = build_deep_graph()
    return _deep_graph_plain


def normalize_diagnosis_mode(value: str | DiagnosisMode | None) -> DiagnosisMode:
    """把外部传入的模式字符串归一化成内部 DiagnosisMode 枚举."""
    return parse_diagnosis_mode(value)


def resolve_effective_mode(
    requested_mode: str | DiagnosisMode | None,
) -> tuple[DiagnosisMode, DiagnosisMode, bool]:
    """把请求模式解析成当前配置下实际执行的模式 (受 deep_diagnosis_enabled 控制)."""
    from app.core.config import settings

    requested = normalize_diagnosis_mode(requested_mode)
    if requested == DiagnosisMode.DEEP and settings.deep_diagnosis_enabled:
        return requested, DiagnosisMode.DEEP, False
    effective = DiagnosisMode.FAST
    group_agent_reserved = requested == DiagnosisMode.DEEP
    return requested, effective, group_agent_reserved


async def _run_report_hook(
    report_hook: ReportHook | None,
    *,
    session_id: str,
    event: RuntimeEvent,
) -> None:
    """执行调用方注入的报告副作用 (例如短期会话报告缓存), 失败时仅记录日志."""
    if report_hook is None:
        return
    try:
        await report_hook(session_id, event)
    except Exception as exc:
        logger.warning(
            f"[DiagnosisRunner] report hook 失败 session={session_id}: "
            f"{type(exc).__name__}: {exc}"
        )


async def run_diagnosis_graph(
    query: str,
    *,
    session_id: str = "default",
    diagnosis_mode: str | DiagnosisMode = DiagnosisMode.FAST,
    alert_signature: str = "",
    task_id: str = "",
    incident_group_id: str = "",
    incident_id: str = "",
    report_hook: ReportHook | None = None,
    worker_deadline: float | None = None,
) -> AsyncIterator[RuntimeEvent]:
    """执行 fast 或 deep LangGraph 诊断图并产出结构化 RuntimeEvent 流."""
    requested_mode, effective_mode, group_agent_reserved = resolve_effective_mode(
        diagnosis_mode
    )
    harness = get_agent_harness()
    started = time.monotonic()
    total_t0 = time.perf_counter()
    input_tokens = output_tokens = total_tokens = 0
    tool_calls_count = tool_ms = 0

    logger.info(
        f"[DiagnosisRunner] session={session_id} | "
        f"requested_mode={requested_mode.value} | effective_mode={effective_mode.value} | "
        f"query={query[:100]}..."
    )

    yield make_event(
        "start",
        "diagnosis_init",
        message="开始故障诊断",
        query=query,
        session_id=session_id,
        requested_mode=requested_mode.value,
        effective_mode=effective_mode.value,
    )
    if effective_mode == DiagnosisMode.DEEP:
        mode_message = "深度诊断图: 多 Agent 取证与 RCA"
    elif group_agent_reserved:
        mode_message = "deep 模式已关闭, 本次回落到 fast Plan-Execute-Replan"
    else:
        mode_message = "fast 模式: Plan-Execute-Replan 诊断"
    yield make_event(
        "mode_selected",
        "diagnosis_mode",
        message=mode_message,
        requested_mode=requested_mode.value,
        effective_mode=effective_mode.value,
        group_agent_reserved=group_agent_reserved,
    )

    rounds = 0
    if effective_mode == DiagnosisMode.DEEP:
        from app.core.config import settings

        rounds = settings.deep_investigation_max_rounds
        graph = await get_deep_diagnosis_graph(investigate=bool(rounds))
    else:
        graph = await get_diagnosis_graph()

    token_queue: asyncio.Queue[RuntimeEvent] = asyncio.Queue(maxsize=2048)
    done_sentinel: RuntimeEvent = {"__done__": True}
    perm_mode = parse_permission_mode(harness.default_permission_mode())

    graph_config: dict[str, Any] = {"recursion_limit": harness.graph_recursion_limit()}
    graph_input: dict[str, Any] = {
        "input": query,
        "diagnosis_mode": effective_mode.value,
        "requested_diagnosis_mode": requested_mode.value,
        "alert_signature": alert_signature,
        "permission_mode": perm_mode.value,
    }
    if effective_mode == DiagnosisMode.DEEP:
        from app.workflows.diagnosis.deep_context import build_deep_context

        graph_input.update(
            await build_deep_context(
                query=query,
                task_id=task_id,
                incident_group_id=incident_group_id,
                incident_id=incident_id,
                alert_signature=alert_signature,
            )
        )
        if rounds:
            from app.workflows.diagnosis.deep_context import investigation_context

            deadline = started + 90
            if harness.max_total_ms():
                deadline = min(deadline, started + harness.max_total_ms() / 1000)
            if worker_deadline is not None:
                deadline = min(deadline, worker_deadline - 2)
            graph_config["recursion_limit"] = max(graph_config["recursion_limit"], 8 + 4 * rounds)
            graph_input.update(await investigation_context(graph_input, rounds, deadline))
    else:
        from app.ai.wiki.store import recall_block

        graph_input["wiki_context"] = await recall_block(
            query=query, signature=alert_signature
        )

    final_report = ""
    skip_wiki_ingest = False

    async def _graph_runner() -> None:
        try:
            async for event in graph.astream(graph_input, config=graph_config):
                await token_queue.put({"__node__": event})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await token_queue.put({"__error__": exc})
        finally:
            await put_bounded(token_queue, done_sentinel)

    with open_execution_context(
        run_kind="aiops_diagnosis",
        session_id=session_id,
        task_id=task_id,
        incident_group_id=incident_group_id,
        permission_mode=perm_mode,
        token_limit=harness.max_total_tokens(),
        time_limit_ms=harness.max_total_ms(),
        sink_queue=token_queue,
        block_on_full=False,
    ) as ctx:
        runner_task = asyncio.create_task(_graph_runner())

    try:
        while True:
            item = await token_queue.get()
            if item is done_sentinel:
                if runner_task.cancelled() or runner_task.cancelling():
                    raise asyncio.CancelledError
                break
            if "__error__" in item:
                exc = item["__error__"]
                logger.exception(
                    f"[DiagnosisRunner] session={session_id} | 诊断异常: {exc}"
                )
                yield make_event(
                    "error",
                    "diagnosis_failed",
                    message=f"诊断失败: {type(exc).__name__}: {exc}",
                    error_type=type(exc).__name__,
                )
                return
            if "__node__" in item:
                event = item["__node__"]
                for node_name, node_output in event.items():
                    for transition in (node_output or {}).get("transition_history") or []:
                        reason = transition.get("reason", "unknown")
                        if reason == ROUTER_OUT_OF_SCOPE:
                            skip_wiki_ingest = True
                        yield make_event(
                            "transition",
                            reason,
                            message=transition.get("detail", ""),
                            node=transition.get("node", node_name),
                            ts=transition.get("ts", ""),
                            reason=transition.get("reason", ""),
                        )
                    async for runtime_event in convert_node_event(node_name, node_output):
                        if runtime_event.get("type") == "rca":
                            verdict = runtime_event["data"]["rca"].get("verdict")
                            if verdict in {"tentative", "inconclusive"}:
                                skip_wiki_ingest = True
                        if runtime_event.get("type") == "report":
                            report_text = (runtime_event.get("data") or {}).get("report") or ""
                            if report_text:
                                final_report = report_text
                            await _run_report_hook(
                                report_hook,
                                session_id=session_id,
                                event=runtime_event,
                            )
                        yield runtime_event
                continue

            event_type = item.get("type", "token")
            payload = {key: value for key, value in item.items() if key != "type"}
            if event_type == "usage":
                input_tokens += int(payload.get("input_tokens") or 0)
                output_tokens += int(payload.get("output_tokens") or 0)
                total_tokens += int(payload.get("total_tokens") or 0)
            elif event_type == "tool_call":
                tool_calls_count += 1
                tool_ms += int(payload.get("elapsed_ms") or 0)
            yield make_event(event_type, event_type, message="", **payload)

        total_ms = int((time.perf_counter() - total_t0) * 1000)
        if rounds:
            input_tokens = max(input_tokens, ctx.budget.input_tokens)
            output_tokens = max(output_tokens, ctx.budget.output_tokens)
            total_tokens = max(total_tokens, ctx.budget.total_tokens)
        if total_tokens == 0:
            total_tokens = input_tokens + output_tokens
        usage_stats = HarnessUsageStats(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            total_ms=total_ms,
            tool_calls=tool_calls_count,
            tool_ms=tool_ms,
            run_kind="aiops_diagnosis",
        )
        budget_event = harness.build_budget_event(harness.evaluate_budget(usage_stats))
        if budget_event:
            yield make_event(
                budget_event["type"],
                budget_event["stage"],
                message=budget_event.get("detail", ""),
                **(budget_event.get("data") or {}),
            )
        stats_event = harness.build_usage_stats_event(usage_stats)
        if rounds:
            stats_event["data"]["usage_missing"] = ctx.budget.usage_missing
        yield make_event(
            stats_event["type"],
            stats_event["stage"],
            message=stats_event.get("detail", ""),
            **(stats_event.get("data") or {}),
        )
        yield make_event("complete", "diagnosis_complete", message="诊断流程完成")

        if final_report and not skip_wiki_ingest:
            schedule_wiki_ingest(
                query=query,
                report_text=final_report,
                signature=alert_signature,
                session_id=session_id,
                mode=effective_mode.value,
            )

    except asyncio.CancelledError:
        logger.info(f"[DiagnosisRunner] session={session_id} | 运行取消")
        runner_task.cancel()
        raise
    except Exception as exc:
        logger.exception(f"[DiagnosisRunner] session={session_id} | 诊断异常: {exc}")
        yield make_event(
            "error",
            "diagnosis_failed",
            message=f"诊断失败: {type(exc).__name__}: {exc}",
            error_type=type(exc).__name__,
        )
    finally:
        if not runner_task.done():
            runner_task.cancel()
            try:
                await runner_task
            except (asyncio.CancelledError, Exception):
                pass


__all__ = [
    "ReportHook",
    "RuntimeEvent",
    "drain_background_wiki_tasks",
    "get_deep_diagnosis_graph",
    "get_diagnosis_graph",
    "make_event",
    "normalize_diagnosis_mode",
    "resolve_effective_mode",
    "run_diagnosis_graph",
]
