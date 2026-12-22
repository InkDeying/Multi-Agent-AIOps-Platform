# 系统架构

本文承载无法简洁放入根级运行地图的长期架构细节，描述当前代码已经实现的架构、边界和限制。
Agent 导航和关键编辑边界由 [AGENTS.md](../AGENTS.md) 维护；用户价值、安装和快速开始由
[README](../README.md) 维护；并发验证步骤由
[并发测试指南](CONCURRENCY_TEST_GUIDE.md) 维护；历史压测结果由
[压测报告](PRESSURE_TEST_REPORT.md) 维护。架构事实变化时应在同一次修改中更新对应的信息
所有者，并通过链接引用，避免重复维护同一事实。

## 1. 系统定位

Multi-Agent AIOps Platform V3 是面向 OnCall / SRE 场景的参考实现。它把用户故障描述或
Alertmanager 告警转换为诊断任务，通过 Skill、RAG 和 MCP 工具收集证据，并输出可追溯报告。

V3 解决的是演示型 Agent 经常缺失的工程边界：

- API 接入与重诊断执行分离
- Redis Streams 队列削峰与 Worker 后台消费
- Postgres 事实记录和证据审计
- fast / deep 两条诊断图
- 全局并发槽、限流、重试与 DLQ
- 工具权限、Guardrail 和人工审批结构
- 可复现的检索评测与并发测试

它仍是个人维护的参考工程，不代表已经完成生产环境所需的认证、多租户、细粒度授权、完整测试、
高可用部署和灾备设计。

## 2. 系统上下文

```mermaid
flowchart TD
    User["用户 / Web UI"] --> API["FastAPI API"]
    Alertmanager --> API

    API --> Sync["同步 SSE 诊断"]
    API --> Facts[("Postgres 事实库")]
    API --> Queue[("Redis Streams")]

    Queue --> W1["Worker 1"]
    Queue --> W2["Worker 2"]
    Queue --> W3["Worker 3"]

    Sync --> Runner["Diagnosis Runner"]
    W1 --> Runner
    W2 --> Runner
    W3 --> Runner

    Runner --> Fast["fast graph"]
    Runner --> Deep["deep graph"]

    Fast --> RAG["Milvus + BM25 + Rerank"]
    Deep --> RAG
    Fast --> MCP["MCP / local tools"]
    Deep --> MCP

    Runner --> Facts
    Runner --> Wiki["LLM Wiki"]
    Runner --> Report["Markdown 报告"]
```

### 两种接入路径

| 路径 | 入口 | 适用场景 | 执行位置 |
| --- | --- | --- | --- |
| 同步诊断 | `POST /api/v1/aiops/diagnose` | 少量即时交互，需要 SSE 过程事件 | API 进程 |
| 后台诊断 | `POST /api/v1/aiops/diagnose/submit` 或 Alertmanager Webhook | 并发、告警洪峰、需要任务历史 | Redis 队列后的 Worker |

两条路径复用 `app/workflows/diagnosis/runner.py`，但后台路径会先把任务事实写入 Postgres，
再通过 Redis Streams 交给 Worker。

## 3. fast 诊断图

```text
Skill Router
    -> Planner
    -> Executor
    -> Replanner
    -> Report
```

### Skill Router

`app/workflows/fast/nodes/skill_router.py` 把 Skill 的名称、描述和触发词组织成菜单，请 LLM
返回结构化选择。
当 LLM 失败时，规则只负责判断输入是否属于 OnCall 范围，再回退到 `generic_oncall` 或直接结束。

### Planner / Executor / Replanner

- Planner 根据选中的 Playbook 生成诊断步骤。
- Executor 通过 `app/ai/runtime/tool_filter.py` 和权限决策收窄工具，再经 `app/ai/runtime/react_loop.py` 与 `tool_executor.py` 执行当前步骤。
- Replanner 结合 `app/workflows/fast/replan_policy.py` 和已获得证据继续、调整、切换 Skill 或结束。
- `app/ai/runtime/policy.py` 统一管理模型档位、运行上限与预算评估；fast 专属 Prompt 归位于 `app/workflows/fast/prompts.py`。

fast 图的装配入口为 `app/workflows/fast/graph.py`（`build_fast_graph()`），状态契约位于
`app/workflows/fast/state.py`，节点实现集中在 `app/workflows/fast/nodes/`。

### 工具边界

