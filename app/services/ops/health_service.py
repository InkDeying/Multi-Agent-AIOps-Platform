"""应用存活检查 (liveness) 与依赖就绪探活 (readiness) 用例服务."""

from __future__ import annotations

from typing import Any

from app.ai.mcp.client import mcp_client_manager
from app.core.config import settings
from app.infra.milvus import milvus_manager
from app.infra.postgres import postgres_health
from app.infra.queue import incident_queue


def get_liveness() -> dict[str, str]:
    """返回进程存活元信息."""
    return {
        "status": "alive",
        "service": settings.app_name,
        "version": settings.app_version,
    }


async def check_readiness() -> tuple[bool, dict[str, Any]]:
    """探测必需与可选基础设施依赖状态.

    Returns:
        ``(required_alive, payload)``
    """
    milvus_alive = milvus_manager.is_alive()
    postgres_alive = True
    redis_alive = True
    if settings.incident_pipeline_enabled:
        postgres_alive = await postgres_health()
        try:
            redis_client = await incident_queue.client()
            redis_alive = bool(await redis_client.ping())
        except Exception:
            redis_alive = False

    mcp_connected = mcp_client_manager.is_connected
    mcp_tools_count = len(mcp_client_manager.tools)
    required_alive = milvus_alive and postgres_alive and redis_alive

    payload: dict[str, Any] = {
        "status": "ready" if required_alive else "not_ready",
        "dependencies": {
            "milvus": {
                "required": True,
                "status": "ok" if milvus_alive else "down",
                "host": f"{settings.milvus_host}:{settings.milvus_port}",
                "collection": settings.milvus_collection,
            },
            "postgres": {
                "required": settings.incident_pipeline_enabled,
                "status": "ok" if postgres_alive else "down",
            },
            "redis_incident_queue": {
                "required": settings.incident_pipeline_enabled,
                "status": "ok" if redis_alive else "down",
                "stream": settings.incident_queue_stream,
                "consumer_group": settings.incident_queue_consumer_group,
            },
            "mcp": {
                "required": False,
                "status": "ok" if mcp_connected else "not_connected",
                "tools_count": mcp_tools_count,
                "servers": list(settings.mcp_servers.keys()),
            },
        },
    }
    return required_alive, payload
