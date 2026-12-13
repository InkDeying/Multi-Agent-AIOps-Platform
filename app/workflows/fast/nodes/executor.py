"""Executor 节点: 执行 plan[0], 用工具收集信息.

设计要点:
  - 统一走 app.harness.runtime.tool_runner.run_parallel_agent:
      - ``executor_parallel_enabled=True``  → 按 ToolMeta.concurrency_safe 切批并行;
      - ``executor_parallel_enabled=False`` → ``max_parallel=1`` 严格串行。
    两条模式共享同一套 PermissionMode / 人工审批 / 预算止损 / 超时 / tool_call 审计,
    不再使用绕过审批的 ``create_agent`` 串行分支。
  - 工具来自 ``app.ai.tools.loader.get_all_tools()``, 每次按当前 Skill 与
    PermissionMode 动态过滤 (避免 ``/skills/reload`` 后进程缓存残留旧绑定)。
  - 每次执行后, 把 ``(step, result)`` 追加到 ``past_steps``。
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from langchain_core.tools import BaseTool
from loguru import logger

from app.workflows.fast.state import PlanExecuteState
from app.ai.tools.loader import get_all_tools
from app.ai.llm.factory import get_chat_llm
from app.ai.runtime.policy import get_agent_harness
from app.workflows.fast import prompts as fast_prompts
from app.ai.runtime.execution_context import get_execution_context
from app.ai.runtime.permissions import (
    PermissionDecision,
    PermissionMode,
    parse_permission_mode,
)
from app.ai.runtime.stream_sink import emit as emit_stream, set_step
from app.ai.runtime.tool_filter import filter_tools_for_skill
from app.ai.runtime.react_loop import run_parallel_agent
from app.workflows.transitions import (
    EXECUTOR_MAX_STEPS,
    EXECUTOR_OK,
    EXECUTOR_TOOL_ERROR,
    make_transition,
)


def _prepare_executor(
    selected_skill_name: str,
    perm_mode: PermissionMode,
) -> Tuple[object, List[BaseTool], Dict[str, PermissionDecision], int]:
    """按当前 Skill 与 PermissionMode 解析模型、可见工具、权限决策与并发上限."""
    tools, decisions = filter_tools_for_skill(
        selected_skill_name, get_all_tools(), mode=perm_mode
    )
    harness = get_agent_harness()
    policy = harness.executor_policy()
    max_parallel = policy.max_parallel if harness.executor_parallel_enabled() else 1
    llm = get_chat_llm(
        model=harness.executor_model(),
        temperature=0,
        streaming=True,
    )
    logger.info(
        f"[Executor] 装配完成: skill={selected_skill_name or '(none)'} "
        f"max_parallel={max_parallel} perm={perm_mode.value} "
        f"tools={[t.name for t in tools]}"
    )
    return llm, tools, decisions, max_parallel


async def execute_node(state: PlanExecuteState) -> PlanExecuteState:
    """Executor 节点: 执行 plan[0], 把结果加到 past_steps."""
    plan = state.get("plan", [])
    if not plan:
        logger.warning("[Executor] 计划为空, 跳过")
        return {}

    current_step = plan[0]
    iteration = state.get("iteration", 0) + 1
    total_steps = len(plan)

    logger.info(f"[Executor] 第 {iteration} 步执行: {current_step}")
    set_step(iteration)
    await emit_stream(
        {
            "type": "step_start",
            "iteration": iteration,
            "step": current_step,
            "total": total_steps,
        }
    )

    harness = get_agent_harness()
    if iteration > harness.max_agent_steps():
        logger.warning(
            f"[Executor] 已达最大步数 {harness.max_agent_steps()}, 强制返回兜底结果"
        )
        logger.warning(
            f"[transition] node=executor reason={EXECUTOR_MAX_STEPS} detail=iteration={iteration}"
        )
        return {
            "past_steps": [(current_step, "[超过最大步数, 强制中止本步]")],
            "iteration": iteration,
            "transition_history": [
                make_transition("executor", EXECUTOR_MAX_STEPS, f"iteration={iteration}"),
            ],
        }

    selected_skill_name = state.get("selected_skill", "")
    exec_ctx = get_execution_context()
    raw_mode = state.get("permission_mode") or (
        exec_ctx.permission_mode.value
        if exec_ctx is not None
        else harness.default_permission_mode()
    )
    perm_mode = parse_permission_mode(raw_mode)
    llm, tools, decisions, max_parallel = _prepare_executor(
        selected_skill_name, perm_mode
    )

    task_prompt = fast_prompts.build_executor_task_prompt(
        plan=plan,
        step_index=iteration,
        total_steps=total_steps,
        current_step=current_step,
    )

    transition_reason = EXECUTOR_OK
    transition_detail = f"iter={iteration}/{total_steps}"
    try:
        policy = harness.executor_policy()
        result = await run_parallel_agent(
            llm=llm,  # type: ignore[arg-type]
            tools=tools,
            system_prompt=fast_prompts.executor_system_prompt(),
            inputs={"messages": [("user", task_prompt)]},
            max_iters=policy.max_iters,
            max_parallel=max_parallel,
            decisions=decisions,
        )
        last_msg = result["messages"][-1]
        answer = last_msg.content if hasattr(last_msg, "content") else str(last_msg)
    except Exception as e:
        logger.exception(f"[Executor] 工具调用失败: {e}")
        answer = f"[执行失败: {type(e).__name__}: {e}]"
        transition_reason = EXECUTOR_TOOL_ERROR
        transition_detail = f"{type(e).__name__}: {e}"
        logger.warning(
            f"[transition] node=executor reason={transition_reason} detail={transition_detail}"
        )

    preview = answer[:100].replace("\n", " ")
    logger.info(f"[Executor] 完成: {preview}...")

    return {
        "past_steps": [(current_step, answer)],
        "iteration": iteration,
        "transition_history": [
            make_transition("executor", transition_reason, transition_detail),
        ],
    }
