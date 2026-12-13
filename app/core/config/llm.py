"""LLM、Embedding 与本地模型兜底配置."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class LLMConfig(BaseModel):
    """Chat / Embedding / 本地 LLM 兜底配置."""

    # ==================== DashScope LLM ====================
    dashscope_api_key: str = Field(default="", description="DashScope API Key")
    dashscope_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        description="DashScope OpenAI 兼容模式 URL",
    )
    dashscope_chat_model: str = Field(default="qwen-max", description="Chat 模型")
    dashscope_router_model: str = Field(default="qwen-turbo", description="Router 模型")

    # ==================== DeepSeek (OpenAI 兼容) ====================
    # 当 *_chat_model / *_router_model / agent_planner_model 名字以 "deepseek" 开头时,
    # get_chat_llm 会自动切到 DeepSeek 的 base_url + api_key.
    deepseek_api_key: str = Field(
        default="", description="DeepSeek API Key (platform.deepseek.com)"
    )
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com",
        description="DeepSeek OpenAI 兼容 URL",
    )

    # ==================== Embedding ====================
    dashscope_embedding_model: str = Field(
        default="text-embedding-v4", description="Embedding 模型"
    )
    dashscope_embedding_dim: int = Field(default=1024, description="Embedding 向量维度")
    embedding_provider: str = Field(
        default="dashscope",
        description="Embedding 提供方: dashscope / ollama",
    )
    ollama_base_url: str = Field(
        default="http://localhost:11434",
        description="Ollama 本地服务地址, 用于本地 embedding",
    )
    ollama_embedding_model: str = Field(
        default="bge-m3",
        description="Ollama embedding 模型名, 推荐 bge-m3",
    )
    ollama_embedding_dim: int = Field(
        default=1024,
        description="Ollama embedding 向量维度, bge-m3 通常为 1024",
    )
    ollama_embedding_batch_size: int = Field(
        default=16,
        description="调用 Ollama /api/embed 时每批文本数量",
    )
    ollama_embedding_timeout_sec: float = Field(
        default=60.0,
        description="Ollama embedding HTTP 调用超时秒数",
    )

    # ==================== 本地 LLM 兜底 (断网/无 API key 时使用) ====================
    local_llm_enabled: bool = Field(
        default=False,
        description="是否启用本地 LLM 兜底 (DashScope 不可达时自动切换)",
    )
    local_llm_force: bool = Field(
        default=False,
        description="强制使用本地 LLM (跳过 DashScope), 适合无 API key 或纯离线开发",
    )
    local_llm_base_url: str = Field(
        default="http://localhost:11434/v1",
        description="本地 LLM OpenAI 兼容接口 URL (Ollama 默认 11434)",
    )
    local_llm_model: str = Field(
        default="qwen2.5:7b",
        description="本地 LLM 模型名 (建议 qwen2.5:7b 或更大, 需支持 tool calling)",
    )
    local_llm_api_key: str = Field(
        default="ollama",
        description="本地 LLM API Key (Ollama 任意值即可, 一般填 'ollama')",
    )
    local_llm_probe_host: str = Field(
        default="dashscope.aliyuncs.com",
        description="探测 DashScope 是否可达的目标域名 (TCP 443)",
    )
    local_llm_probe_ttl_sec: int = Field(
        default=30,
        description="探测结果缓存秒数 (防止每次调用都探测)",
    )

    @field_validator("dashscope_api_key")
    @classmethod
    def _validate_api_key(cls, v: str) -> str:
        if not v or v.startswith("sk-your") or v == "":
            # 不直接 raise, 启动时由 bootstrap.start_runtime() 统一检查并给出友好提示
            return v
        return v

    @field_validator("embedding_provider")
    @classmethod
    def _normalize_embedding_provider(cls, v: str) -> str:
        value = (v or "dashscope").lower().strip()
        if value not in {"dashscope", "ollama"}:
            raise ValueError("embedding_provider 只能是 dashscope 或 ollama")
        return value

    def resolve_chat_provider(
        self, model_name: str | None = None
    ) -> Literal["local", "deepseek", "dashscope"]:
        """根据模型名与本地兜底开关显式解析 Chat Provider."""
        if self.local_llm_force:
            return "local"
        selected = (model_name or self.dashscope_chat_model or "").strip().lower()
        if selected.startswith("deepseek"):
            return "deepseek"
        return "dashscope"
