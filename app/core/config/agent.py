"""Agent 运行时、MCP 服务、Skill、权限审批、Deep 图与 LLM Wiki 配置."""

from __future__ import annotations

from typing import Any, Dict

from pydantic import BaseModel, Field


class AgentConfig(BaseModel):
    """Agent 执行策略、MCP、Skill、权限审批与 LLM Wiki 配置."""

    # ==================== Deep 诊断 & LLM Wiki ====================
    deep_diagnosis_enabled: bool = Field(
        default=True,
        description=(
            "deep 模式是否路由到 Deep Diagnosis Graph (多 Agent 深度诊断). "
            "默认开: 包含 Metric/Log/Infra/Runbook 隔离专业 Agent、EvidenceReducer、"
            "RCAJudge、Report、EvidencePlan、IncidentManager、CorrelationContext 和 Remediation, "
            "deep 请求会真走深度图并产出含证据链/候选/处置的 Markdown 报告 (需 langgraph 栈). "
            "置 False 则回落到 fast plan-execute-replan (无 langgraph 栈或想退回单链路时用)."
        ),
    )
    deep_investigation_max_rounds: int = Field(
        default=0, ge=0, le=3, description="0 保留单轮图；1–3 为自主调查总轮数（含首轮）"
    )
    wiki_enabled: bool = Field(
        default=True,
        description="是否在诊断收尾把本次诊断 ingest 进 LLM Wiki (data/wiki/)。关掉只是不沉淀, 不影响诊断。",
    )
    wiki_recall_enabled: bool = Field(
        default=True,
        description="是否在诊断前读 index 召回相关 wiki 页注入 prompt。召回失败永不影响诊断。",
    )
    wiki_summary_model: str = Field(
        default="",
        description="ingest 时合并页面用的模型。留空走 dashscope_router_model (便宜快); 非关键路径。",
    )
    wiki_recall_max_chars: int = Field(
        default=2000,
        description="单次召回注入的 wiki 页内容字符上限, 控制 prompt 体积。",
    )

    # ==================== MCP 远程工具 ====================
    mcp_system_transport: str = Field(
        default="streamable-http", description="本机系统 MCP 传输"
    )
    mcp_tool_timeout_sec: int = Field(
        default=120,
        description=(
            "单个工具调用的超时秒数 (应小于 diagnosis_task_timeout_sec)。"
            "API/SSE 路径没有整任务超时兜底, 靠它防住挂死的 MCP server; "
            "仅对异步工具生效。"
        ),
    )
    mcp_system_url: str = Field(
        default="http://localhost:9105/mcp", description="本机系统 MCP URL (psutil)"
    )
    mcp_websearch_transport: str = Field(
        default="streamable-http", description="联网搜索 MCP 传输"
    )
    mcp_websearch_url: str = Field(
        default="http://localhost:9106/mcp", description="联网搜索 MCP URL"
    )
    mcp_winlog_transport: str = Field(
        default="streamable-http", description="Windows 事件日志 MCP 传输"
    )
    mcp_winlog_url: str = Field(
        default="http://localhost:9108/mcp", description="Windows 事件日志 MCP URL"
    )
    mcp_network_transport: str = Field(
        default="streamable-http", description="网络诊断 MCP 传输"
    )
    mcp_network_url: str = Field(
        default="http://localhost:9109/mcp", description="网络诊断 MCP URL"
    )
    mcp_docker_transport: str = Field(
        default="streamable-http", description="Docker 管理 MCP 传输"
    )
    mcp_docker_url: str = Field(
        default="http://localhost:9111/mcp", description="Docker 管理 MCP URL"
    )

    # ==================== Agent 与权限/审批/预算 ====================
    agent_max_steps: int = Field(
        default=5, description="Plan-Execute 最大步骤 (防死循环)"
    )
    agent_max_reroutes: int = Field(
        default=1,
        description=(
            "Replanner 触发 Skill reroute 的最大次数 (防 Skill 之间反复横跳). "
            "业界主流 (LangGraph Supervisor + Handoff) 通常设 1-2."
        ),
    )
    agent_reroute_min_past_steps: int = Field(
        default=2,
        description=(
            "允许触发 Skill reroute 的最小已执行步数. "
            "证据不足时 (past_steps < 该值) 即使 LLM 想切也会被阻止."
        ),
    )
    agent_max_concurrency: int = Field(
        default=2, description="AIOps Agent 最大并发诊断数"
    )
    guardrails_block_high_risk_tools: bool = Field(
        default=True,
        description="是否默认拦截高风险写操作工具",
    )
    guardrails_allow_notification_tools: bool = Field(
        default=True,
        description="是否允许通知类工具",
    )
    mcp_lazy_tools_enabled: bool = Field(
        default=False,
        description=(
            "是否启用 MCP Lazy Tools 两阶段发现/执行. "
            "默认关闭: MCP 工具直接 bind 给 LLM, 单轮即可调用, 减少额外 LLM round. "
            "仅在 MCP 工具数量很大、需要按需暴露时才开启."
        ),
    )
    permission_mode: str = Field(
        default="normal",
        description=(
            "§1 cc-haha 借鉴, 工具权限模式. 取值: "
            "read_only (只允许只读工具) / normal (默认, Skill 白名单+高危黑名单) / "
            "ask_destructive (写工具走人工审批) / bypass (dev only, 跳过非硬墙检查). "
            "可被 state.permission_mode 单次会话覆盖."
        ),
    )
    approvals_enabled: bool = Field(
        default=True,
        description=(
            "是否启用真审批闭环 (ASK_DESTRUCTIVE 模式下命中 ask 时写入 approval_requests "
            "并等待人工 allow/deny). 关掉则保持旧行为: ask 直接转 deny + 提示."
        ),
    )
    approvals_timeout_sec: int = Field(
        default=300,
        description="单条审批请求最长等待秒数, 超时自动 deny.",
    )
    approvals_poll_interval_sec: float = Field(
        default=2.0,
        description="tool_runner 轮询审批决策的间隔, 越小响应越快越费 Postgres.",
    )
    skills_external_dirs: str = Field(
        default="",
        description=(
            "额外 Skill 根目录, 多个路径用逗号或系统 path separator 分隔. "
            "兼容 Hermes 风格的 <category>/<skill>/SKILL.md."
        ),
    )
    skills_disabled: str = Field(
        default="",
        description="禁用的 Skill name 列表, 多个用逗号分隔",
    )
    skills_platform: str = Field(
        default="",
        description="Skill 平台过滤值, 为空则自动识别 windows/linux/macos",
    )
    executor_parallel_enabled: bool = Field(
        default=True,
        description=(
            "Executor 是否启用 read-only 工具并行编排 (§3 cc-haha 借鉴). "
            "True 走 run_parallel_agent (按 ToolMeta.concurrency_safe 切批 gather), "
            "False 回退串行执行 (仍经过统一权限与审批边界)."
        ),
    )
    executor_max_iters: int = Field(
        default=4,
        description="Executor 单步内 LLM <-> tool 往返上限 (防 LLM 死循环调用工具)",
    )
    executor_max_parallel: int = Field(
        default=6,
        description="Executor 单批工具并行上限 (cc-haha 默认 10, OnCall 保守取 6)",
    )
    agent_executor_model: str = Field(
        default="",
        description=(
            "Executor 使用的模型. 留空则走 dashscope_chat_model. "
            "建议接 deepseek-v4-flash 之类的快模型: Executor 每步都要 LLM, 跑得最频繁, "
            "用 pro 会非常慢. 报告综合那一步用 pro 最划算."
        ),
    )
    agent_report_model: str = Field(
        default="",
        description=(
            "最终报告合成使用的模型. 留空则走 dashscope_chat_model (推荐 pro). "
            "Replanner 用 flash 做快速决策, 决策 is_finished=true 后再用 report_model "
            "单独写一份高质量的 5 段 SRE 报告, 质量 / 速度两头兼顾."
        ),
    )
    agent_planner_model: str = Field(
        default="",
        description=(
            "Planner / Replanner 使用的模型. 留空则走 dashscope_router_model (qwen-turbo). "
            "结构化输出 (Plan/Act) 不需要大模型, 用 router_model 可减少 60-80% 时延. "
            "想换回 qwen-max 填 'qwen-max' 即可."
        ),
    )
    agent_replanner_fast_path_threshold: int = Field(
        default=2,
        description=(
            "Replanner 快路径门槛: 当 plan 剩余步数 >= 该值且上一步未失败时, "
            "跳过 Replanner LLM 直接进入下一步. 设为 0 则禁用快路径 (每步都 replan)."
        ),
    )
    agent_replanner_past_step_chars: int = Field(
        default=2000,
        description=(
            "Replanner prompt 中每条 past_step result 的字符上限. "
            "防止全量历史 (尤其工具返回 10KB+) 把 LLM 上下文撑爆, 也提速."
        ),
    )
    harness_max_total_tokens: int = Field(
        default=0, description="单次 Harness run 的总 token 硬上限, 0 表示不限制"
    )
    harness_max_total_ms: int = Field(
        default=0, description="单次 Harness run 的总耗时硬上限, 0 表示不限制"
    )
    harness_budget_warn_ratio: float = Field(
        default=0.8, description="达到预算比例后输出 warning 事件"
    )

    @property
    def mcp_servers(self) -> Dict[str, Dict[str, Any]]:
        """组装 MCP 服务器配置, 将扁平字段转为 langchain-mcp-adapters 期望的嵌套字典."""
        return {
            "system": {
                "transport": self.mcp_system_transport,
                "url": self.mcp_system_url,
            },
            "websearch": {
                "transport": self.mcp_websearch_transport,
                "url": self.mcp_websearch_url,
            },
            "winlog": {
                "transport": self.mcp_winlog_transport,
                "url": self.mcp_winlog_url,
            },
            "network": {
                "transport": self.mcp_network_transport,
                "url": self.mcp_network_url,
            },
            "docker": {
                "transport": self.mcp_docker_transport,
                "url": self.mcp_docker_url,
            },
        }
