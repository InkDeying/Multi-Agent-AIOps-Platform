"""Alertmanager Webhook HTTP 请求契约."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AlertmanagerAlert(BaseModel):
    """单条 Alertmanager 告警 (firing 或 resolved)."""

    status: str = Field(default="firing", description="firing | resolved")
    labels: dict[str, Any] = Field(default_factory=dict)
    annotations: dict[str, Any] = Field(default_factory=dict)
    startsAt: str = Field(default="")
    endsAt: str = Field(default="")
    generatorURL: str = Field(default="")
    fingerprint: str = Field(default="")


class AlertmanagerPayload(BaseModel):
    """Alertmanager v4 webhook 完整 payload (一组告警)."""

    version: str = Field(default="4")
    groupKey: str = Field(default="")
    truncatedAlerts: int = Field(default=0)
    status: str = Field(default="firing")
    receiver: str = Field(default="")
    groupLabels: dict[str, Any] = Field(default_factory=dict)
    commonLabels: dict[str, Any] = Field(default_factory=dict)
    commonAnnotations: dict[str, Any] = Field(default_factory=dict)
    externalURL: str = Field(default="")
    alerts: list[AlertmanagerAlert] = Field(default_factory=list)
