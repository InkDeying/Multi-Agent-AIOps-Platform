"""统一 Agent 运行上下文 (ExecutionContext) 与运行时预算追踪 (BudgetTracker).

将原先分散在多个模块的隐式运行态 (permission_mode、token/耗时硬预算、task/session
关联标识、stream_sink 绑定) 收口到统一的 ContextVar 上下文, 供 fast / deep /
lazy_mcp / rag_chat 共享。
"""

from __future__ import annotations

import asyncio
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from app.ai.runtime.permissions import PermissionMode
from app.ai.runtime.stream_sink import reset_sink, set_sink


@dataclass
class BudgetTracker:
    """运行中实时累加 token 与耗时, 支持硬上限中止."""

    token_limit: int = 0
    time_limit_ms: int = 0
    started_monotonic: float = field(default_factory=time.perf_counter)
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    usage_missing: bool = False

    def record_usage(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        total_tokens: int = 0,
    ) -> None:
        in_tok = max(0, int(input_tokens or 0))
        out_tok = max(0, int(output_tokens or 0))
        tot_tok = max(0, int(total_tokens or 0)) or (in_tok + out_tok)
        self.input_tokens += in_tok
        self.output_tokens += out_tok
        self.total_tokens += tot_tok

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started_monotonic) * 1000)

    def exceeded_reason(self) -> str | None:
        """命中硬预算上限时返回原因码, 否则返回 None."""
        if self.token_limit > 0 and self.usage_missing:
            return "usage_missing"
        if self.token_limit > 0 and self.total_tokens >= self.token_limit:
            return "total_tokens_exceeded"
        if self.time_limit_ms > 0 and self.elapsed_ms >= self.time_limit_ms:
            return "total_ms_exceeded"
        return None


@dataclass
class ExecutionContext:
    """单次 Agent / RAG 执行流的统一运行上下文."""

    run_kind: str = "aiops_diagnosis"
    session_id: str = "default"
    task_id: str = ""
    incident_group_id: str = ""
    permission_mode: PermissionMode = PermissionMode.NORMAL
    budget: BudgetTracker = field(default_factory=BudgetTracker)


_execution_context_var: ContextVar[ExecutionContext | None] = ContextVar(
    "agent_execution_context", default=None
)


def get_execution_context() -> ExecutionContext | None:
    """获取当前协程作用域下的 ExecutionContext (未设置时返回 None)."""
    return _execution_context_var.get()


@contextmanager
def open_execution_context(
    *,
    run_kind: str = "aiops_diagnosis",
    session_id: str = "default",
    task_id: str = "",
    incident_group_id: str = "",
    permission_mode: PermissionMode = PermissionMode.NORMAL,
    token_limit: int = 0,
    time_limit_ms: int = 0,
    sink_queue: "asyncio.Queue[dict[str, Any]] | None" = None,
    block_on_full: bool = False,
) -> Iterator[ExecutionContext]:
    """绑定并在退出时自动还原 ExecutionContext (及可选的 stream_sink)."""
    ctx = ExecutionContext(
        run_kind=run_kind,
        session_id=session_id,
        task_id=task_id,
        incident_group_id=incident_group_id,
        permission_mode=permission_mode,
        budget=BudgetTracker(
            token_limit=max(0, int(token_limit)),
            time_limit_ms=max(0, int(time_limit_ms)),
        ),
    )
    ctx_token = _execution_context_var.set(ctx)
    sink_tokens = (
        set_sink(sink_queue, block_on_full=block_on_full)
        if sink_queue is not None
        else None
    )
    try:
        yield ctx
    finally:
        if sink_tokens is not None:
            reset_sink(sink_tokens)
        _execution_context_var.reset(ctx_token)
