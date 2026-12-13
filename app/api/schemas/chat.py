"""RAG 聊天接口请求契约."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """RAG 聊天请求."""

    session_id: str = Field(default="default", description="会话 ID, 用于多轮对话")
    question: str = Field(..., description="用户问题", min_length=1, max_length=2000)
    top_k: int | None = Field(
        default=None,
        description="可选: 覆盖知识库返回片段数; 不填则按 RAG_TOP_K 默认值",
        ge=1,
        le=20,
    )
    web_search: bool = Field(default=False, description="是否启用受限联网搜索补充资料")
    mcp_tools: bool = Field(default=True, description="是否允许 RAG Chat 调用 MCP 只读工具")

    model_config = {
        "json_schema_extra": {
            "example": {
                "session_id": "session-001",
                "question": "Redis 内存使用率过高怎么处理?",
                "web_search": False,
                "mcp_tools": True,
            }
        }
    }
