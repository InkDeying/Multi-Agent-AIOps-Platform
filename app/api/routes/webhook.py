"""Alertmanager webhook 入账接口.

webhook 只做"入账+入队", 不跑诊断: 校验 → 归一 → 去重 → 落 Postgres → 投 Redis 队列。
真正的诊断在独立进程 `python -m app.worker` 里跑。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.api import rate_limit
from app.api.security import require_webhook_api_key
from app.core.config import settings
from app.api.schemas.webhook import AlertmanagerAlert, AlertmanagerPayload  # noqa: F401
from app.services.diagnosis import incident_service, webhook_service

router = APIRouter(prefix="/webhook", tags=["webhook"])


def _extract_webhook_credential(request: Request) -> str:
    """提取 X-API-Key 或 Authorization: Bearer 凭证 (统一限流口径)."""
    key = (request.headers.get("x-api-key") or "").strip()
    if key:
        return key
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


@router.post(
    "/alertmanager",
    summary="Alertmanager alert ingestion",
    description=(
        "Accept Alertmanager v4 payloads, persist alerts and incident groups, "
        "then enqueue diagnosis tasks to Redis Streams. The request returns quickly; "
        "diagnosis is performed by the worker process. "
        "Requires an X-API-Key (or Bearer) credential matching WEBHOOK_API_KEYS."
    ),
    dependencies=[Depends(require_webhook_api_key)],
)
async def alertmanager_webhook(
    payload: AlertmanagerPayload, request: Request
) -> Any:
    # 限流身份对密钥做 SHA-256 脱敏, 防止原始密钥落入 Redis key 或日志
    cred = _extract_webhook_credential(request)
    identity = (
        rate_limit.credential_identity(cred) if cred else rate_limit.client_ip(request)
    )
    await rate_limit.enforce(
        "webhook_key",
        identity,
        settings.rate_limit_webhook_per_ip_per_sec,
        1,
        detail="告警推送过于频繁 (单源每秒上限)",
    )
    source = str(payload.receiver or "default")
    await rate_limit.enforce(
        "webhook_src",
        source,
        settings.rate_limit_webhook_per_source_per_min,
        60,
        detail="该来源告警过于频繁 (单源每分钟上限)",
    )

    result = await webhook_service.process_alertmanager_payload(payload)
    # 存在任意告警入库失败时返回 503, 促使 Alertmanager 重试 (已成功入库的告警具幂等去重保护)
    if result.get("failed"):
        return JSONResponse(status_code=503, content=result)
    return result


@router.get(
    "/history",
    summary="Recent diagnosis tasks",
    description="Compatibility endpoint: returns recent queued/processed diagnosis tasks.",
)
async def get_history(limit: int = 20) -> dict[str, Any]:
    return await incident_service.list_tasks(limit=limit)


@router.delete(
    "/history",
    summary="Legacy no-op",
    description="The new pipeline stores task history in Postgres; destructive clearing is disabled.",
)
async def clear_history() -> dict[str, Any]:
    return {
        "status": "disabled",
        "message": "Incident history is stored in Postgres and is not cleared by this endpoint.",
    }
