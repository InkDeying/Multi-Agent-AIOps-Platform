"""FastAPI 应用入口.

启动顺序:
  1. 初始化日志
  2. 校验配置
  3. 创建 FastAPI 实例
  4. 注册中间件
  5. 注册全局异常处理器
  6. 注册路由
  7. 挂载静态文件 (前端)
  8. lifespan 钩子 (启动时连 Milvus, 关闭时断开)

启动方式:
  开发: uvicorn app.main:app --reload
  生产: uvicorn app.main:app --workers 4
"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger

from app.api.middleware import setup_middlewares
from app.api.routes import (
    approvals,
    chat,
    diagnosis as aiops,
    documents,
    eval as eval_api,
    health,
    incidents,
    queue,
    skills,
    webhook,
    wiki,
)
from app.bootstrap import runtime_lifespan
from app.core.config import settings
from app.core.exceptions import AppException
from app.core.logging import setup_logging
from app.api.schemas.common import ApiResponse


# ============================================================
# Lifespan: 启动/关闭钩子 (委托给统一组合根 app.bootstrap)
# ============================================================
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期管理 (统一复用 app.bootstrap.runtime_lifespan)."""
    async with runtime_lifespan("api"):
        logger.info("应用就绪, 等待请求...")
        yield


# ============================================================
# 创建 FastAPI 实例
# ============================================================
app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="企业级多智能体智能运维诊断平台 - 基于 LangGraph + RAG + MCP",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)


# ============================================================
# 中间件
# ============================================================
setup_middlewares(app)


# ============================================================
# 全局异常处理器
# ============================================================
@app.exception_handler(AppException)
async def handle_app_exception(request: Request, exc: AppException) -> JSONResponse:
    """处理业务异常."""
    logger.warning(f"业务异常: {exc.code} - {exc.message}")
    return JSONResponse(
        status_code=exc.status_code,
        content=ApiResponse.error(
            code=exc.code, message=exc.message, detail=exc.detail
        ).model_dump(),
    )


@app.exception_handler(RequestValidationError)
async def handle_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """处理 Pydantic 校验失败."""
    logger.warning(f"参数校验失败: {exc.errors()}")
    return JSONResponse(
        status_code=422,
        content=ApiResponse.error(
            code="VALIDATION_ERROR",
            message="请求参数校验失败",
            detail=exc.errors(),
        ).model_dump(),
    )


@app.exception_handler(Exception)
async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    """兜底: 处理所有未捕获异常."""
    logger.exception(f"未预期的异常: {exc}")
    return JSONResponse(
        status_code=500,
        content=ApiResponse.error(
            code="INTERNAL_ERROR",
            message="服务内部错误, 请稍后重试或联系管理员",
            detail=str(exc) if settings.debug else None,
        ).model_dump(),
    )


# ============================================================
# 路由注册
# ============================================================
API_PREFIX = "/api/v1"

app.include_router(health.router, prefix=API_PREFIX)
app.include_router(chat.router, prefix=API_PREFIX)
app.include_router(aiops.router, prefix=API_PREFIX)
app.include_router(documents.router, prefix=API_PREFIX)
app.include_router(incidents.router, prefix=API_PREFIX)
app.include_router(skills.router, prefix=API_PREFIX)
app.include_router(webhook.router, prefix=API_PREFIX)
app.include_router(queue.router, prefix=API_PREFIX)
app.include_router(eval_api.router, prefix=API_PREFIX)
app.include_router(wiki.router, prefix=API_PREFIX)
app.include_router(approvals.router, prefix=API_PREFIX)


# ============================================================
# 静态文件 (前端)
# ============================================================
FRONTEND_DIR = Path(__file__).parent.parent / "frontend"
if FRONTEND_DIR.exists():
    app.mount(
        "/",
        StaticFiles(directory=str(FRONTEND_DIR), html=True),
        name="frontend",
    )
else:
    logger.warning(f"前端目录不存在: {FRONTEND_DIR}，仅暴露 API 状态页")

    @app.get("/", include_in_schema=False)
    async def root() -> ApiResponse[dict]:
        """临时根路由 (前端目录还没创建时使用)."""
        return ApiResponse.success(
            data={
                "name": settings.app_name,
                "version": settings.app_version,
                "docs": "/docs",
                "health": f"{API_PREFIX}/health",
            },
            message="服务运行中，但当前部署未包含前端静态文件",
        )


# ============================================================
# 启动时初始化日志
# ============================================================
setup_logging()
