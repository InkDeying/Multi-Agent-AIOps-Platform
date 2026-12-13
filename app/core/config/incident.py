"""Incident Pipeline、Postgres、Redis Streams、Worker、限流与指标后端配置."""

from __future__ import annotations

from pydantic import BaseModel, Field


class IncidentPipelineConfig(BaseModel):
    """事件管线、持久化、队列、限流与外部指标源配置."""

    # ==================== Redis / Postgres ====================
    redis_url: str = Field(
        default="redis://localhost:6379/0", description="Redis 连接地址"
    )
    database_url: str = Field(
        default="postgresql://multi_agent:multi_agent@localhost:5432/multi_agent_aiops",
        description="Postgres 连接地址, 用于 Incident/Evidence/AgentRun 事实库",
    )
    database_pool_min_size: int = Field(
        default=1, description="Postgres 连接池最小连接数"
    )
    database_pool_max_size: int = Field(
        default=10, description="Postgres 连接池最大连接数"
    )

    # ==================== Incident Pipeline & Queue ====================
    incident_pipeline_enabled: bool = Field(
        default=True,
        description="是否启用工业化 Incident Pipeline: Webhook 入库 + Redis Stream 入队",
    )
    incident_time_bucket_sec: int = Field(
        default=300,
        description="Incident 聚合时间桶秒数, 用于没有 groupKey 时生成 correlation_key",
    )
    incident_queue_stream: str = Field(
        default="aiops:incident_tasks",
        description="Redis Streams 中的诊断任务 stream 名",
    )
    incident_queue_dlq_stream: str = Field(
        default="aiops:incident_tasks:dlq",
        description=(
            "Redis Streams 死信队列 stream 名. "
            "为什么需要: 超过最大重试次数或消息格式损坏时, 不能无限重试, "
            "也不能静默丢弃, 所以把原消息和失败原因转移到 DLQ 供人工排查."
        ),
    )
    incident_queue_consumer_group: str = Field(
        default="diagnosis-workers",
        description="Redis Streams consumer group 名",
    )
    incident_queue_priority_enabled: bool = Field(
        default=True,
        description=(
            "是否启用优先级队列 (改造文档第 4 步). 开启后任务按严重度分流到 "
            "{stream}:critical/high/normal/low 四条 Stream, Worker 按 critical→high→normal→low "
            "顺序消费, 严重告警真正插队. 关闭则回落单 Stream FIFO."
        ),
    )
    incident_queue_maxlen: int = Field(
        default=10000,
        description="Redis Streams 近似最大长度, 防止演示环境无限增长",
    )

    # ==================== Diagnosis Worker ====================
    diagnosis_worker_consumer_name: str = Field(
        default="worker-1",
        description="Diagnosis Worker 默认 consumer 名",
    )
    diagnosis_worker_block_ms: int = Field(
        default=5000,
        description="Diagnosis Worker 读取 Redis Stream 的阻塞等待毫秒数",
    )
    diagnosis_worker_reclaim_idle_ms: int = Field(
        default=900000,
        description=(
            "Pending 消息空闲多久后允许被其他 Worker 认领, 默认 15 分钟. "
            "为什么要比单次普通诊断长: 避免长诊断还在运行时被别的 Worker 重复执行."
        ),
    )
    diagnosis_worker_reclaim_count: int = Field(
        default=5,
        description="每轮最多回收多少条 stale pending 任务, 防止一次回收太多压垮 Worker.",
    )
    diagnosis_worker_heartbeat_interval_sec: int = Field(
        default=10,
        description="Worker heartbeat 写入 Redis 的间隔秒数.",
    )
    diagnosis_worker_heartbeat_ttl_sec: int = Field(
        default=30,
        description="Worker heartbeat key 的 TTL 秒数, 过期表示该 Worker 可能已经退出.",
    )
    diagnosis_task_timeout_sec: int = Field(
        default=600,
        description="单个诊断任务最大运行秒数. 超时后进入 retry 或 DLQ, 避免任务永久占用 Worker.",
    )
    diagnosis_task_max_attempts: int = Field(
        default=3,
        description="单个诊断任务最大尝试次数",
    )
    diagnosis_requeue_interval_sec: int = Field(
        default=30,
        description=(
            "Worker 补偿扫描间隔秒数: 重投 'pending 但从未成功入队' 的任务; "
            "<=0 关闭补偿。"
        ),
    )
    diagnosis_requeue_grace_sec: int = Field(
        default=60,
        description=(
            "补偿扫描的宽限秒数: 只扫 updated_at 早于该窗口的任务, "
            "避开 '刚落库正在投递/刚被认领' 的在途任务。"
        ),
    )
    diagnosis_requeue_batch_size: int = Field(
        default=50,
        description="补偿扫描单轮最多重投的任务数。",
    )

    # ==================== 限流 (用户/IP/来源) ====================
    rate_limit_enabled: bool = Field(
        default=True,
        description="是否启用接口限流 (改造文档第 8 步). Redis 不可用时自动放行 (fail-open).",
    )
    rate_limit_manual_per_ip_per_min: int = Field(
        default=20,
        description="单 IP 每分钟最多手动诊断请求数 (同步 diagnose + submit 共用)",
    )
    rate_limit_webhook_per_source_per_min: int = Field(
        default=500,
        description="单来源 (Alertmanager receiver) 每分钟最多告警条数",
    )
    rate_limit_webhook_per_ip_per_sec: int = Field(
        default=50,
        description="单 IP/API Key 每秒最多 webhook 请求数",
    )

    # ==================== 高并发 / 分布式并发槽 ====================
    distributed_limiter_enabled: bool = Field(
        default=True,
        description="是否启用 Redis 分布式并发槽 (跨进程全局限流). 关掉则各入口不限流 (仅本地开发).",
    )
    limiter_key_prefix: str = Field(
        default="aiops:limiter",
        description="分布式并发槽在 Redis 里的 key 前缀, 形如 aiops:limiter:{resource}",
    )
    limiter_default_ttl_sec: int = Field(
        default=90,
        description="槽位 TTL 秒数: 进程崩溃没释放时, 到期自动回收, 防止槽位永久泄漏",
    )
    limiter_default_refresh_sec: int = Field(
        default=30,
        description="长任务运行期间心跳续期间隔, 必须明显小于 TTL",
    )
    manual_diagnosis_concurrency: int = Field(
        default=2,
        description="手动诊断 (同步 SSE 入口) 全局并发上限. 满了同步入口返回'稍后重试'或走 submit 排队.",
    )
    worker_diagnosis_concurrency: int = Field(
        default=2,
        description="后台 Worker 诊断全局并发上限 (所有 Worker 副本共享). 满了 Worker 等待而不是超跑.",
    )

    # ==================== Prometheus / 真指标后端 (可选) ====================
    prometheus_url: str = Field(
        default="",
        description="Prometheus / VictoriaMetrics HTTP API 基地址, 留空则禁用真指标后端",
    )
    prometheus_timeout_sec: float = Field(
        default=8.0,
        description="Prometheus HTTP API 超时秒数, 超时即返回错误说明, 不阻塞诊断主链路",
    )
