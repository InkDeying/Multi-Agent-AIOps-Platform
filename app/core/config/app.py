"""应用基础、API 控制面安全与日志配置."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class AppConfig(BaseModel):
    """基础服务、安全门禁与日志配置."""

    # ==================== 应用基础 ====================
    app_name: str = Field(default="MultiAgentAIOps", description="应用名")
    app_version: str = Field(default="1.0.0", description="应用版本")
    debug: bool = Field(default=False, description="调试模式")
    host: str = Field(default="0.0.0.0", description="监听地址")
    port: int = Field(default=9900, description="监听端口")

    # ==================== API 控制面安全 ====================
    # 约定与 KB_ADMIN_TOKEN 一致: 留空 = 接口锁定 (403), 不做静默放行.
    admin_token: str = Field(
        default="",
        description=(
            "控制面写操作 (审批决定/任务删除/Skill 重载) 管理员 Token, "
            "请求头 X-Admin-Token; 留空则这些接口锁定"
        ),
    )
    kb_admin_token: str = Field(default="", description="知识库上传/删除管理员 Token")
    webhook_api_keys: str = Field(
        default="",
        description=(
            "Alertmanager webhook 合法密钥列表 (逗号分隔), "
            "匹配 X-API-Key 或 Authorization: Bearer; 留空则 webhook 锁定"
        ),
    )
    cors_allow_origins: str = Field(
        default="",
        description=(
            "CORS 允许来源 (逗号分隔), * 表示全部 (旧行为); "
            "留空表示不注册 CORS, 浏览器仅同源可访问"
        ),
    )

    # ==================== 日志 ====================
    log_level: str = Field(default="INFO", description="日志级别")
    log_dir: str = Field(default="logs", description="日志目录")
    log_retention_days: int = Field(default=14, description="日志保留天数")

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, v: str) -> str:
        return v.upper()
