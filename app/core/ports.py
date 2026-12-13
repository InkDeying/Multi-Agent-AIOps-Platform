"""跨层依赖反转端口与运行期上下文句柄.

只定义最小协议与进程/协程级注册点，不依赖任何数据库、Redis 或业务实现:
  - ``ApprovalPort``: Runtime 触发高危审批时回调外部持久化仓储 (由 app.bootstrap 注册)。
  - ``current_slot``: 保存当前协程持有的分布式并发槽句柄，等待人工审批时可暂释并恢复。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any, Protocol


class ApprovalPort(Protocol):
    async def create_request(self, **kwargs: Any) -> str: ...

    async def wait_for_decision(self, req_id: str, **kwargs: Any) -> str: ...


_approval_port: ApprovalPort | None = None


def set_approval_port(port: ApprovalPort) -> None:
    global _approval_port
    _approval_port = port


def get_approval_port() -> ApprovalPort | None:
    return _approval_port


current_slot: ContextVar[Any | None] = ContextVar("current_slot", default=None)

__all__ = [
    "ApprovalPort",
    "current_slot",
    "get_approval_port",
    "set_approval_port",
]
