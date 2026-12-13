"""诊断队列水位与分布式并发槽状态聚合服务."""

from __future__ import annotations

from typing import Any

from loguru import logger

from app.core.config import settings
from app.infra.concurrency import slot_usage
from app.infra.queue import incident_queue


async def get_queue_status() -> dict[str, Any]:
    """返回 Redis Streams 主队列 + DLQ + 消费者组 + 分布式并发槽水位."""
    if not settings.incident_pipeline_enabled:
        return {
            "configured": False,
            "reason": "incident_pipeline_enabled=False, 队列未启用",
        }
    status = await incident_queue.status()
    try:
        status["slots"] = {
            "manual_diagnosis": {
                "used": await slot_usage("manual_diagnosis"),
                "limit": settings.manual_diagnosis_concurrency,
            },
            "worker_diagnosis": {
                "used": await slot_usage("worker_diagnosis"),
                "limit": settings.worker_diagnosis_concurrency,
            },
        }
    except Exception as exc:
        logger.warning(
            f"[queue-status] limiter slot usage unavailable: {type(exc).__name__}: {exc}"
        )
    return status
