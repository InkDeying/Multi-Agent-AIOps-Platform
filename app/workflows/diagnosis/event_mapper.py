"""LangGraph 节点输出 -> 统一诊断运行时事件信封映射.

同时处理 fast 图节点 (skill_router / planner / executor / replanner) 与
deep 图节点 (correlation_context / investigation_controller / evidence_plan /
specialists / evidence_reducer / rca_judge / remediation_planner / report),
产出 API SSE 流与 Worker 审计共用的 RuntimeEvent。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

RuntimeEvent = dict[str, Any]


def make_event(
    event_type: str, stage: str, message: str = "", **data: Any
) -> RuntimeEvent:
    """构造统一的事件信封 (API SSE 流和 Worker 审计共用同一格式)."""
    return {"type": event_type, "stage": stage, "message": message, "data": data}


async def convert_node_event(
    node_name: str, node_output: dict[str, Any]
) -> AsyncIterator[RuntimeEvent]:
    """把单个 LangGraph 节点输出转换成零或多条 RuntimeEvent."""
    if node_name == "skill_router":
        skill_name = node_output.get("selected_skill", "")
        reason = node_output.get("skill_reason", "")
        response = node_output.get("response", "")
        yield make_event(
            "skill_selected",
            "skill_selected",
            message=f"已选定 Skill: {skill_name}",
            skill=skill_name,
            reason=reason,
        )
        if response:
            yield make_event(
                "report",
                "report_generated",
                message="Router 已终止诊断",
                report=response,
            )

    elif node_name == "planner":
        plan = node_output.get("plan", [])
        yield make_event(
            "plan",
            "plan_created",
            message=f"诊断计划已生成, 共 {len(plan)} 步",
            plan=plan,
        )

    elif node_name == "executor":
        past = node_output.get("past_steps", [])
        iteration = node_output.get("iteration", 0)
        if past:
            step, result = past[-1]
            preview = result[:200] + ("..." if len(result) > 200 else "")
            yield make_event(
                "step_complete",
                "step_executed",
                message=f"完成第 {iteration} 步",
                iteration=iteration,
                step=step,
                result_preview=preview,
            )

    elif node_name == "replanner":
        response = node_output.get("response", "")
        new_plan = node_output.get("plan", [])
        if response:
            yield make_event(
                "report",
                "report_generated",
                message="最终诊断报告已生成",
                report=response,
            )
        elif new_plan:
            yield make_event(
                "replan",
                "plan_updated",
                message=f"调整计划, 剩余 {len(new_plan)} 步",
                plan=new_plan,
            )

    elif node_name == "investigation_controller":
        review = node_output["review"]
        yield make_event("investigation_review", "investigation_reviewed",
                         message=f"第 {review['round_no']} 轮复核：{review['stop_reason'] or '继续取证'}",
                         **review)
    elif node_name == "evidence_plan":
        plan = node_output.get("evidence_plan", {}) or {}
        agents = plan.get("agents", []) or []
        details = {}
        if plan.get("assignments"):
            checks = [{**item["meta"], "question": item["question"], "tests": item["tests"],
                       "basis": item["basis"]} for item in plan["assignments"].values()]
            details = {"round_no": node_output["round_no"], "checks": checks,
                       "investigation_id": checks[0]["investigation_id"]}
        yield make_event(
            "evidence_plan",
            "evidence_planned",
            message=f"取证计划: 派出 {len(agents)} 个专业 Agent",
            agents=agents,
            strategy=plan.get("strategy", ""),
            **details,
        )

    elif node_name in {"log_agent", "metric_agent", "infra_agent", "runbook_agent", "correlation_context"}:
        new_evs = node_output.get("evidences", []) or []
        for ev in new_evs:
            if node_name == "correlation_context" and not ev["metadata"].get("investigation_id"):
                continue
            summary_full = str(ev.get("summary") or "")
            yield make_event(
                "evidence",
                f"{node_name}_evidence",
                message=summary_full[:200],
                agent=node_name,
                source=str(ev.get("source", "")),
                evidence_type=str(ev.get("type", "")),
                summary=summary_full,
                content=ev.get("content") or {},
                metadata=ev.get("metadata") or {},
            )

    elif node_name == "evidence_reducer":
        cands = node_output.get("candidates", []) or []
        yield make_event(
            "candidates",
            "candidates_reduced",
            message=f"归并得到 {len(cands)} 个候选根因",
            candidates=cands,
            **node_output.get("round_summary", {}),
        )

    elif node_name == "rca_judge":
        rca = node_output.get("rca", {}) or {}
        if rca:
            yield make_event(
                "rca",
                "rca_judged",
                message=str(rca.get("root_cause") or "")[:200],
                rca=rca,
            )

    elif node_name == "remediation_planner":
        rem = node_output.get("remediation", {}) or {}
        if rem:
            yield make_event(
                "remediation",
                "remediation_planned",
                message=(
                    "处置建议待人工确认"
                    if rem.get("requires_human_confirm")
                    else "处置建议已生成"
                ),
                remediation=rem,
            )

    elif node_name == "report":
        response = node_output.get("response", "")
        if response:
            yield make_event(
                "report",
                "report_generated",
                message="深度诊断报告已生成",
                report=response,
                deep=True,
            )
