# AI 编码 Agent 仓库指南

本文件是仓库级事实权威和当前运行地图的简体中文同步译文，适用于 Codex、Claude Code、
Kimi Code 等编码 Agent。英文 `AGENTS.md` 是操作权威，`CLAUDE.md` 为 Claude Code 导入
该文件。

## 1. 权威与工作契约

- 进入子树操作前先阅读本文件和距离更近的 `AGENTS.md`。局部指南可以补充子树专属命令和
  约束，但不能削弱根规则。
- 源码和可执行检查说明当前行为，已批准设计说明预期行为；发现漂移时必须报告，
  不能静默任选一个版本。
- 默认使用中文回复，除非用户要求其他语言。源码标识符、API 名称和测试名使用英文；
  注释与 Docstring 跟随所属文件的现有语言风格，中文用户界面文案属于当前产品行为。
- 编辑前阅读所属实现、契约、文档和相关检查；每次修改只服务一个已批准目标。
- 保护用户工作，不覆盖、回滚、删除、暂存或发布无关修改。
- 新功能、重构、删除、依赖或 Schema 变更、批量编辑、全局配置变化、新顶层目录或其他
  高影响修改前，先提交目标、用户或干系人、MVP、非目标、文件范围、验收标准和风险取舍，
  等待确认。
- 不在源码、命令参数、Fixture、日志、截图、清单或结果中暴露凭证和私有地址；外部写入
  或不可逆动作前确认范围。

## 2. 仓库画像

本仓库是个人维护、公开发布的多智能体 AIOps 诊断工作台参考实现，面向 OnCall / SRE
场景。系统接收用户故障描述或 Alertmanager 事件，选择 Skill 排障剧本，通过 RAG 和 MCP
工具收集证据，并输出可追溯的 Markdown 报告。

当前产品代际称为 **V3**。V3 增加后台任务链路、Redis Streams、Worker、Postgres 事实库、
fast/deep 双诊断模式、证据审计、审批结构、LLM Wiki、检索评测和并发测试。它是参考实现，
不等同于生产就绪承诺。

主要干系人是仓库所有者和维护者；次要干系人是运行演示的使用者，以及需要可复现项目事实的
贡献者。

### 保持运行地图最新

本指南说明仓库现在如何工作，不是变更日志、需求池，也不复制每个实现细节。代码改变顶层
结构、模块归属、服务拓扑、主要流程或入口、依赖方向、公共协议、兼容性或安全边界、标准命令
或验证要求时，必须在同一次修改中更新对应的根级或模块级指南。

内部重构或小 Bug 修复没有改变这些事实时，不更新本指南。面向用户的安装方式或行为变化应
更新 `README.md`。只有无法简洁放入本运行地图的长期细节才由 `docs/ARCHITECTURE.md` 承载，
并通过链接引用，避免重复。

### 已验证技术栈

- 容器与包元数据基线是 Python 3.12（见 `Dockerfile` 与 `pyproject.toml`，`>=3.12,<3.13`）。
- FastAPI 和 Uvicorn 提供 HTTP/SSE 应用。
- LangGraph 执行 fast 与 deep 诊断图。
- Milvus 保存向量，Redis 保存队列和运行态协调，Postgres 保存事件与诊断事实。
- MCP 服务提供系统、联网搜索、Windows 事件日志、网络和 Docker 工具。
- `open-webSearch-main/` 是采用 Apache-2.0 的第三方内嵌项目，拥有独立 Node.js 构建和文档。

## 3. 标准安装与命令

运行会加载 Compose 应用服务的命令前，先创建本地配置：

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

在 `.env` 中配置模型凭证和 Embedding Provider。模型名与 API Key 必须属于同一 Provider。
绝不能提交 `.env`。

只启动基础设施：

```bash
docker compose up -d
```

启动完整容器栈（API、三个 Worker、MCP 服务和基础设施）：

```bash
docker compose --profile app up -d --build
```

macOS/Linux 使用容器基础设施与本地 Python 进程：

```bash
bash scripts/run_all.sh
bash scripts/stop_all.sh
```

Windows PowerShell 也可以使用容器基础设施与本地 Python 进程：

```powershell
.\scripts\run_all.ps1
.\scripts\stop_all.ps1
```

该脚本启动 V3 基础设施、本地 MCP、API 和诊断 Worker。选定的本地 Python 环境必须已安装项目
依赖；完整容器化环境应使用 Compose 的 `app` Profile。PowerShell 停止脚本默认保留 Docker 数据卷；
传入 `-Infra` 才会额外执行 `docker compose down`。

知识库导入与评测：

```bash
python scripts/ingest_kb_corpus.py --dry-run
python scripts/ingest_kb_corpus.py --reset --batch 8
python benchmark/run_benchmark.py retrieval --k 3
python benchmark/run_benchmark.py ragas --limit 5
```

`ragas`、真实诊断、远程 Embedding 导入和部分健康检查可能调用付费或外部 Provider。
不要把它们当作普通静态质量门直接运行；先确认凭证、费用、数据范围和服务就绪状态。

## 4. 信息与目录归属

