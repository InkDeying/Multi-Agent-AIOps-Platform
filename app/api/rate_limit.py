"""HTTP 层限流适配.

Redis 计数实现位于 ``app.infra.rate_limiter``；本模块只处理 Request 身份、
可信代理边界、凭证脱敏、429 响应和 API 调用所需的异常映射。
"""

from __future__ import annotations

import hashlib
import os
from typing import Optional

from fastapi import HTTPException, Request
from loguru import logger

from app.infra.rate_limiter import hit


def _trusted_proxies() -> set[str]:
    """解析 TRUSTED_PROXY_IPS (逗号分隔); 默认空表示不信任客户端伪造的 X-Forwarded-For."""
    raw = os.environ.get("TRUSTED_PROXY_IPS", "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def client_ip(request: Request) -> str:
    """取调用方 IP; 仅当直连来源在 TRUSTED_PROXY_IPS 内 (或为 *) 时才采信 X-Forwarded-For."""
    peer = request.client.host if request.client else "unknown"
    trusted = _trusted_proxies()
    if trusted and ("*" in trusted or peer in trusted):
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
    return peer


def credential_identity(credential: str) -> str:
    """将敏感凭证 (API Key / Bearer) 哈希脱敏为限流身份, 避免原文进入 Redis key 或日志."""
    digest = hashlib.sha256(credential.encode("utf-8")).hexdigest()[:16]
    return f"key:{digest}"


def _raise_429(
    retry_after: int,
    detail: str = "请求过于频繁，请稍后再试",
) -> None:
    raise HTTPException(
        status_code=429,
        detail={
            "error": "rate_limited",
            "message": detail,
            "retry_after": retry_after,
        },
        headers={"Retry-After": str(retry_after)},
    )


async def enforce(
    scope: str,
    identity: str,
    limit: int,
    window_sec: int,
    detail: Optional[str] = None,
) -> None:
    """检查限流并在超限时抛出 HTTP 429."""
    ok, retry_after = await hit(scope, identity, limit, window_sec)
    if not ok:
        logger.info(
            f"[ratelimit] blocked scope={scope} "
            f"id={identity} limit={limit}/{window_sec}s"
        )
        _raise_429(retry_after, detail or "请求过于频繁，请稍后再试")
