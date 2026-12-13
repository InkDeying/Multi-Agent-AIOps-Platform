"""跨进程轻量版本号信号 (用于多 Worker 内存缓存同步).

解决问题:
  API (--workers 4) 与 3 个 Diagnosis Worker 共 7 个独立 Python 进程各自持有内存态
  BM25 索引与 SkillRegistry 缓存。文档上传/删除或 Skill 热重载只命中其中 1 个进程,
  其余进程若无跨进程版本号感知, 会永久持有陈旧缓存。

设计要点:
  - 优先通过短超时 (0.3s) 同步 Redis INCR/GET 读写 ``aiops:cache_ver:{name}``;
  - 读端按进程内 TTL (默认 3s) 节流, 热点路径几乎零额外开销;
  - Redis 不可用或未安装时优雅回落到进程内单调计数, 永不阻断主业务。
"""

from __future__ import annotations

import threading
import time
from typing import Any

from loguru import logger

from app.core.config import settings

_lock = threading.Lock()
_local_versions: dict[str, int] = {}
_cached_reads: dict[str, tuple[float, int]] = {}
_sync_client: Any | None = None
_redis_unavailable_until: float = 0.0

_KEY_PREFIX = "aiops:cache_ver"
_READ_CACHE_TTL_SEC = 3.0
_RETRY_BACKOFF_SEC = 15.0


def _get_sync_redis() -> Any | None:
    global _sync_client, _redis_unavailable_until
    now = time.monotonic()
    if now < _redis_unavailable_until:
        return None
    if _sync_client is not None:
        return _sync_client
    try:
        import redis

        client = redis.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=0.3,
            socket_timeout=0.3,
        )
        client.ping()
        _sync_client = client
        return _sync_client
    except Exception:
        _redis_unavailable_until = now + _RETRY_BACKOFF_SEC
        return None


def _reset_sync_redis() -> None:
    global _sync_client, _redis_unavailable_until
    _sync_client = None
    _redis_unavailable_until = time.monotonic() + _RETRY_BACKOFF_SEC


def bump_version(name: str) -> int:
    """递增指定缓存域的全局版本号 (优先 Redis INCR, 失败回落本地递增)."""
    with _lock:
        local = _local_versions.get(name, 0) + 1
        _local_versions[name] = local
        version = local
        client = _get_sync_redis()
        if client is not None:
            try:
                remote = int(client.incr(f"{_KEY_PREFIX}:{name}"))
                version = max(local, remote)
                _local_versions[name] = version
            except Exception as exc:
                logger.debug(
                    f"[sync-signal] Redis INCR {name} 失败, 仅更新本地版本: "
                    f"{type(exc).__name__}: {exc}"
                )
                _reset_sync_redis()
        _cached_reads[name] = (time.monotonic(), version)
        return version


def read_version(name: str, *, force: bool = False) -> int:
    """读取指定缓存域的最新版本号 (带短 TTL 节流, 失败返回本地版本)."""
    now = time.monotonic()
    with _lock:
        cached = _cached_reads.get(name)
        if not force and cached is not None and (now - cached[0]) < _READ_CACHE_TTL_SEC:
            return cached[1]
        local = _local_versions.get(name, 0)
        version = local
        client = _get_sync_redis()
        if client is not None:
            try:
                raw = client.get(f"{_KEY_PREFIX}:{name}")
                if raw is not None:
                    version = max(local, int(raw))
                    _local_versions[name] = version
            except Exception:
                _reset_sync_redis()
        _cached_reads[name] = (now, version)
        return version