| 路径 | 主要职责 |
| --- | --- |
| `README.md` | 用户价值、前置条件、快速开始、使用入口和文档索引 |
| `docs/ARCHITECTURE.md` | 当前架构、运行边界、安全边界和已知限制 |
| `docs/DEEP_INVESTIGATION_DESIGN.md` | Deep 有界多轮自主调查的设计依据、受限探针契约、收敛策略与灰度说明 |
| `docs/CONCURRENCY_TEST_GUIDE.md` | 可复现的队列、限流和并发检查 |
| `docs/PRESSURE_TEST_REPORT.md` | 特定历史环境下的压测证据 |
| `app/main.py`、`app/worker.py`、`app/bootstrap.py` | HTTP API 入口（`uvicorn app.main:app`）、后台诊断 Worker 入口（`python -m app.worker`）以及共享组合根、配置校验与优雅收尾 |
| `app/core/` | L0 全局底座：模块化配置（`core/config/`）、日志、异常、跨层端口（`core/ports.py`）和告警分级口径（`core/severity.py`），无上行依赖 |
| `app/infra/` | L1 基础设施适配器：Postgres 连接池/Schema（`postgres.py`）、SQL 辅助底座（`db_helpers.py`）、共享 Redis（`redis.py`）、Milvus（`milvus.py`）、跨进程缓存版本同步（`sync_signal.py`）、Redis Streams 队列（`queue.py`）、分布式并发槽（`concurrency.py`）、限流计数（`rate_limiter.py`）和联网搜索（`websearch.py`） |
| `app/domain/` | L2 领域事实与仓储：按实体分为 `incidents/`（告警/事件组/任务/入队派发与补偿）、`evidence/`（任务级隔离证据）、`audit/`（AgentRun/ToolCall）、`approvals/` 和 `chat_memory/` |
| `app/ai/` | L3 领域无关的 AI 引擎：`llm/`（工厂/探活/解析/结构化输出）、`runtime/`（策略中枢、`ExecutionContext`、fail-closed 权限、`tool_filter`、`tool_executor`、`react_loop`、预算、错误和事件旁路）、`tools/`（元数据注册中心、MCP 优先/本地兜底加载器与本地/Prometheus 工具）、`mcp/`（客户端与权限/审计受控的 Lazy MCP）、`skills/`（Playbook 与注册表）、`rag/`（切分/Embedding/混合检索/重排/`query_transform`）和 `wiki/`（`paths`/文件锁/文本工具/存储） |
| `app/workflows/` | L4 诊断工作流：`transitions.py`、`diagnosis/`（`runner`/`event_mapper`/`wiki_hooks`/`deep_context`/`audit_runner`）、`fast/`（`build_fast_graph`/状态/Prompt/`replan_policy`/`reroute_policy`/报告合成/节点）和 `deep/`（`build_deep_graph`/状态/Prompt/`investigation`/`investigation_policy`/`nodes/investigation_controller`/专业 Agent 规格·执行体·工具·`probes`/归并/RCA/处置建议/报告渲染） |
| `app/services/` | L5 业务用例服务，按业务域分组：`diagnosis/`（`stream_service`/统一 `intake_service`/`incident_service`/`webhook_service`）、`chat/`（`chat_service`/`stream_runner`/`prompts`/`session_service`/`compaction`/`web_context`）和 `ops/`（`approval_service`/`queue_service`/`health_service`/`document_service`/`skill_service`/`wiki_service`/`eval_service`） |
| `app/api/` | L6 HTTP/SSE 接入层：`middleware.py`、`security.py`、`rate_limit.py`、`schemas/`（全部 HTTP DTO 契约）和 `routes/`（11 个路由模块，零越层例外） |
| `mcp_servers/` | 外部 MCP 进程边界（容器兼容 `system`/`websearch`/`network`；宿主机侧 `winlog`/`docker`） |
| `benchmark/` | 检索/RAG 评测数据集、运行器和生成报告 |
| `data/kb_corpus/` | 版本化公开 RAG 语料，不是运维文档 |
| `data/wiki/` | 运行时经验库，只提交约定文件 |
| `frontend/` | FastAPI 提供的静态 Web UI（`frontend/js/` 原生 ES Modules） |
| `open-webSearch-main/` | 第三方内嵌搜索服务，修改必须独立隔离 |

不要在 README、架构文档、Benchmark 和压测报告之间重复同一事实；应链接到信息所有者。

## 5. 架构与安全边界

详细运行和数据流见 `docs/ARCHITECTURE.md`。编辑代码时必须保留以下紧凑边界：

- API 负责接入和校验。高并发诊断应先持久化并入队，不能长期占用请求进程执行。
- `fast` 使用 Skill Router -> Planner -> Executor -> Replanner -> Report。
- `deep` 使用事件上下文 -> 证据计划 -> 隔离专业 Agent 扇出 -> 证据归并 -> RCA ->
  处置建议 -> 报告。
