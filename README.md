# Multi-Agent AIOps Platform

![Python](https://img.shields.io/badge/Python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-green)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-orange)
![Milvus](https://img.shields.io/badge/Milvus-2.4-purple)
![MCP](https://img.shields.io/badge/MCP-Tools-black)

> - 基础的 **Agent Workflow**：理解任务如何规划、执行、重新规划并生成结果。
> - 基础的 **RAG**：理解知识如何导入、检索、融合并作为上下文提供给模型。
> - 简单的 **Skills 用法与路由选择**：根据任务选择合适的 Skill，并使用对应的 Playbook 和工具。
> - **Skills 渐进式披露**：路由阶段只提供各 Skill 的名称和用途，命中后再加入完整 Playbook
>   和工具约束，减少无关上下文。
> - 多 Agent 协作、工具调用、证据汇总与诊断报告生成的基本流程。
>

---

面向 OnCall / SRE 场景的多智能体诊断工作台。系统把用户故障描述或 Alertmanager 告警转换为
结构化任务，选择对应 Skill，通过 RAG 与 MCP 工具收集证据，并输出可追溯的 Markdown 报告。

在原有单次诊断链路上增加了 `fast / deep` 双模式、Redis Streams 队列、后台 Worker、
Postgres 事实库、事件中心、权限与审批结构、LLM Wiki、RAG 评测和并发压测。


## 核心能力

| 能力 | 当前实现 |
| --- | --- |
| Skill-first 诊断 | 先选择主机资源、网络、容器或通用 OnCall Playbook，再收窄工具范围 |
| fast / deep 双模式 | fast 走 Plan-Execute-Replan；deep 走隔离专业 Agent 的证据图 |
| 后台任务链路 | API 快速落库和入队，多个 Worker 通过 Redis Streams 后台消费 |
| 事实与证据审计 | Postgres 保存事件、任务、AgentRun、ToolCall、Evidence、Approval 和 Report |
| RAG 检索 | Parent-Child 切分、Milvus 向量召回、BM25、RRF 融合和可选 Rerank |
| MCP 工具 | 系统、联网搜索、Windows 日志、网络和 Docker 工具独立运行 |
| 权限边界 | PermissionMode、ToolMeta、Guardrail 和人工审批共同约束副作用 |
| 可量化验证 | 检索/RAG 评测集、并发测试脚本和历史压测报告 |

## 架构概览

```mermaid
flowchart TD
    User["用户 / Alertmanager"] --> API["FastAPI API"]
    API --> Sync["同步 SSE"]
    API --> Facts[("Postgres")]
    API --> Queue[("Redis Streams")]
    Queue --> Workers["Background Workers"]
    Sync --> Runner["Diagnosis Runner"]
    Workers --> Runner
    Runner --> Fast["fast graph"]
    Runner --> Deep["deep graph"]
    Fast --> RAG["Milvus RAG"]
    Deep --> RAG
    Fast --> Tools["MCP / local tools"]
    Deep --> Tools
    Runner --> Evidence["Evidence / Report / Wiki"]
```

| 模式 | 流程 | 适合场景 |
| --- | --- | --- |
| `fast` | Skill Router → Planner → Executor → Replanner → Report | 快速排查、单类故障、即时 SSE |
| `deep` | Context → Evidence Plan → 专业 Agent 并行取证 → RCA → Report | 复杂事件、多类证据交叉验证 |

deep 当前包含 MetricAgent、LogAgent、InfraAgent 和 RunbookAgent。Agent 之间不共享中间推理，
只把压缩后的 Evidence 写回公共状态。完整实现和已知限制见[系统架构](docs/ARCHITECTURE.md)。

### 开启 Deep 自主调查

在 `.env` 中设置 `DEEP_INVESTIGATION_MAX_ROUNDS=2`，重启 API 和全部 Worker；使用容器时重建应用服务。
默认 `0` 保留单轮图，`1–3` 是含首轮的总轮数。仍需启用 `DEEP_DIAGNOSIS_ENABLED`。
选「深度」，输入 `Redis 内存使用率 98% instance=cache-a:6379`（替换为真实 Prometheus 标签）或
`容器反复退出 container=orders`（替换为 Docker 容器名）。使用更新后的 Docker MCP 才能读取退出观测。

实时页面与事件中心展示假设、补查、反证和停止原因。未知目标只查背景知识，明确请求本机时可读采集机资源。
支持的现场规则、数据要求与局限见[调查设计与实现说明](docs/DEEP_INVESTIGATION_DESIGN.md)；
本地未部署 Prometheus 时，可用 `python tests/mock_prom.py` 配合端到端案例（Redis 两轮调查 → `supported` → 自动沉淀进经验库，以及容器两轮追查）直接体验，详见[本地联调与端到端演示案例](docs/DEEP_INVESTIGATION_DESIGN.md#7-本地联调与端到端演示案例)。
调查仅做只读取证。报告标为「待验证」或「证据不足」时只建议核查，不自动沉淀进 Wiki。

## 快速开始

### 1. 前置条件

- Docker 与 Docker Compose
- Python 3.12（与 `Dockerfile` 保持一致）
- 一个可用的 Chat Model Provider，例如 DeepSeek 或 DashScope
- 一个可用的 Embedding Provider：默认示例使用 Ollama + `bge-m3`，也可以改用 DashScope

### 2. 获取代码与安装依赖

```bash
git clone https://github.com/InkDeying/Multi-Agent-AIOps-Platform.git
cd Multi-Agent-AIOps-Platform

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Windows PowerShell 激活虚拟环境：

```powershell
.\.venv\Scripts\Activate.ps1
```

### 3. 配置 Provider

编辑 `.env`，至少完成以下配置：

- Chat Model 名称与 API Key 使用同一个 Provider。
- 使用本地 Embedding 时，先运行 `ollama pull bge-m3`。
- 使用 DashScope Embedding 时，将 `EMBEDDING_PROVIDER` 改为 `dashscope` 并配置
  `DASHSCOPE_API_KEY`。
- 将 `KB_ADMIN_TOKEN` 改成仅自己知道的值。
- 设置 `ADMIN_TOKEN`（审批决定、事件删除、Skill 重载等控制面写操作的门禁）和
  `WEBHOOK_API_KEYS`（Alertmanager webhook 密钥，逗号分隔）。两者留空时对应接口
  返回 403 锁定；演示审批 inbox 或 webhook 告警前需先配置。
- 需要跨源访问时设置 `CORS_ALLOW_ORIGINS`（逗号分隔；`*` 恢复旧的允许全部来源；
  留空为仅同源）。

项目会根据模型名称选择 Chat Provider：以 `deepseek` 开头的模型使用 `DEEPSEEK_API_KEY`，
其他示例模型使用 DashScope 配置。不要把真实 Key 提交到 Git。

### 4. 启动基础设施

```bash
docker compose up -d
docker compose ps
```

这会启动 Milvus、Redis、Postgres、Attu 和 open-webSearch，以及 Milvus 依赖的 etcd 与 MinIO。

### 5. 导入知识库

先检查待导入内容，再执行重建：

```bash
python scripts/ingest_kb_corpus.py --dry-run
python scripts/ingest_kb_corpus.py --reset --batch 8
```

默认公开语料包含 954 条 Prometheus 告警文档、通用/Redis/MySQL OnCall SOP 和评测 Runbook。

### 6. 启动应用

推荐使用完整容器栈：

```bash
docker compose --profile app up -d --build
docker compose --profile app logs -f api worker-1
```

macOS / Linux 也可以使用容器基础设施加本地 Python 进程：

```bash
bash scripts/run_all.sh
```

Windows 也可以使用容器基础设施加本地 Python 进程：

```powershell
.\scripts\run_all.ps1
```

该脚本启动 Redis、Postgres、Milvus 和 open-webSearch 容器，并在本机启动 MCP、API 和
3 个后台 Worker。可用 `-Workers 5` 调整 Worker 数量，或用 `-SkipInfra` / `-SkipMcp`
复用已运行服务。停止本地进程使用：

```powershell
.\scripts\stop_all.ps1
```

追加 `-Infra` 才会同时执行 `docker compose down`；默认不会删除 Docker 数据卷。

停止服务：

```bash
docker compose --profile app down
```

使用本地脚本启动时：

```bash
bash scripts/stop_all.sh --infra
```

### 7. 检查就绪状态

```bash
curl -fsS http://localhost:9900/api/v1/health/ready
```

## 访问入口

| 页面或接口 | 地址 |
| --- | --- |
| Web UI | <http://localhost:9900> |
| Swagger | <http://localhost:9900/docs> |
| ReDoc | <http://localhost:9900/redoc> |
| 健康检查 | <http://localhost:9900/api/v1/health> |
| 就绪检查 | <http://localhost:9900/api/v1/health/ready> |
| 队列状态 | <http://localhost:9900/api/v1/queue/status> |
| Attu Milvus UI | <http://localhost:8000> |

Web UI 从左侧菜单切换诊断工作台、事件中心、RAG 聊天、知识库和经验库。点击顶栏左侧按钮可收起菜单，窄屏下用同一按钮打开导航。界面样式和图标随应用提供，无需单独构建前端。

诊断工作台可填写故障描述或选择示例场景，在输入框按 `Ctrl + Enter`（macOS 为 `⌘ + Enter`）开始诊断。实时模式下可切换查看输出、工具调用和报告；排队模式下「停止跟踪」只结束页面轮询，后台任务仍可在事件中心查看。

## 使用示例

本机资源诊断：

```text
我电脑很卡，帮我检查 CPU、内存、磁盘和高占用进程。
```

复杂告警诊断（Deep 自主调查，配合 `PROMETHEUS_URL` 或 `python tests/mock_prom.py`）：

```text
instance=redis-demo:6379 redis 内存使用率在 10 分钟内从 46% 飙升到 93%，怀疑是内存上限被调低或业务写入增长导致，请定位根因
```

更多 Deep 模式演示案例（Redis 上限骤降/用量增长、容器异常退出两轮追查与防幻觉边界）见[Deep 自主调查本地联调案例](docs/DEEP_INVESTIGATION_DESIGN.md#7-本地联调与端到端演示案例)。

模拟 Alertmanager Webhook：

```bash
python scripts/mock_alert.py --scenario redis --api-key your-webhook-key
python scripts/mock_alert.py --list-history
```

`--api-key` 默认取环境变量 `WEBHOOK_API_KEYS` 的第一个值，须与服务端配置一致。

压测命令可能创建真实任务或调用 LLM。先阅读[并发测试指南](docs/CONCURRENCY_TEST_GUIDE.md)，
并从较小的 `--n` 开始。

## 主要 API

| 功能 | 方法 | 路径 |
| --- | --- | --- |
| 同步 SSE 诊断 | POST | `/api/v1/aiops/diagnose` |
| 后台诊断提交 | POST | `/api/v1/aiops/diagnose/submit` |
| Alertmanager Webhook | POST | `/api/v1/webhook/alertmanager` |
| 队列与 Worker 状态 | GET | `/api/v1/queue/status` |
| 诊断任务列表 | GET | `/api/v1/incidents/tasks` |
| RAG Chat | POST | `/api/v1/chat/stream` |
| Skill 列表 | GET | `/api/v1/skills` |
| 上传知识文档 | POST | `/api/v1/documents/upload` |
| 就绪检查 | GET | `/api/v1/health/ready` |

知识库上传和删除需要请求头：

```http
X-KB-Admin-Token: your-admin-token
```

控制面写操作（审批决定、诊断任务删除、Skill 重载）和 webhook 另有独立门禁：

```http
X-Admin-Token: your-admin-token          # 审批决定 / 任务删除 / Skill 重载
X-API-Key: your-webhook-key              # webhook (或 Authorization: Bearer)
```

对应配置项分别为 `ADMIN_TOKEN` 与 `WEBHOOK_API_KEYS`，留空时接口以 403 锁定。

完整请求结构以运行中的 OpenAPI 文档为准。

## 项目结构

```text
.
├── app/
│   ├── main.py              # FastAPI HTTP/SSE 入口 (uvicorn app.main:app)
│   ├── worker.py            # 后台诊断 Worker 入口 (python -m app.worker)
│   ├── bootstrap.py         # API / Worker 共享组合根与生命周期管理
│   ├── core/                # L0 底座: config / logging / exceptions / ports / severity
│   ├── infra/               # L1 设施: postgres / redis / milvus / queue / concurrency / rate_limiter / sync_signal / websearch
│   ├── domain/              # L2 领域事实与仓储: incidents / evidence / audit / approvals / chat_memory
│   ├── ai/                  # L3 通用 AI 引擎: llm / runtime / tools / mcp / skills / rag / wiki
│   ├── workflows/           # L4 诊断工作流: diagnosis (编排与审计) / fast / deep / transitions
│   ├── services/            # L5 业务用例服务: diagnosis / chat / ops
│   └── api/                 # L6 HTTP 接入层: middleware / security / rate_limit / schemas / routes
├── benchmark/               # 检索与 RAG 评测
├── data/kb_corpus/          # 公开 RAG 语料
├── docs/                    # 架构、Deep 自主调查设计、并发验证、压测和 SOP
├── frontend/                # Web UI (frontend/js/ 原生 ES Modules)
├── mcp_servers/             # MCP 工具服务 (容器兼容 + 宿主机侧)
├── open-webSearch-main/     # 第三方本地搜索服务
├── scripts/                 # 启动、导入、告警模拟与压测脚本
└── tests/                   # 离线单元测试、分层守护与 mock_prom.py 联调桩
```

## 文档导航

- [系统架构与已知限制](docs/ARCHITECTURE.md)
- [Deep 自主调查设计与实现](docs/DEEP_INVESTIGATION_DESIGN.md)
- [Skill 层与扩展方式](app/ai/skills/README.md)
- [Benchmark 使用说明](benchmark/README.md)
- [并发与队列测试指南](docs/CONCURRENCY_TEST_GUIDE.md)
- [历史压测报告](docs/PRESSURE_TEST_REPORT.md)
- [Redis On-Call SOP](docs/sop/redis_oncall_sop.md)
- [MySQL On-Call SOP](docs/sop/mysql_oncall_sop.md)
- [通用告警处理手册](docs/sop/common_alerts.md)
- [AI 编码 Agent 仓库规则](AGENTS.zh-CN.md)

历史压测数据只代表报告记录的机器、配置和时间点，不是其他部署环境的性能保证。

## 数据、安全与费用

- 不提交 `.env`、API Key、真实私有端点、数据库卷、日志或运行时 Wiki。
- MCP system/network/docker 工具可能读取宿主机或网络信息；只在授权环境中运行。
- Docker MCP 包含受控重启能力，高风险工具默认阻断，不应使用 `PERMISSION_MODE=bypass`
  暴露到公网。
- `ragas`、真实诊断、远程 Embedding、Rerank 和联网搜索可能产生费用或发送数据到外部服务。
- 控制面写操作由 Token 门禁保护：审批决定、诊断任务删除、Skill 重载需要
  `ADMIN_TOKEN`（`X-Admin-Token` 请求头）；Alertmanager webhook 需要
  `WEBHOOK_API_KEYS` 中的密钥（`X-API-Key` 或 `Authorization: Bearer`）。任一配置
  留空时对应接口返回 403 锁定，不做静默放行。
- CORS 默认不注册（仅同源可访问）；需要跨源时用 `CORS_ALLOW_ORIGINS` 显式指定，
  `*` 恢复旧的允许全部来源行为。公网部署仍应放在反向代理之后并叠加网络层访问控制。
- `docker-compose.yml` 的所有宿主机端口默认只绑定 `127.0.0.1`（含 Postgres/Redis/
  Milvus/Attu/MinIO/MCP 服务），局域网默认不可达；容器之间仍走内部网络互通。
  需要从其他机器访问时自行改为 `0.0.0.0` 并配好防火墙与认证。
- RAG 聊天联网搜索为两层准入：命中 `RAG_CHAT_WEB_SEARCH_KEYWORDS` 配置词放行；
  其余查询要求术语出现在历史诊断报告中，未引用的内部实体不会外发。
- network MCP 对目标主机做"解析后复判"：域名解析到内网/回环/链路本地/保留地址
  （含 IPv6 与十六进制/整数编码形式）一律拒绝，且不跟随 HTTP 重定向。

## 版本说明

项目架构的第三代演进：从同步演示链路升级为带后台队列、事实审计和双诊断图的工作台。
运行时 API 版本仍由 `.env` 中的 `APP_VERSION` 独立配置。

## License 与来源

本项目代码以 [MIT License](LICENSE) 发布。

仓库包含或参考以下第三方资产，其许可证分别生效：

- [Aas-ee/open-webSearch](https://github.com/Aas-ee/open-webSearch)：本地联网搜索服务，仓库副本位于
  `open-webSearch-main/`，采用 Apache License 2.0。
- [samber/awesome-prometheus-alerts](https://github.com/samber/awesome-prometheus-alerts)：
  Prometheus 告警语料来源，原始项目标注为 CC BY 4.0。

具体权利与义务以各项目的官方许可证原文为准。
