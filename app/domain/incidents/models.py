"""Pydantic contracts for the Incident pipeline."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class AlertStatus(StrEnum):
    FIRING = "firing"
    RESOLVED = "resolved"


class DiagnosisMode(StrEnum):
    FAST = "fast"
    DEEP = "deep"


_DIAGNOSIS_MODE_ALIASES: dict[str, DiagnosisMode] = {
    "daily": DiagnosisMode.FAST,
    "normal": DiagnosisMode.FAST,
    "routine": DiagnosisMode.FAST,
    "fast": DiagnosisMode.FAST,
    "日常": DiagnosisMode.FAST,
    "常规": DiagnosisMode.FAST,
    "deep": DiagnosisMode.DEEP,
    "depth": DiagnosisMode.DEEP,
    "group": DiagnosisMode.DEEP,
    "深度": DiagnosisMode.DEEP,
}


def parse_diagnosis_mode(value: object) -> DiagnosisMode:
    """将任意外部输入归一化为 DiagnosisMode (全项目唯一口径)."""
    if isinstance(value, DiagnosisMode):
        return value
    raw = str(value or DiagnosisMode.FAST.value).strip().lower()
    return _DIAGNOSIS_MODE_ALIASES.get(raw, DiagnosisMode.FAST)


class NormalizedAlert(BaseModel):
    """Canonical alert shape stored before correlation."""

    id: str
    idempotency_key: str
    fingerprint: str
    status: AlertStatus = AlertStatus.FIRING
    alertname: str
    severity: str = "warning"
    service: str = ""
    instance: str = ""
    receiver: str = ""
    group_key: str = ""
    labels: dict[str, Any] = Field(default_factory=dict)
    annotations: dict[str, Any] = Field(default_factory=dict)
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    query: str = ""
    starts_at: datetime | None = None
    ends_at: datetime | None = None


class IncidentIngestResult(BaseModel):
    """Result returned by the ingestion + correlation layer."""

    alert_id: str
    incident_group_id: str
    incident_id: str
    correlation_key: str
    task_id: str
    task_created: bool
    needs_enqueue: bool = False
    """新任务, 或复用了 "pending 且从未成功入队" 的任务 —— 调用方应尝试投递队列.

    复用 running 任务 / 已带队列消息的 pending 任务时为 False, 避免重复投递。
    """