Skill 的 `allowed_tools` 不是对所有查询工具的绝对白名单：

- 写入、通知和高风险工具必须由 Skill 显式声明。
- 已在 ToolMeta（`app/ai/tools/registry.py`）中登记为只读的工具，可由运行时策略补充，降低 Skill 漏配导致模型猜测的风险。
- 未在 ToolMeta 登记的工具遵循 fail-closed 策略：`normal` 模式默认拦截，`ask_destructive` 模式需人工确认，仅 `bypass` 放行。
- PermissionMode 与 Guardrail 会继续给候选工具生成 `allow / ask / deny` 决策；`fast`（并行与串行）、`deep` 专业 Agent、`Lazy MCP` 和 `RAG Chat` 统一复用同一套 `evaluate_tools_for_allowlist` + `resolve_tool_permission` + `ExecutionContext` 边界。
- 高风险工具默认阻断；`ask_destructive` 模式可以进入人工审批。

`app/ai/tools/loader.py` 按 **MCP 优先、本地兜底** 装配基础工具（并按需纳入 Prometheus 工具）及元数据登记完整性检查。早期的 `delegate_to_*` 二级委托层已移除，由 `fast` 直接调用原子工具、`deep` 负责多专家并行取证。

## 4. deep 诊断图

`DEEP_INVESTIGATION_MAX_ROUNDS=0` 时使用下图。设为 1–3 时，`CorrelationContext` 和
`EvidenceReducer` 均转向 `investigation_controller`：先提出或复核可证伪假设，再由程序校验
检查目录、目标、时窗、历史指纹、反证与预算。可补查时进入 `EvidencePlan`，否则只进入一次
`RCAJudge`。两张图按进程分开缓存。详见[自主调查说明](DEEP_INVESTIGATION_DESIGN.md)。

```text
IncidentManager
    -> CorrelationContext
    -> EvidencePlan
    -> MetricAgent / LogAgent / InfraAgent / RunbookAgent
    -> EvidenceReducer
    -> RCAJudge
    -> RemediationPlanner
    -> ReportAgent
```

### 上下文和派遣

- `app/workflows/diagnosis/deep_context.py` 在图启动前读取任务、事件组和 LLM Wiki 上下文，
  并把成功、未找到或读取异常状态显式注入 Deep state。
- IncidentManager 只规范化已注入的任务事实；手动 SSE 没有任务事实时会安全降级。
- CorrelationContext 只把已注入的同组告警和 Wiki 历史经验转换为 Evidence，不执行 IO。
- EvidencePlan 在单轮模式下使用关键词，自主模式下仅编译已通过校验的定向任务。图结构固定为四路 fan-out，
  未被派遣的节点通过 Guard 跳过，不调用 LLM。

### 专业 Agent

| Agent | 当前数据来源 | Evidence 类型 | 当前限制 |
| --- | --- | --- | --- |
| MetricAgent | Prometheus（配置时优先）与本机系统工具 | `metric_snapshot` | 未配置 Prometheus 时只能观察运行 Agent 的本机 |
| LogAgent | 已导入 RAG 语料中的告警规则、可选日志模板和 SOP | `log_excerpt` | 不直接连接 Loki / Elasticsearch，也不读取原始日志 |
| InfraAgent | 本机系统工具及已连接的只读 Docker / Network MCP 工具 | `infra_snapshot` | 外部工具缺失时只能返回本机快照 |
| RunbookAgent | RAG 中的 SOP、Runbook 和告警处理建议 | `runbook_match` | 与 LogAgent 共用检索工具，通过 Prompt 区分关注点 |

专业 Agent 使用隔离的最小 LLM/工具循环，只把压缩 Evidence 写入共享状态，中间对话不会互相
传播。单个 Agent 失败时会返回带 `error_type` 的 Evidence，避免整张图因一个数据源失败而中断。

deep 图的装配入口为 `app/workflows/deep/graph.py`，共享状态位于
`app/workflows/deep/state.py`，专属 Prompt 位于 `app/workflows/deep/prompts.py`，各节点实现集中在
`app/workflows/deep/nodes/`；自主调查的提案模型、收敛策略、控制节点与受限探针分别位于
`app/workflows/deep/investigation.py`、`app/workflows/deep/investigation_policy.py`、
`app/workflows/deep/nodes/investigation_controller.py` 和 `app/workflows/deep/specialists/probes.py`。

