"""统一手动诊断建单、排队与入队用例服务.

收敛手动诊断提交 (``/aiops/diagnose/submit``) 与从对话升级建单
(``/incidents/from-chat``) 的共享建单+条件入队逻辑, 确保单一事实口径。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from loguru import logger

from app.core.config import settings
from app.domain.incidents.dispatcher import dispatch_diagnosis_task
from app.domain.incidents.models import DiagnosisMode, parse_diagnosis_mode
from app.domain.incidents.repository import incident_repository
from app.infra.queue import level_for_severity


@dataclass(frozen=True)
class ManualTaskIntakeOutcome:
    task_id: str
    incident_group_id: str
    incident_id: str
    task_created: bool
    diagnosis_mode: DiagnosisMode
    queue_message_id: str
    enqueued: bool


async def create_and_enqueue_manual_task(
    *,
    source: str,
    title: str,
    query: str,
    severity: str,
    service: str,
    diagnosis_mode: str | DiagnosisMode,
    context: dict[str, Any],
    log_tag: str = "intake",
    repository: Any = None,
    dispatcher: Callable[..., Awaitable[str | None]] | None = None,
    pipeline_enabled: bool | None = None,
) -> ManualTaskIntakeOutcome:
    """创建或复用手动诊断任务, 并在 needs_enqueue 时投递 Redis Stream."""
    repo = repository or incident_repository
    dispatch_fn = dispatcher or dispatch_diagnosis_task
    enabled = (
        settings.incident_pipeline_enabled
        if pipeline_enabled is None
        else bool(pipeline_enabled)
    )

    mode = parse_diagnosis_mode(diagnosis_mode)
    resolved_title = title or query[:80]
    resolved_severity = severity or "warning"

    result = await repo.create_manual_task(
        source=source,
        title=resolved_title,
        query=query,
        severity=resolved_severity,
        service=service or "",
        diagnosis_mode=mode,
        context=context,
    )

    message_id: str | None = None
    if enabled and result.needs_enqueue:
        message_id = await dispatch_fn(
            task_id=result.task_id,
            incident_group_id=result.incident_group_id,
            incident_id=result.incident_id,
            diagnosis_mode=mode.value,
            priority=100,
            level=level_for_severity(resolved_severity),
            payload={
                "query": query,
                "alertname": resolved_title,
                "severity": severity,
                "service": service,
                "source": source,
            },
        )
        if message_id is None:
            logger.warning(
                f"[{log_tag}] task={result.task_id} not enqueued now; "
                "worker reconciler will retry"
            )

    return ManualTaskIntakeOutcome(
        task_id=result.task_id,
        incident_group_id=result.incident_group_id,
        incident_id=result.incident_id,
        task_created=result.task_created,
        diagnosis_mode=mode,
        queue_message_id=message_id or "",
        enqueued=bool(message_id),
    )


async def submit(
    *,
    query: str,
    mode: str,
    session_id: str,
    severity: str,
    service: str,
) -> dict[str, Any]:
    """提交手动诊断任务到异步队列, 返回 task_id 与排队位置."""
    outcome = await create_and_enqueue_manual_task(
        source=f"submit:{session_id}",
        title=query[:80],
        query=query,
        severity=severity,
        service=service,
        diagnosis_mode=mode,
        context={"session_id": session_id, "entry": "diagnose_submit"},
        log_tag="submit",
        repository=incident_repository,
        dispatcher=dispatch_diagnosis_task,
        pipeline_enabled=settings.incident_pipeline_enabled,
    )

    position = await incident_repository.queue_position(outcome.task_id)
    if not outcome.task_created:
        status = "running"
        message = "已有相同诊断在进行中，已复用"
    elif outcome.enqueued:
        status = "queued"
        message = (
            f"诊断任务已提交，正在排队（前方还有 {position - 1} 个）"
            if position and position > 1
            else "诊断任务已提交，即将开始"
        )
    else:
        status = "pending"
        message = "诊断任务已保存，暂时未能入队；Worker 会自动补偿投递，无需重复提交"
    return {
        "task_id": outcome.task_id,
        "incident_group_id": outcome.incident_group_id,
        "status": status,
        "task_created": outcome.task_created,
        "queue_position": position,
        "enqueued": outcome.enqueued,
        "message": message,
    }
