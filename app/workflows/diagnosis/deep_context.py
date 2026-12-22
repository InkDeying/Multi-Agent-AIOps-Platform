"""为 Deep Diagnosis 预加载任务、事件组和 Wiki 上下文。

Deep 图节点只负责基于已注入的状态做确定性转换，不直接访问 Postgres 或文件系统。
本模块是编排层的数据装配点：各数据源均按 best-effort 读取，并把结果状态显式写入
graph state，以保留手动诊断、事实缺失和基础设施异常时的原有降级语义。
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any
from uuid import uuid4

from loguru import logger

from app.ai.wiki.store import recall_block
from app.domain.incidents.repository import incident_repository


async def investigation_context(inputs: dict, rounds: int, deadline: float) -> dict:
    """固定目标和绝对时窗，不猜测服务到容器的映射。"""
    from app.workflows.deep.specialists.probes import available_probes

    payload = (inputs.get("task_context") or {}).get("payload") or {}
    alert = {}
    if inputs.get("task_id") and payload.get("alert_id"):
        try:
            alert = await incident_repository.investigation_alert(inputs["task_id"]) or {}
        except Exception as exc:
            logger.warning(f"[deep] 告警时窗不可用: {type(exc).__name__}")
    labels = alert.get("labels") or {}
    instance = alert.get("instance") or payload.get("instance") or ""
    container = labels.get("container", "")
    if not inputs.get("task_id") or labels.get("manual") == "true":
        for key, value in re.findall(r"(?:^|\s)(instance|container)=([a-zA-Z0-9_.:-]+)", inputs["input"]):
            if key == "instance":
                instance = value
            else:
                container = value
    now = int(time.time())
    start = alert.get("starts_at")
    if isinstance(start, str):
        start = datetime.fromisoformat(start)
    anchor = min(now, int(start.timestamp())) if start else now
    scope = {
        "instance": instance if re.fullmatch(r"[\w.\[\]:-]{1,200}", instance) else "",
        "container": container if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", container) else "",
        "service": alert.get("service") or payload.get("service", ""),
        "start": anchor - 900, "end": min(now, anchor + 300),
        "anchor": "alert" if start else "now",
    }
    return {
        "investigation_id": uuid4().hex, "scope": scope, "round_no": 0,
        "limits": {"rounds": rounds, "deadline": deadline},
        "capabilities": available_probes(scope, inputs["input"], inputs["permission_mode"]),
    }


async def build_deep_context(
    *,
    query: str,
    task_id: str = "",
    incident_group_id: str = "",
    incident_id: str = "",
    alert_signature: str = "",
) -> dict[str, Any]:
    """构建 Deep 图输入上下文，任何单一数据源失败都不阻断诊断。"""
    patch: dict[str, Any] = {
        "task_id": task_id,
        "incident_group_id": incident_group_id,
        "incident_id": incident_id,
        "task_context": {},
        "task_context_status": "manual" if not task_id else "not_found",
        "task_context_error_type": "",
        "incident_group_context": {},
        "incident_group_context_status": "manual",
        "incident_group_context_error_type": "",
        "wiki_context": "",
    }

    if task_id:
        try:
            task = await incident_repository.get_task(task_id)
            if task is None:
                logger.warning(f"[deep-context] task {task_id} not found")
            else:
                patch["task_context"] = task
                patch["task_context_status"] = "loaded"
                if not incident_group_id and task.get("incident_group_id"):
                    patch["incident_group_id"] = str(task["incident_group_id"])
                if not incident_id and task.get("incident_id"):
                    patch["incident_id"] = str(task["incident_id"])
        except Exception as exc:
            patch["task_context_status"] = "error"
            patch["task_context_error_type"] = type(exc).__name__
            logger.exception(f"[deep-context] task 查询失败: {exc}")

    try:
        patch["wiki_context"] = await recall_block(
            query=query,
            signature=alert_signature,
        )
    except Exception as exc:
        logger.warning(
            f"[deep-context] wiki recall failed (ignored): "
            f"{type(exc).__name__}: {exc}"
        )

    resolved_group_id = str(patch.get("incident_group_id") or "")
    if not resolved_group_id:
        return patch

    patch["incident_group_context_status"] = "not_found"
    try:
        group = await incident_repository.get_incident_group(resolved_group_id)
        if group is None:
            logger.warning(f"[deep-context] group {resolved_group_id} not found")
        else:
            patch["incident_group_context"] = group
            patch["incident_group_context_status"] = "loaded"
    except Exception as exc:
        patch["incident_group_context_status"] = "error"
        patch["incident_group_context_error_type"] = type(exc).__name__
        logger.exception(f"[deep-context] incident group 查询失败: {exc}")

    return patch