专业 Agent 从统一基础工具目录（`app/ai/tools/loader.py`）按只读白名单切片，并通过
`evaluate_tools_for_allowlist` 接入与 fast 一致的 `PermissionMode` 决策和 `ExecutionContext`
运行预算控制，不再传 `decisions=None`。

### 归并、RCA 与处置

- EvidenceReducer 单轮按类型排序，多轮增量归并同目标、同窗口的有效观测。失败和知识检索不计入根因支持引用。
- 单轮 RCAJudge 只提出待验证假设；模型失败或引用无效时不给出确定根因。自主模式由控制器使用模型复核，
  RCAJudge 在终局按领域规则再次校验。证据不足和待验证报告仅保留只读建议，不自动写入 Wiki。
- RemediationPlanner 生成建议，不直接执行处置。包含写入风险的建议必须标记人工确认。
- ReportAgent 输出引用 Evidence 的结构化 Markdown 报告。

deep 图内部使用 `ev_0` 这类内存引用关联 Evidence；后台任务的审计路径
（`app/workflows/diagnosis/audit_runner.py::run_diagnosis_with_audit`）会将专业 Agent 产出的 `evidence`、
`candidates`、`rca`、`remediation` 与最终 `report` 完整持久化到 Postgres 事实库。
自主模式多轮重复 `evidence_plan/evidence/candidates`；新增 `investigation_review` 事件。
Worker 保存 `investigation_plan/investigation_review` 过程证据，按 `investigation_id` 区分重试，
仅使用同一次调查的 `ref` 对应报告引用，不能按入库顺序推断。工具审计携带 `check_id`。
诊断完成后的 LLM Wiki 沉淀由 `app/workflows/diagnosis/wiki_hooks.py` 运行在受控后台任务中，与核心诊断超时解耦，进程退出时由
`app/bootstrap.py` 优雅等待收尾。

## 5. RAG 链路

```text
Markdown / SOP / Alert corpus
    -> 结构化切分
    -> Parent-Child chunks
    -> child 向量写入 Milvus
    -> Vector + BM25 召回
    -> RRF 融合
    -> 可选 Rerank
    -> top-k parent context
```

RAG Chat 的 query 改写和历史摘要压缩位于 `app/ai/rag/query_transform.py`，只负责
LLM 驱动的文本变换；Redis 会话读取、压缩阈值、消息裁剪和摘要写回位于
`app/services/chat/compaction.py`，避免 AI 引擎反向依赖 Services。

Milvus 的连接生命周期、健康检查、Collection 管理和底层查询/删除原语位于
`app/infra/milvus.py`；`app/ai/rag/document_index.py` 负责文档索引能力，
LangChain VectorStore、Hybrid Search、Rerank 和 Parent-Child 检索编排也位于
`app/ai/rag/`。Service 不直接依赖 Milvus SDK。

RAG Chat 会话消息和跨 session 的 AIOps 诊断报告缓存统一位于
`app/domain/chat_memory/store.py`，使用不同 key 域但复用同一个 Redis 客户端。Agent 可见的完整工具目录由
`app/ai/tools/loader.py` 统一装配并校验元数据完整性。
同步诊断是否写入短期报告缓存由 `app/services/diagnosis/stream_service.py` 通过 Report Hook 注入；
Worker 不传该 Hook，`workflows/diagnosis/runner.py` 不再直接写 RAG Chat 存储。

默认公开语料包括 954 条 Prometheus 告警文档、通用/Redis/MySQL SOP 和评测 Runbook。

检索结果和指标依赖当前语料、Embedding、Milvus Collection、Reranker、模型和运行环境。
历史结果只能作为对应配置的证据，不能视为所有部署的保证。

## 6. 事实、状态和审计

### Postgres

Postgres 保存长期事实，包括 Alert、IncidentGroup、DiagnosisTask、AgentRun、ToolCall、Evidence、
ApprovalRequest 和 Report。Schema 当前由 `app/infra/postgres.py` 初始化；变更需要兼容与恢复方案。

### Redis

Redis 保存运行态队列、Consumer Group、Worker 心跳、全局并发槽、限流计数和部分会话数据。
它不是诊断事实的最终权威。

### LLM Wiki

