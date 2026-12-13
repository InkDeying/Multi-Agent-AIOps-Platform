"""审批接口请求契约."""

from __future__ import annotations

from pydantic import BaseModel, Field


class DecideRequest(BaseModel):
    """审批决定请求体."""

    decision: str = Field(..., description="approved / denied / cancelled")
    decided_by: str = Field(default="", description="操作人标识 (邮箱/用户名/'system')")
    reason: str = Field(default="", description="决策原因, 留痕用")
