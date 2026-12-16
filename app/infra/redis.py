"""Redis 连接原语与共享非阻塞客户端生命周期.

和 ``app/infra/postgres.py`` 对称:
  - ``open_client``: 底层建连原语, 不做任何降级决策; 供需要独立阻塞超时的
    ``app.infra.queue`` 使用;
  - ``get_shared_redis_client`` / ``close_shared_redis``: 进程级共享异步客户端,
    供分布式并发槽 (``distributed_limiter``)、限流计数 (``rate_counter``) 和
    RAG Chat 短期记忆 (``rag_chat_memory``) 共用, 由组合根 ``app/bootstrap.py``
    统一关闭, 避免连接池泄漏或限流模块反向借用队列连接。
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from app.core.config import settings

_shared_client: Any | None = None
_DEFAULT_SOCKET_TIMEOUT_SEC = 10.0


async def open_client(url: str, **options: Any) -> Any:
    """建立一个 redis.asyncio 客户端并 ping 通.

    任何失败都直接向上抛 (包括 redis 包缺失时的 ``ImportError``),
    由调用方按自己的容错策略处理。
    """
    from redis.asyncio import Redis

    client = Redis.from_url(url, **options)
    try:
        await client.ping()
    except Exception:
        try:
            await client.aclose()
        except Exception:
            pass
        raise
    return client


async def get_shared_redis_client() -> Any:
    """获取进程级共享的非阻塞 Redis 客户端 (懒连接, 失败向上抛)."""
    global _shared_client
    if _shared_client is not None:
        return _shared_client
    _shared_client = await open_client(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=_DEFAULT_SOCKET_TIMEOUT_SEC,
        health_check_interval=30,
    )
    return _shared_client


async def connect_shared_redis(*, fail_silently: bool = True) -> Any | None:
    """在启动阶段预热共享 Redis 客户端."""
    try:
        client = await get_shared_redis_client()
        logger.info("[redis] shared client connected")
        return client
    except Exception as exc:
        if fail_silently:
            logger.warning(
                f"[redis] shared client connect failed (lazy retry later): "
                f"{type(exc).__name__}: {exc}"
            )
            return None
        raise


async def close_shared_redis() -> None:
    """关闭并重置进程级共享 Redis 客户端 (幂等)."""
    global _shared_client
    if _shared_client is None:
        return
    client = _shared_client
    _shared_client = None
    try:
        await client.aclose()
        logger.info("[redis] shared client closed")
    except Exception as exc:
        logger.warning(f"[redis] shared client close failed (ignored): {exc}")