`data/wiki/` 保存运行时经验。除 `CONVENTIONS.md` 外的内容由 `.gitignore` 排除，因为其中可能包含
真实事件信息。不能把运行时 Wiki 当作可公开提交的普通文档。`log.md` 流水行与 `index.md` 目录行的
格式由 `app/ai/wiki/text_utils.py` 单一定义，文件路径由 `app/ai/wiki/paths.py` 统一提供，写端 ingest 与读端查询 API 共用同一组
render/parse 函数，并有往返测试防止读写两端漂移。

## 7. 并发和失败恢复

系统区分三种不同数量：接入请求数、排队任务数、真实执行中的诊断数。

```text
请求洪峰
    -> API 校验、落库、入队
    -> Redis Streams 按优先级缓冲
    -> Worker 领取
    -> Redis 全局执行槽限制昂贵诊断
    -> 成功 ACK / 失败重试 / 最终 DLQ
```

- 手动接口和 Webhook 使用固定窗口限流；Redis 不可用时采用 fail-open。
- 任务投递采用 "Postgres 原子占位 → XADD → 回写消息 id" 协议（`app/domain/incidents/dispatcher.py`）。
  入队失败时占位被释放、任务回到 "pending 且无消息" 状态，接口如实返回
  `enqueued=false`；复用去重任务时若其从未入队，提交方会补投而不是静默复用。
- Worker 周期运行补偿扫描（`DIAGNOSIS_REQUEUE_*`）：重投 "pending 但从未成功入队"
  的任务，宽限期避开在途投递。它与 Pending 回收（XAUTOCLAIM）互补——后者只能
  回收已投递未 ACK 的消息，覆盖不到 XADD 从未成功的任务。
- Worker 心跳、Pending 回收、入队补偿、最大尝试次数和 DLQ 防止任务静默丢失。
- 增加 Worker 数量不会自动提高真实诊断并发；全局执行槽仍是上限。
- 同步 SSE 与后台 Worker 使用不同的全局槽，避免一种入口独占全部资源。

详细验证方式见[并发测试指南](CONCURRENCY_TEST_GUIDE.md)。

## 8. 进程与部署边界

| 进程 | 入口 | 说明 |
| --- | --- | --- |
| API | `uvicorn app.main:app` | HTTP/SSE、前端静态文件、同步诊断和任务提交 |
| Worker | `python -m app.worker` | 消费队列并执行后台诊断 |
| MCP system | `mcp_servers/system_server.py` | 本机/容器系统快照 |
| MCP websearch | `mcp_servers/websearch_server.py` | 本地 open-webSearch 适配 |
| MCP network | `mcp_servers/network_server.py` | 跨平台 DNS、HTTP、端口和 Ping |
| MCP winlog（宿主机） | `mcp_servers/winlog_server.py` | Windows 事件日志（需在 Windows 宿主机运行，不纳入 Linux Compose `app` Profile） |
| MCP docker（宿主机） | `mcp_servers/docker_server.py` | Docker 查询与受控重启能力（需宿主机 Docker CLI，不默认挂载 `docker.sock`） |
| open-webSearch | `open-webSearch-main/` | 独立 Node.js 搜索服务 |

API 和 Worker 使用同一个 Python 镜像，通过 Compose Command 区分角色；`docker-compose.yml` 通过 YAML anchor 复用 Worker 配置，并显式声明 Worker 对 Milvus（`standalone`）的健康依赖。

## 9. 已知工程限制

- 已有聚焦图拓扑、全仓 AST 分层、事件信封、权限预算审计、多进程同步与前端模块图完整性的 `unittest` 测试，
  以及 `pyproject.toml` 元数据与 Ruff 规则固定，但尚无 CI Workflow，且单测不覆盖真实 Provider、
  数据库、MCP 或端到端链路。
- 进程内 BM25 索引与 SkillRegistry 通过 `app/infra/sync_signal.py` 的 Redis 版本号实现多进程懒同步，
  仍适用于中小规模语料（超 10 万 chunks 仍需外置搜索引擎）。
- LogAgent 默认只检索知识库，不连接真实日志后端。
- CORS 默认不注册（仅同源）；跨源需求通过 `CORS_ALLOW_ORIGINS` 显式开启，`*`
  恢复旧的允许全部来源行为，仅建议本地调试使用。
