"""健康检查接口 (K8s liveness / readiness probe)."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.api.schemas.common import ApiResponse
from app.services.ops import health_service

router = APIRouter(prefix="/health", tags=["health"])


@router.get(
    "",
    response_model=ApiResponse[Dict[str, str]],
    summary="存活检查 (liveness)",
    description="进程存活检查, 用于 K8s liveness probe",
)
async def liveness() -> ApiResponse[Dict[str, str]]:
    return ApiResponse.success(data=health_service.get_liveness())


@router.get(
    "/ready",
    summary="就绪检查 (readiness)",
    description="检查 Milvus (必需) / Postgres / Redis / MCP (可选) 依赖是否就绪",
)
async def readiness() -> Any:
    required_alive, payload = await health_service.check_readiness()
    if not required_alive:
        return JSONResponse(
            status_code=503,
            content=ApiResponse.error(
                code="DEPENDENCY_NOT_READY",
                message="必需依赖不可用",
                detail=payload,
            ).model_dump(),
        )
    return ApiResponse.success(data=payload).model_dump()
