"""应用配置管理 (模块化组合入口).

原 814 行单体 ``app/config.py`` 已按职责拆分为五个配置子模块:
  - ``app.core.config.app``       基础服务、控制面安全门禁与日志
  - ``app.core.config.llm``       DashScope / DeepSeek / Embedding / Local LLM
  - ``app.core.config.rag``       Milvus、RAG 检索/重排、Chat 记忆与联网搜索
  - ``app.core.config.incident``  Postgres、Redis Streams、Worker、限流与 Prometheus
  - ``app.core.config.agent``     MCP 服务、Agent 运行时、权限审批、Skill 与 Wiki

``Settings`` 组合全部子模块, 对外 100% 保持全部现有 ``.env`` 键名、字段名、
默认值与 ``settings`` / ``get_settings()`` 访问契约不变。
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config.agent import AgentConfig
from app.core.config.app import AppConfig
from app.core.config.incident import IncidentPipelineConfig
from app.core.config.llm import LLMConfig
from app.core.config.rag import RAGConfig


class Settings(
    AppConfig,
    LLMConfig,
    RAGConfig,
    IncidentPipelineConfig,
    AgentConfig,
    BaseSettings,
):
    """应用全局配置 (组合全部领域配置组)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    def validate_runtime(self) -> None:
        """运行时校验 (由统一组合根 app.bootstrap 启动时调用).

        当 ``local_llm_force=True`` 或 ``local_llm_enabled=True`` 时, 允许在无云端
        API Key 的离线环境中启动 (与 ``get_chat_llm()`` 的本地兜底逻辑对齐)。
        """
        if self.local_llm_force or self.local_llm_enabled:
            return

        configured_models = [
            self.dashscope_chat_model,
            self.dashscope_router_model,
            self.agent_planner_model,
            self.agent_executor_model,
            self.agent_report_model,
        ]
        providers = {
            self.resolve_chat_provider(model)
            for model in configured_models
            if (model or "").strip()
        }

        if "dashscope" in providers and (
            not self.dashscope_api_key or self.dashscope_api_key.startswith("sk-your")
        ):
            raise RuntimeError(
                "DASHSCOPE_API_KEY 未配置. 请编辑 .env 文件填入真实 API key. "
                "申请地址: https://bailian.console.aliyun.com/"
            )
        if "deepseek" in providers and (
            not self.deepseek_api_key or self.deepseek_api_key.startswith("sk-your")
        ):
            raise RuntimeError(
                "DEEPSEEK_API_KEY 未配置. 当前模型配置使用 deepseek*, "
                "请编辑 .env 文件填入真实 DeepSeek API key. "
                "申请地址: https://platform.deepseek.com/"
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取配置单例 (支持测试通过 get_settings.cache_clear() 重置)."""
    return Settings()


# 全局便捷访问
settings = get_settings()

__all__ = [
    "AgentConfig",
    "AppConfig",
    "IncidentPipelineConfig",
    "LLMConfig",
    "RAGConfig",
    "Settings",
    "get_settings",
    "settings",
]