- 控制面写操作有 Token 门禁：审批决定、诊断任务删除、Skill 重载要求
  `ADMIN_TOKEN`（`X-Admin-Token`）；知识库上传/删除要求 `KB_ADMIN_TOKEN`
  （`X-KB-Admin-Token`）；Alertmanager webhook 要求 `WEBHOOK_API_KEYS`
  中的密钥（`X-API-Key` 或 `Authorization: Bearer`）。配置留空时接口 403 锁定，
  `.env.example` 的令牌留空，部署时必须填入自己的随机值。
  同步 SSE 诊断、手动提交与聊天升级等用户功能端点仍无认证，公网部署需反向代理
  与网络层访问控制兜底。
- RAG 聊天的联网搜索是两层准入：命中 `RAG_CHAT_WEB_SEARCH_KEYWORDS`（管理员
  显式配置）放行；其余查询要求术语出现在历史诊断报告/会话摘要中（white-list
  by reference），未引用实体不出境。
- 限流在 Redis 故障时 fail-open，这是可用性优先的明确取舍，不等同于安全网关。
- 缺少用户认证、多租户隔离和细粒度数据授权（控制面 Token 是共享密钥，不是身份体系）。
- `requirements.txt` 使用范围依赖而非完整锁文件，部署复现性受上游发布影响。

这些限制应在具体需求出现时按风险逐项处理，不能通过一次大规模“整理”静默改写。

## 10. 分层规则

项目采用严格的 7 层单向依赖（零越层例外，由 `tests/test_layering.py` AST 守护测试永久锁死）。下层不能导入上层，跨层副作用必须通过端口或 Hook 完成。

```text
入口与组合根: app/main.py | app/worker.py | app/bootstrap.py
  L6 app/api/        (routes / schemas / middleware / security / rate_limit)
    -> L5 app/services/   (diagnosis / chat / ops)
      -> L4 app/workflows/  (diagnosis / fast / deep / transitions)
        -> L3 app/ai/         (llm / runtime / tools / mcp / skills / rag / wiki)
          -> L2 app/domain/     (incidents / evidence / audit / approvals / chat_memory)
            -> L1 app/infra/      (postgres / db_helpers / redis / milvus / queue / concurrency / rate_limiter / sync_signal / websearch)
              -> L0 app/core/       (config / logging / exceptions / ports / severity)
```

具体约束如下：

- `app/api/routes/` 只处理 HTTP、鉴权、参数校验、SSE/JSON 转换和异常映射；**所有路由（包括 `health.py` 与 `queue.py`）一律通过 `app/services/` 访问底层**，零越层例外。HTTP 中间件、限流、鉴权和 Pydantic DTO 统一收归 `app/api/`。
- `app/services/` 按 `diagnosis/`、`chat/`、`ops/` 三个业务域组织用例编排，不依赖 `app.api` 或 `fastapi`。
- `app/workflows/diagnosis/` 负责 Graph 选择、Deep 上下文加载、运行、事件映射（`event_mapper.py`）、受控后台 Wiki 沉淀（`wiki_hooks.py`）和完整审计落库（`audit_runner.py`）；不得反向导入 `app.services`，也不得直接写入 `chat_memory`。
- `app/workflows/fast/` 与 `app/workflows/deep/` 负责各自图拓扑、状态、专属 Prompt、节点和策略；节点只消费编排层注入的 State，不得直接读写数据库、Redis、Milvus 或 Wiki 文件。
- `app/ai/` 提供领域无关的 LLM、Runtime（`policy` / `execution_context` / `permissions` / `tool_filter` / `tool_executor` / `react_loop`）、Tools、MCP、Skills、RAG 与 Wiki 引擎，不得依赖 `domain`、`workflows`、`services` 或 `api`。
- `app/domain/` 按实体组织领域模型、纯规则与持久化仓储（`incidents`、`evidence`、`audit`、`approvals`、`chat_memory`）；只依赖 `app.core` 和 `app.infra`。
- `app/infra/` 封装底层 Postgres、共享非阻塞 Redis、Milvus、Redis Streams 队列、分布式并发槽、限流计数、版本号同步和联网搜索适配器；并发槽与限流计数复用 `app/infra/redis.py`，不得反向借用 `app/infra/queue.py`。
- `app/core/` 是最底层纯净底座，仅放配置、日志、异常、跨层端口（`ports.py`）和纯分级函数（`severity.py`），禁止导入任何上层 `app.*` 或 `fastapi`。
- `app/bootstrap.py` 是 `app/main.py` 与 `app/worker.py` 共享的组合根，统一负责日志初始化、配置校验、端口装配、基础设施启停与后台 Wiki 任务排空。
