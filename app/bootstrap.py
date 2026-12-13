"""统一组合根 (Composition Root): 管理 API 与 Worker 进程的共享启动与优雅关闭.

设计动机:
  此前 ``app/main.py`` 与 ``app/diagnosis_worker.py`` 各自手写基础设施启停逻辑,
  导致 Worker 漏掉了日志初始化、``settings.validate_runtime()`` 和 Milvus 连接,
  且 ``rag_chat_memory`` 打开的 Redis 连接从未在关闭阶段释放。

  本模块将两类进程的公共装配逻辑收口到一处, 按 ``RuntimeRole`` 区分依赖强弱:
    - ``api``:    Milvus 必需; Postgres/Redis 随 ``incident_pipeline_enabled`` 启用;
                  MCP 可选 (静默降级)。
    - ``worker``: Postgres/Redis 必需; Milvus 与 MCP 可选 (静默降级, 启动即连以便
                  首个诊断任务的 RAG 工具不冷启动报错)。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator, Literal

from loguru import logger

from app.core.ports import set_approval_port
from app.core.config import settings
from app.domain.approvals.repository import approval_repository
from app.infra.milvus import milvus_manager
from app.infra.postgres import close_postgres, connect_postgres, init_incident_schema
from app.infra.redis import close_shared_redis, connect_shared_redis
from app.ai.mcp.client import mcp_client_manager
from app.core.logging import setup_logging
from app.workflows.diagnosis.runner import drain_background_wiki_tasks
from app.infra.queue import incident_queue

RuntimeRole = Literal["api", "worker"]


async def start_runtime(role: RuntimeRole) -> None:
    """按进程角色初始化日志、端口、配置校验与基础设施."""
    setup_logging()
    set_approval_port(approval_repository)

    logger.info("=" * 60)
    logger.info(f"启动 {settings.app_name} v{settings.app_version} (role={role})")
    logger.info(f"运行模式: {'DEBUG' if settings.debug else 'PRODUCTION'}")
    logger.info("=" * 60)

    # 1. 校验运行配置 (无效时直接失败退出, API 与 Worker 一致)
    settings.validate_runtime()

    # 2. 连接 Milvus (API 必需, Worker 尽量连接失败仅 warning)
    if role == "api":
        milvus_manager.connect()
    else:
        try:
            milvus_manager.connect()
        except Exception as exc:
            logger.warning(
                f"[bootstrap] Worker 连接 Milvus 失败 (RAG 工具将按需降级): "
                f"{type(exc).__name__}: {exc}"
            )

    # 3. 连接 Postgres 事实库 + Redis 队列 + 共享 Redis 协调客户端
    need_incident_pipeline = role == "worker" or settings.incident_pipeline_enabled
    if need_incident_pipeline:
        await connect_postgres()
        await init_incident_schema()
        await incident_queue.connect()
    await connect_shared_redis(fail_silently=True)

    # 4. 连接 MCP 工具 (可选依赖, 失败仅 warning)
    await mcp_client_manager.connect(fail_silently=True)

    logger.info(f"[bootstrap] role={role} 基础设施就绪")


async def stop_runtime(role: RuntimeRole) -> None:
    """按启动逆序优雅释放全部基础设施资源 (任一步异常不阻断后续清理)."""
    logger.info(f"[bootstrap] role={role} 正在释放基础设施资源...")
    for label, fn in (
        ("wiki_background", drain_background_wiki_tasks),
        ("mcp", mcp_client_manager.close),
        ("shared_redis", close_shared_redis),
        ("incident_queue", incident_queue.close),
        ("postgres", close_postgres),
    ):
        try:
            await fn()
        except Exception as exc:
            logger.warning(
                f"[bootstrap] 关闭 {label} 失败 (忽略): {type(exc).__name__}: {exc}"
            )
    try:
        milvus_manager.disconnect()
    except Exception as exc:
        logger.warning(
            f"[bootstrap] 断开 milvus 失败 (忽略): {type(exc).__name__}: {exc}"
        )
    logger.info(f"[bootstrap] role={role} 资源已全部释放")


@asynccontextmanager
async def runtime_lifespan(role: RuntimeRole) -> AsyncIterator[None]:
    """供 FastAPI lifespan 等场景直接复用的上下文管理器."""
    await start_runtime(role)
    try:
        yield
    finally:
        await stop_runtime(role)