- `DEEP_INVESTIGATION_MAX_ROUNDS=1..3` 时，`investigation_controller` 在上下文准备后和每轮
  归并后复核，决定派发限定范围的只读检查或结束调查。默认 0 为单轮图。重试时按
  `investigation_id` 隔离证据引用，未判定或待验证的结论禁止自动写入 Wiki。
  见 `docs/DEEP_INVESTIGATION_DESIGN.md`；离线回放执行 `python -m unittest tests.test_deep_investigation`。
- 编排层在 deep 图启动前加载持久化任务/事件组事实和 Wiki 上下文；Agent 节点只消费
  注入状态，不直接查询存储。
- 专业 Agent 只返回压缩后的 Evidence，私有 LLM 中间对话不能写入共享图状态。
- Postgres 是 alerts、groups、tasks、agent runs、tool calls、evidence、approvals 和 reports
  的事实权威。Redis 负责临时队列和协调状态，不是持久事实库。
- 可观察状态和明确证据决定完成；模型文本本身不能证明工具、任务或处置已经成功。
- 工具执行必须保留 Skill、Permission、Guardrail、审批和审计边界。只读工具可由运行时
  策略补充；写入、通知和高风险工具需要明确授权。
- 控制面写操作有 Token 门禁：审批决定、诊断任务删除和 Skill 重载需要 `ADMIN_TOKEN`
  （`X-Admin-Token`）；Alertmanager webhook 需要 `WEBHOOK_API_KEYS` 中的密钥
  （`X-API-Key` 或 Bearer）。配置留空时接口 403 锁定；用户侧诊断与聊天端点有意保持
  无鉴权；`CORS_ALLOW_ORIGINS` 未设置时 CORS 不注册（仅同源）。
- `PERMISSION_MODE=bypass` 只允许开发使用，不能推荐给公开或生产部署。
- 可重试副作用必须具备幂等性，或明确的不确定结果恢复路径。队列 ACK、重试、Pending
  回收和 DLQ 必须保持可区分。"已落库但从未入队" 的 pending 任务由 Worker 侧补偿扫描
  重投（`app/domain/incidents/dispatcher.py`），并用原子入队占位防止重复投递。
- Provider 专属行为不能塞进 API 路由；入口、用例、编排、运行时和 Provider 边界应保持分离。
- 短期报告缓存等跨用例副作用由所属 Service 通过显式 Runner Hook 注入；编排层不直接写入
  这些存储。

## 6. 敏感区域

以下区域的修改需要聚焦证据，通常还需单独确认：

- `.env.example` 与 `app/core/config/`：Provider 选择、凭证、公共端点、并发和安全默认值。
- `app/ai/runtime/permissions.py`、`tool_filter.py`、`tool_executor.py`、`react_loop.py`、`app/api/security.py`
  和 `app/domain/approvals/repository.py`：对外安全与副作用边界。
- `mcp_servers/docker_server.py`：包含重启操作，不能把所有 Docker 工具视为只读。
- `app/infra/postgres.py`：Schema 与持久化兼容性。
- `app/infra/queue.py`、`concurrency.py`、`rate_limiter.py`、Worker 恢复（`app/worker.py`）和 DLQ：并发与重复执行风险。
- `data/wiki/`：可能包含运行时事件信息，必须继续保持忽略。
- Benchmark 与压测：可能创建任务、写事实库、调用 Provider 或产生费用。先用小输入，
  且只清理测试范围数据。
- `open-webSearch-main/`：第三方源码，采用独立许可证和工具链。

## 7. 验证要求

仓库已有 `pyproject.toml`、全仓 AST 分层守护和聚焦行为契约的 `unittest` 测试，但仍没有 CI Workflow。不能把
这些测试描述为 Provider、数据库、MCP、集成或端到端覆盖率。

安全基线检查：

```bash
python -m unittest discover -s tests -v
ruff check app mcp_servers benchmark scripts
python -m compileall -q app mcp_servers benchmark scripts
docker compose config --quiet
git diff --check
```

修改 Markdown 时还要检查本地链接、代码围栏、路径和命令，并确保历史测试结果仍明确标注为
特定环境证据。

仓库早于统一 Formatter 配置。全量执行 `ruff format` 或 `black` 会产生巨大无关 Diff；
没有单独批准的格式化任务和固定配置时，不得批量格式化。

当凭证和服务明确纳入范围时，可运行：

```bash
curl -fsS http://localhost:9900/api/v1/health/ready
python scripts/loadtest.py status
python benchmark/run_benchmark.py retrieval --k 3
```

必须准确说明实际验证范围。静态检查和 Mock 不能证明 Provider、数据库、网络、MCP 或端到端行为。

## 8. Git 与交付

- 实质工作从已同步的默认分支开始，并为实质性修改使用范围明确的分支。
- 只暂存已批准目标中的文件。最终检查 Diff 中的密钥、生成物、无关格式化、兼容性破坏和
  意外公共 API。
- 保持默认分支可运行；验证 Gate 或设计问题未收敛时优先使用 Draft PR。
- 没有明确批准和恢复计划时，不改写共享历史，不删除用户数据。

完成报告必须说明修改内容、文件、验证、发现、剩余风险和确有价值的可复用经验。完成必须来自
证据，不能只依赖文字或进程退出码。
