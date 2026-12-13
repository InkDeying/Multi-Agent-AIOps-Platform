"""Incident 与诊断任务 HTTP 请求契约."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class FromChatRequest(BaseModel):
    """聊天升级为事件的请求体."""

    session_id: str = Field(default="web-chat", description="聊天会话 id, 用于关联")
    query: str = Field(..., min_length=1, max_length=4000, description="升级原因 / 用户原话")
    title: str = Field(default="", max_length=200, description="可选简短标题, 不填用 query 前 80 字")
    severity: str = Field(default="warning", description="critical / warning / info")
    service: str = Field(default="", description="若聊天里提到具体服务/实例, 带过来便于关联")
    diagnosis_mode: str = Field(default="fast", description="fast / deep")
    chat_excerpt: str = Field(default="", description="可选: 最近几轮聊天文本, 写入 incident metadata 留痕")
    rag_hits: list[dict[str, Any]] = Field(default_factory=list, description="可选: RAG 命中片段, 写入 metadata")


class BulkDeleteTasksRequest(BaseModel):
    """批量删除事件历史."""

    task_ids: list[str] = Field(..., min_length=1, max_length=100)
