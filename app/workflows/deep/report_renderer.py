"""Deep Diagnosis 最终报告的 Markdown 渲染 (纯函数, 无 LLM 无 IO).

只负责把结构化结论排版成文本，不参与根因判定。

章节顺序是前端和审计的阅读约定, 保持稳定; Evidence 引用使用 ``ev_i``,
与 RCAJudge 的 prompt 和审计映射一致。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.workflows.deep.nodes.evidence_reducer import is_error_evidence, ref_for


STOP_LABELS = {
    "review_unavailable": "复核服务不可用", "invalid_proposal": "提案无效",
    "evidence_sufficient": "证据充分", "budget_exhausted": "运行预算耗尽",
    "round_limit": "达到轮数上限", "no_progress": "无新事实", "no_viable_check": "没有可执行的新检查",
}


def format_evidence(index: int, evidence: dict[str, Any]) -> str:
    """渲染一条 Evidence 链路，并保留失败标记。"""
    agent = (evidence.get("metadata") or {}).get("agent") or "-"
    marker = " **[ERROR]**" if is_error_evidence(evidence) else ""
    summary = str(evidence.get("summary") or "").strip().replace("\n", " ")
    return (
        f"- `[{ref_for(index, evidence)}]`{marker} "
        f"`{evidence.get('source', '')}/{evidence.get('type', '')}` "
        f"by `{agent}` — {summary[:240]}"
    )


def format_candidate(rank: int, candidate: dict[str, Any]) -> str:
    """渲染一个已排序候选根因。"""
    return (
        f"{rank}. `{candidate.get('type', '')}` "
        f"(score={candidate.get('support_score', 0):.2f}, "
        f"by {candidate.get('agent', '-')}, refs={candidate.get('evidence_ids', [])}): "
        f"{candidate.get('candidate', '')[:200]}"
    )


def format_remediation(remediation: dict[str, Any]) -> str:
    """渲染处置建议；写操作提示必须保留在最终报告中。"""
    if not remediation:
        return "_(RemediationPlanner 未运行或未产建议)_"
    steps = remediation.get("steps") or []
    need_human = remediation.get("requires_human_confirm", True)
    head = "⚠️ **以下处置含写操作, 需人工确认后执行**\n" if need_human else ""
    if not steps:
        return head + "_(暂无具体处置步骤)_"
    return head + "\n".join(
        f"{index + 1}. {step}" for index, step in enumerate(steps)
    )


def render_report(
    *,
    incident_text: str,
    task_id: str,
    incident_group_id: str,
    alert_signature: str,
    rca: dict[str, Any],
    candidates: list[dict[str, Any]],
    evidences: list[dict[str, Any]],
    remediation: dict[str, Any],
) -> tuple[str, list[str], list[str]]:
    """把 deep 图的全部结构化结论渲染成一份 Markdown 报告.

    返回:
        (报告文本, 产证成功的 agent 名单, 产证失败的 agent 名单)
    """
    # 统计哪些专业 Agent 产证成功/失败，作为报告元数据输出。
    agents_failed: list[str] = []
    agents_ok: list[str] = []
    for evidence in evidences:
        agent = (evidence.get("metadata") or {}).get("agent") or ""
        if not agent or agent == "rca_judge":
            continue
        target = agents_failed if is_error_evidence(evidence) else agents_ok
        if agent not in target:
            target.append(agent)

    via = str(rca.get("via") or "")
    confidence = rca.get("confidence")
    label = {"supported": "现场证据支持", "tentative": "待验证假设",
             "inconclusive": "证据不足"}.get(rca.get("verdict"), "最可能根因")
    root_cause = str(rca.get("root_cause") or "(未判定)")
    reasoning = str(rca.get("reasoning") or "_(无判定理由)_")

    parts = [
        "# 深度诊断报告 (Deep Diagnosis Report)",
        "",
        "## 现象",
        incident_text or "_(未提供现象描述)_",
        "",
        "## 根因判定",
        f"- **{label}**: {root_cause}",
        f"- **判定来源**: `{via or 'unknown'}`",
    ]
    if confidence is not None:
        parts.append(f"- **模型自评**: {float(confidence):.2f}")
    if rca.get("stop_reason"):
        reason = rca["stop_reason"]
        parts.append(f"- **调查轮数**: {rca['rounds']} · {STOP_LABELS.get(reason, reason)}")
        parts.append(f"- **调查 ID**: `{rca['investigation_id']}`")
        scope = rca["scope"]
        window = [datetime.fromtimestamp(scope[k], timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                  for k in ("start", "end")]
        target = " / ".join(filter(None, (scope["instance"], scope["container"])))
        if target:
            parts.append(f"- **目标**: `{target}`")
        parts.append(f"- **调查窗口（UTC）**: {' 至 '.join(window)}")
    supporting = rca.get("supporting_evidence_ids") or []
    if supporting:
        refs = ", ".join(f"`{item}`" for item in supporting)
        parts.append(f"- **关键支持证据**: {refs}")
    parts.extend(["", "**判定理由**: " + reasoning, ""])

    if rca.get("hypotheses"):
        parts.append("## 调查假设")
        for h in rca["hypotheses"]:
            parts.append(f"- **{h['id']}** {h['claim']} · 支持：{', '.join(h['support']) or '无'}"
                         f" · 反证：{', '.join(h['against']) or '无'}")
        parts.append("")
    elif candidates and not rca.get("verdict"):
        # 候选已经由 EvidenceReducer 排序，这里只负责展示，不重新排序。
        parts.append("## 候选根因 (按可能性排序)")
        parts.extend(
            format_candidate(index + 1, candidate)
            for index, candidate in enumerate(candidates)
        )
        parts.append("")

    if rca.get("gaps") or rca.get("gap_refs"):
        parts.append("## 取证缺口")
        parts.extend(f"- {s}" for s in rca.get("gaps") or rca.get("gap_refs", []))
        parts.append("")
    if evidences:
        parts.append(f"## 证据链 (共 {len(evidences)} 条)")
        parts.extend(
            format_evidence(index, evidence)
            for index, evidence in enumerate(evidences)
        )
        parts.append("")

    parts.extend(
        [
            "## 处置建议",
            format_remediation(remediation),
            "",
            "---",
            "### 元数据",
            f"- task_id: `{task_id or '-'}`",
            f"- incident_group_id: `{incident_group_id or '-'}`",
            f"- alert_signature: `{alert_signature or '-'}`",
            f"- 产证成功 Agent: "
            f"{', '.join(f'`{agent}`' for agent in agents_ok) or '_(无)_'}",
        ]
    )
    if agents_failed:
        failed = ", ".join(f"`{agent}`" for agent in agents_failed)
        parts.append(f"- 产证失败 Agent: {failed} ⚠️")
    parts.append("- 诊断模式: `deep` (独立诊断图)")

    return "\n".join(parts), agents_ok, agents_failed
