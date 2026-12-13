"""AIOps 多智能体接口的数据模型."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.domain.incidents.models import DiagnosisMode, parse_diagnosis_mode


class DiagnosisRequest(BaseModel):
    """AIOps 诊断请求."""

    session_id: str = Field(default="default", description="会话 ID")
    query: str = Field(
        ...,
        description="告警内容 / 故障现象 / 运维问题",
        min_length=1,
        max_length=4000,
    )
    diagnosis_mode: DiagnosisMode = Field(
        default=DiagnosisMode.FAST,
        description="诊断模式: fast=日常 Plan-Execute-Replan; deep=深度多 Agent 组诊断入口",
    )

    @field_validator("diagnosis_mode", mode="before")
    @classmethod
    def _normalize_diagnosis_mode(cls, value: object) -> DiagnosisMode:
        return parse_diagnosis_mode(value)

    model_config = {
        "json_schema_extra": {
            "example": {
                "session_id": "diag-001",
                "query": "数据库 CPU 使用率持续 100%, 已经 30 分钟, 业务受影响",
                "diagnosis_mode": "fast",
            }
        }
    }


class DiagnoseSubmitRequest(BaseModel):
    """手动诊断『提交排队』请求."""

    query: str = Field(
        ..., min_length=1, max_length=4000, description="告警内容 / 故障描述"
    )
    mode: str = Field(default="fast", description="fast / deep")
    session_id: str = Field(default="web-submit", description="来源会话标识")
    severity: str = Field(default="warning", description="critical / warning / info")
    service: str = Field(default="", description="可选: 关联服务/实例")


# ============================================================
# SSE 事件 schema (仅用于 OpenAPI 文档示例, 实际 SSE 用 JSON 字符串)
# ============================================================
EventType = Literal[
    "start",           # 流程启动
    "mode_selected",   # 诊断模式已确认
    "skill_selected",  # SkillRouter 选定 Skill
    "plan",            # Planner 完成, 给出初始计划
    "step_start",      # Executor 开始单步
    "step_complete",   # Executor 完成单步
    "replan",          # Replanner 给出新计划
    "report",          # 生成最终报告
    "complete",        # 流程结束
    "error",           # 错误
]
