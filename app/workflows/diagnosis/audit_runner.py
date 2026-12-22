"""Worker 审计包装: 把一次 fast / deep 诊断执行变成可审计的完整记录链.

跑一次诊断 = 创建/复用一条 AgentRun + 收集全量 Evidence (alert_payload /
tool_call / diagnosis_step / investigation_plan / investigation_review /
specialist evidence / rca_candidates / rca_judgement / remediation_plan /
diagnosis_report) + 记录 ToolCall 行 + 最终 finish_run 落定状态与精确 token
用量 (不再对 usage 与汇总 stats 重复累加)。

本模块不知道 Redis 队列、SSE、HTTP, 只对 ``app.workflows.diagnosis.runner`` 的
事件流做持久化审计。供 Worker 调; 手动 SSE 路径不进这里 (无 task_id 事实行)。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from app.domain.audit.repository import agent_run_repository
from app.core.config import settings
from app.domain.evidence.models import EvidenceCreate, EvidenceSource
from app.domain.evidence.repository import evidence_repository
from app.domain.incidents.repository import incident_repository


@dataclass
class DiagnosisRunResult:
    report: str = ""
    agent_run_id: str = ""
    evidence_ids: list[str] = field(default_factory=list)
    tool_call_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


def _extract_payload(item: dict[str, Any], task: dict[str, Any] | None) -> dict[str, Any]:
    payload = item.get("payload") or {}
    if payload:
        return payload
    if task:
        return task.get("payload") or {}
    return {}


def _event_data(event: dict[str, Any]) -> dict[str, Any]:
    data = event.get("data")
    return data if isinstance(data, dict) else {}


def _parse_evidence_source(raw: Any) -> EvidenceSource:
    text = str(raw or "").strip().lower()
    for member in EvidenceSource:
        if member.value == text or str(member).lower() == text:
            return member
    return EvidenceSource.MCP_TOOL_RESULT


async def run_diagnosis_with_audit(
    task_id: str, item: dict[str, Any]
) -> DiagnosisRunResult:
    """运行 fast 或 deep LangGraph 诊断图, 并把完整证据链与用量落库."""
    from app.workflows.diagnosis.runner import (
        resolve_effective_mode,
        run_diagnosis_graph,
    )

    deadline = time.monotonic() + settings.diagnosis_task_timeout_sec
    task = await incident_repository.get_task(task_id)
    payload = _extract_payload(item, task)
    query = payload.get("query") or ""
    if not query:
        raise ValueError("diagnosis task payload missing query")
    diagnosis_mode = str(
        item.get("diagnosis_mode")
        or (task or {}).get("diagnosis_mode")
        or payload.get("diagnosis_mode")
        or "fast"
    )
    _, effective_mode, _ = resolve_effective_mode(diagnosis_mode)

    incident_group_id = str(
        item.get("incident_group_id") or (task or {}).get("incident_group_id") or ""
    )
    incident_id = str(
        item.get("incident_id") or (task or {}).get("incident_id") or ""
    )
    if not incident_group_id or not incident_id:
        raise ValueError("diagnosis task missing incident ids")

    # 算告警指纹透传进 graph state, 供编排层预加载 Wiki 召回时做直达页查找
    from app.domain.incidents.signature import alert_view, compute_alert_signature

    task_payload = (task or {}).get("payload")
    if not isinstance(task_payload, dict):
        task_payload = payload
    alert_signature = compute_alert_signature(alert_view(task_payload))

    result = DiagnosisRunResult()

    # 重试复用已有 AgentRun + alert Evidence, 避免重试制造重复审计行
    existing_runs = await agent_run_repository.list_runs_for_task(task_id)
    resume_run = existing_runs[0] if existing_runs else None

    if resume_run and resume_run.get("input_ref"):
        run_id = str(resume_run["id"])
        input_evidence_id = str(resume_run["input_ref"])
        result.agent_run_id = run_id
        prior_evidence = resume_run.get("evidence_ids")
        if isinstance(prior_evidence, list) and prior_evidence:
            result.evidence_ids.extend(str(e) for e in prior_evidence)
        else:
            result.evidence_ids.append(input_evidence_id)
    else:
        input_evidence_id = await evidence_repository.create(
            EvidenceCreate(
                incident_group_id=incident_group_id,
                incident_id=incident_id,
                task_id=task_id,
                source=EvidenceSource.ALERT,
                type="alert_payload",
                summary=str(
                    payload.get("summary") or payload.get("alertname") or "Alert payload"
                ),
                content=payload,
                metadata={"task_id": task_id},
            )
        )
        result.evidence_ids.append(input_evidence_id)
        run_id = await agent_run_repository.create_run(
            task_id=task_id,
            incident_group_id=incident_group_id,
            incident_id=incident_id,
            agent_name=f"diagnosis_{effective_mode.value}_graph",
            agent_version="v3",
            input_ref=input_evidence_id,
        )
        result.agent_run_id = run_id

    report_evidence_id = ""
    usage_seen = False

    try:
        session_id = f"task-{task_id}"
        async for event in run_diagnosis_graph(
            query,
            worker_deadline=deadline,
            session_id=session_id,
            diagnosis_mode=diagnosis_mode,
            alert_signature=alert_signature,
            task_id=task_id,
            incident_group_id=incident_group_id,
            incident_id=incident_id,
        ):
            event_type = str(event.get("type") or "")
            stage = str(event.get("stage") or "")
            data = _event_data(event)

            if event_type == "error":
                raise RuntimeError(
                    str(event.get("message") or data.get("error_type") or "diagnosis failed")
                )
            if event_type == "tool_call":
                await _persist_tool_call_event(
                    task_id=task_id,
                    incident_group_id=incident_group_id,
                    incident_id=incident_id,
                    run_id=run_id,
                    event=event,
                    result=result,
                )
            elif event_type == "step_complete":
                evidence_id = await evidence_repository.create(
                    EvidenceCreate(
                        incident_group_id=incident_group_id,
                        incident_id=incident_id,
                        task_id=task_id,
                        source=EvidenceSource.MCP_TOOL_RESULT,
                        type="diagnosis_step",
                        summary=str(
                            data.get("step") or event.get("message") or "diagnosis step"
                        ),
                        content={"event": event},
                        metadata={"task_id": task_id, "agent_run_id": run_id},
                    )
                )
                result.evidence_ids.append(evidence_id)
            elif event_type == "investigation_review" or (event_type == "evidence_plan" and data.get("investigation_id")):
                evidence_id = await evidence_repository.create(EvidenceCreate(
                    incident_group_id=incident_group_id, incident_id=incident_id, task_id=task_id,
                    source=EvidenceSource.RCA,
                    type="investigation_plan" if event_type == "evidence_plan" else "investigation_review",
                    summary=event["message"], content=data,
                    metadata={"task_id": task_id, "agent_run_id": run_id,
                              "round_no": data["round_no"], "investigation_id": data["investigation_id"]},
                ))
                result.evidence_ids.append(evidence_id)
            elif event_type == "evidence":
                # Deep 专业 Agent 产出的压缩 Evidence (log/metric/infra/runbook)
                ev_meta = dict(data.get("metadata") or {})
                ev_meta.update(
                    {
                        "task_id": task_id,
                        "agent_run_id": run_id,
                        "agent": str(data.get("agent") or ev_meta.get("agent") or ""),
                    }
                )
                evidence_id = await evidence_repository.create(
                    EvidenceCreate(
                        incident_group_id=incident_group_id,
                        incident_id=incident_id,
                        task_id=task_id,
                        source=_parse_evidence_source(data.get("source")),
                        type=str(data.get("evidence_type") or "specialist_evidence"),
                        summary=str(data.get("summary") or event.get("message") or ""),
                        content=data.get("content")
                        if isinstance(data.get("content"), dict)
                        else {"value": data.get("content")},
                        metadata=ev_meta,
                    )
                )
                result.evidence_ids.append(evidence_id)
            elif event_type == "candidates":
                evidence_id = await evidence_repository.create(
                    EvidenceCreate(
                        incident_group_id=incident_group_id,
                        incident_id=incident_id,
                        task_id=task_id,
                        source=EvidenceSource.RCA,
                        type="rca_candidates",
                        summary=str(event.get("message") or "RCA candidates"),
                        content=data,
                        metadata={"task_id": task_id, "agent_run_id": run_id},
                    )
                )
                result.evidence_ids.append(evidence_id)
            elif event_type == "rca":
                evidence_id = await evidence_repository.create(
                    EvidenceCreate(
                        incident_group_id=incident_group_id,
                        incident_id=incident_id,
                        task_id=task_id,
                        source=EvidenceSource.RCA,
                        type="rca_judgement",
                        summary=str(event.get("message") or "RCA judgement"),
                        content={"rca": data.get("rca") or {}},
                        metadata={"task_id": task_id, "agent_run_id": run_id},
                    )
                )
                result.evidence_ids.append(evidence_id)
            elif event_type == "remediation":
                evidence_id = await evidence_repository.create(
                    EvidenceCreate(
                        incident_group_id=incident_group_id,
                        incident_id=incident_id,
                        task_id=task_id,
                        source=EvidenceSource.RCA,
                        type="remediation_plan",
                        summary=str(event.get("message") or "Remediation plan"),
                        content={"remediation": data.get("remediation") or {}},
                        metadata={"task_id": task_id, "agent_run_id": run_id},
                    )
                )
                result.evidence_ids.append(evidence_id)
            elif event_type == "report":
                result.report = str(data.get("report") or result.report)
                report_evidence_id = await evidence_repository.create(
                    EvidenceCreate(
                        incident_group_id=incident_group_id,
                        incident_id=incident_id,
                        task_id=task_id,
                        source=EvidenceSource.RCA,
                        type="diagnosis_report",
                        summary="Final diagnosis report",
                        content={"report": result.report, "event": event},
                        metadata={"task_id": task_id, "agent_run_id": run_id},
                    )
                )
                result.evidence_ids.append(report_evidence_id)
            elif event_type == "usage":
                usage_seen = True
                result.input_tokens += int(
                    data.get("input_tokens") or event.get("input_tokens") or 0
                )
                result.output_tokens += int(
                    data.get("output_tokens") or event.get("output_tokens") or 0
                )
                result.total_tokens += int(
                    data.get("total_tokens") or event.get("total_tokens") or 0
                )
            elif event_type == "stats" or (event_type == "progress" and stage == "stats"):
                # stats 是 runner 对整次运行汇总后的快照; 若已逐条累加 usage,
                # 取较大值对齐而非再次 +=, 彻底避免 token 双倍计数。
                stats_in = int(data.get("input_tokens") or 0)
                stats_out = int(data.get("output_tokens") or 0)
                stats_tot = int(data.get("total_tokens") or 0)
                if usage_seen:
                    result.input_tokens = max(result.input_tokens, stats_in)
                    result.output_tokens = max(result.output_tokens, stats_out)
                    result.total_tokens = max(result.total_tokens, stats_tot)
                else:
                    result.input_tokens = stats_in
                    result.output_tokens = stats_out
                    result.total_tokens = stats_tot

        if result.total_tokens == 0:
            result.total_tokens = result.input_tokens + result.output_tokens

        await agent_run_repository.finish_run(
            run_id,
            status="succeeded",
            output_ref=report_evidence_id,
            evidence_ids=result.evidence_ids,
            tool_call_count=result.tool_call_count,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            total_tokens=result.total_tokens,
        )
        return result
    except asyncio.CancelledError:
        await agent_run_repository.finish_run(
            run_id,
            status="cancelled",
            evidence_ids=result.evidence_ids,
            tool_call_count=result.tool_call_count,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            total_tokens=result.total_tokens,
            error="cancelled by worker timeout or shutdown",
        )
        raise
    except Exception as exc:
        await agent_run_repository.finish_run(
            run_id,
            status="failed",
            evidence_ids=result.evidence_ids,
            tool_call_count=result.tool_call_count,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            total_tokens=result.total_tokens,
            error=f"{type(exc).__name__}: {exc}",
        )
        raise


async def _persist_tool_call_event(
    *,
    task_id: str,
    incident_group_id: str,
    incident_id: str,
    run_id: str,
    event: dict[str, Any],
    result: DiagnosisRunResult,
) -> None:
    data = _event_data(event)
    tool_name = str(data.get("name") or event.get("name") or "unknown_tool")
    status = str(data.get("status") or event.get("status") or "ok")
    elapsed_ms = int(data.get("elapsed_ms") or event.get("elapsed_ms") or 0)
    content = {"event": event}

    evidence_id = await evidence_repository.create(
        EvidenceCreate(
            incident_group_id=incident_group_id,
            incident_id=incident_id,
            task_id=task_id,
            source=EvidenceSource.MCP_TOOL_RESULT,
            type="tool_call",
            summary=f"{tool_name} -> {status}",
            content=content,
            metadata={"task_id": task_id, "agent_run_id": run_id},
        )
    )
    result.evidence_ids.append(evidence_id)
    result.tool_call_count += 1
    await agent_run_repository.record_tool_call(
        agent_run_id=run_id,
        task_id=task_id,
        incident_group_id=incident_group_id,
        tool_name=tool_name,
        status=status,
        args={
            **{k: data[k] for k in ("check_id", "round_no", "investigation_id") if k in data},
            "read_only": bool(data.get("read_only") or event.get("read_only") or False),
            "result_chars": int(
                data.get("result_chars") or event.get("result_chars") or 0
            ),
        },
        result_ref=evidence_id,
        elapsed_ms=elapsed_ms,
        error="" if status == "ok" else status,
    )
