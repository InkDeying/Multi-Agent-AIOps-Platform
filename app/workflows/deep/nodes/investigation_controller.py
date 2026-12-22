"""唯一的跨轮决策入口。提案不直接触发工具。"""

import json

from pydantic import ValidationError

from app.ai.llm.structured import ainvoke_structured
from app.ai.runtime.execution_context import get_execution_context
from app.ai.runtime.stream_sink import emit
from app.workflows.deep.investigation import Proposal, remaining, timebox
from app.workflows.deep.investigation_policy import (
    assess,
    decide,
    seed_hypotheses,
    select_checks,
    validate_proposal,
)
from app.workflows.deep.prompts import INVESTIGATION_PROMPT
from app.workflows.deep.nodes.evidence_plan import _route_by_keywords
from app.workflows.deep.specialists.probes import PROBES, eligible
from app.workflows.transitions import DEEP_REVIEWED, make_transition


def initial_checks(state, choices, hypotheses):
    agents, _ = _route_by_keywords(state["input"])
    tests = [h["id"] for h in hypotheses]
    checks = []
    for name, binding in choices.items():
        if name.startswith("kb.") and binding["agent"] not in agents:
            continue
        if not any(c["agent"] == binding["agent"] for c in checks):
            checks.append(
                dict(
                    **binding,
                    probe=name,
                    tests=tests,
                    question=PROBES[name].question,
                    basis=[],
                )
            )
    return checks[:4]


async def record_usage(message):
    usage = getattr(message, "usage_metadata", None) or {}
    raw = (getattr(message, "response_metadata", None) or {}).get("token_usage") or {}
    incoming = int(usage.get("input_tokens") or raw.get("prompt_tokens") or 0)
    outgoing = int(usage.get("output_tokens") or raw.get("completion_tokens") or 0)
    total = int(
        usage.get("total_tokens") or raw.get("total_tokens") or incoming + outgoing
    )
    data = dict(input_tokens=incoming, output_tokens=outgoing, total_tokens=total)
    ctx = get_execution_context()
    if ctx:
        ctx.budget.record_usage(**data)
        ctx.budget.usage_missing |= total == 0
        await emit({"type": "usage", **data, "usage_missing": total == 0})


async def propose(state, hypotheses, choices):
    from app.ai.llm.factory import get_chat_llm
    from app.ai.runtime.policy import get_agent_harness

    harness = get_agent_harness()
    model = harness.report_model() if state["round_no"] else harness.planner_model()
    payload = {
        "incident": state["input"][:1600],
        "scope": state["scope"],
        "hypotheses": hypotheses,
        "facts": state.get("facts", {}),
        "outcomes": state.get("outcomes", {}),
        "available": {k: [v["agent"], PROBES[k].question] for k, v in choices.items()},
        "remaining_rounds": state["limits"]["rounds"] - state["round_no"],
        "history": [
            e["summary"][:200]
            for e in state.get("evidences", [])
            if e["source"] == "incident_history"
        ],
    }
    return await ainvoke_structured(
        llm=get_chat_llm(model=model, temperature=0, streaming=False),
        schema_cls=Proposal,
        model_name=model,
        on_response=record_usage,
        messages=[
            {"role": "system", "content": INVESTIGATION_PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
    )


async def investigation_controller_node(state):
    completed = state["round_no"]
    limit = state["limits"]["rounds"]
    prior = state.get("hypotheses", seed_hypotheses(state["scope"], state["input"]))
    choices = eligible(state) if completed < limit else {}
    checks, gaps = [], list(state.get("gaps", []))
    update = dict(hypotheses=prior, preferred=None, confidence=None)
    error = None
    if remaining(state) and (choices or state.get("facts")):
        try:
            async with timebox(state):
                proposal = await propose(state, prior, choices)
            facts = state.get("facts", {})
            hypotheses, missing = validate_proposal(proposal, prior, facts)
            checks = select_checks(proposal, choices, facts, completed)
            gaps.extend(missing)
            update.update(
                hypotheses=hypotheses,
                preferred=proposal.preferred,
                confidence=proposal.confidence,
            )
        except Exception as exc:
            if not completed:
                gaps.append("初始规划不可用，采用受限检查")
                checks = initial_checks(state, choices, prior)
            else:
                error = (
                    "invalid_proposal"
                    if isinstance(exc, (ValidationError, ValueError))
                    else "review_unavailable"
                )
                gaps.append("模型复核失败，未采纳其结论")
    lead, supported = assess({**state, **update})
    decision, verdict, reason = decide(
        completed=completed,
        limit=limit,
        budget_stop=not remaining(state),
        review_error=error,
        supported=supported,
        has_lead=bool(lead),
        progress=state.get("progress", False),
        fresh_checks=checks,
    )
    if reason == "no_viable_check":
        gaps.append("无可继续的检查，请核对目标实例、监控接入与时间范围")
    if reason == "budget_exhausted":
        gaps.append("调查预算耗尽，已停止补查")
    for ref, item in state.get("outcomes", {}).items():
        if item["kind"] == "gap":
            gaps.append(f"{ref} {item['probe']} 未取得可用观测")
    update.update(
        decision=decision,
        verdict=verdict,
        stop_reason=reason,
        gaps=list(dict.fromkeys(gaps)),
    )
    return {
        **update,
        "checks": checks if decision == "collect" else [],
        "review": {
            **update,
            "investigation_id": state["investigation_id"],
            "round_no": completed,
        },
        "transition_history": [
            make_transition(
                "investigation_controller",
                DEEP_REVIEWED,
                f"round={completed} {reason or decision}",
            )
        ],
    }
