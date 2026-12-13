"""Incident Queue 状态 API (只读, 展示队列水位与分布式并发槽占用)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.services.ops import queue_service

router = APIRouter(prefix="/queue", tags=["queue"])


@router.get("/status", summary="诊断队列水位 / Worker 存活")
async def get_queue_status() -> dict[str, Any]:
    return await queue_service.get_queue_status()
