"""Agent Runtime 策略中枢.

集中管理跨工作流与问答服务复用的模型档位解析、运行上限、预算评估与异常归类。
完全领域无关: 不包含任何 fast / deep / chat 专属 Prompt 文本或业务降级逻辑。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.ai.runtime.budget import (
    HarnessBudgetStatus,
    HarnessUsageStats,
    build_budget_event,
    build_usage_stats_event,
    evaluate_budget,
)
from app.ai.runtime.errors import ErrorKind, classify_error
from app.core.config import settings

__all__ = [
    "AgentHarness",
    "ErrorKind",
    "HarnessBudgetStatus",
    "HarnessUsageStats",
    "ToolRunnerPolicy",
    "get_agent_harness",
]


@dataclass(frozen=True)
class ToolRunnerPolicy:
    """交给 ``react_loop.run_parallel_agent`` 的循环与并发上限."""

    max_iters: int
    max_parallel: int


class AgentHarness:
    # ==================== 模型档位 ====================
    def router_model(self) -> str:
        return settings.dashscope_router_model

    def planner_model(self) -> str:
        return settings.agent_planner_model or settings.dashscope_router_model

    def executor_model(self) -> str:
        return settings.agent_executor_model or settings.dashscope_chat_model

    def replanner_model(self) -> str:
        return settings.agent_planner_model or settings.dashscope_router_model

    def report_model(self) -> str:
        return settings.agent_report_model or settings.dashscope_chat_model

    def report_decision_model(self) -> str:
        return settings.agent_planner_model or settings.dashscope_router_model

    def rag_chat_model(self) -> str:
        return settings.dashscope_chat_model

    # ==================== 运行上限 ====================
    def default_permission_mode(self) -> str:
        return settings.permission_mode

    def agent_max_concurrency(self) -> int:
        return settings.agent_max_concurrency

    def max_total_tokens(self) -> int:
        return max(0, settings.harness_max_total_tokens)

    def max_total_ms(self) -> int:
        return max(0, settings.harness_max_total_ms)

    def budget_warn_ratio(self) -> float:
        return min(1.0, max(0.0, settings.harness_budget_warn_ratio))

    def max_agent_steps(self) -> int:
        return settings.agent_max_steps

    def graph_recursion_limit(self) -> int:
        return self.max_agent_steps() * 3 + 5

    def max_reroutes(self) -> int:
        return settings.agent_max_reroutes

    def min_reroute_past_steps(self) -> int:
        return settings.agent_reroute_min_past_steps

    def replanner_past_step_chars(self) -> int:
        return max(200, settings.agent_replanner_past_step_chars)

    def executor_parallel_enabled(self) -> bool:
        return settings.executor_parallel_enabled

    def executor_policy(self) -> ToolRunnerPolicy:
        return ToolRunnerPolicy(
            max_iters=settings.executor_max_iters,
            max_parallel=settings.executor_max_parallel,
        )

    def rag_tool_policy(self) -> ToolRunnerPolicy:
        return ToolRunnerPolicy(
            max_iters=settings.rag_chat_max_tool_rounds,
            max_parallel=4,
        )

    # ==================== 预算 ====================
    def evaluate_budget(self, stats: HarnessUsageStats) -> HarnessBudgetStatus:
        return evaluate_budget(
            stats,
            token_limit=self.max_total_tokens(),
            time_limit=self.max_total_ms(),
            warn_ratio=self.budget_warn_ratio(),
        )

    def build_usage_stats_event(self, stats: HarnessUsageStats) -> dict[str, Any]:
        return build_usage_stats_event(stats)

    def build_budget_event(self, status: HarnessBudgetStatus) -> dict[str, Any] | None:
        return build_budget_event(status)

    # ==================== 异常归类 ====================
    def classify_error(self, exc: BaseException) -> ErrorKind:
        return classify_error(exc)


_agent_harness = AgentHarness()


def get_agent_harness() -> AgentHarness:
    return _agent_harness
