# Deep 自主调查：从一次取证到按证据补查

实现说明与设计依据，面向值班工程师与维护者。入口见[架构说明](ARCHITECTURE.md)；以下代码片段描述接口和控制逻辑，示例数据均为模拟值。

**同一条告警，第一轮观测不同，第二轮发出的查询就不同。** 默认关闭；推荐试点设 `DEEP_INVESTIGATION_MAX_ROUNDS=2`（首次调查 + 一次补查）。证据充分时提前结束；不充分时报告缺口。

### 当前支持范围

- Redis 按 `instance` 精确查询 `redis_memory_max_bytes` 和 `redis_memory_used_bytes`。一个指标只能命中一条序列，按 15 秒采样，允许的最大缺口 60 秒。单轮自主模式用一次联合查询；多轮可先查上限再补查。上限下降至少 10%、用量波动不超过 5%，或上限不变而用量增长超过 10%，且末值达到上限 90%，才可能判为有支持。阈值是本项目的保守规则，不是跨环境的概率校准。
- 容器需要明确的 `container` 标签或手动 `container=名称`。更新 Docker MCP 后，`docker_inspect` 的 `observation` 选项仅返回所需字段，`docker_logs` 可传绝对时间窗口。OOM 复核依赖 `container_memory_usage_bytes{name="容器名"}` 和正数内存限制，退出前用量需达到限制的 90%。容器已重启、上次退出记录丢失时可能无法核实。仅凭错误关键词不确认根因。
- 时窗为告警起始前 15 分钟到之后 5 分钟，不超过当前时刻；缺失起始时间时以调查开始时刻为准。本机 CPU、内存和磁盘为即时快照。其他问题可提出假设、查背景知识，但没有对应验证规则时不能判为有充分支持。
- [离线回放](../tests/test_deep_investigation.py)：`python -m unittest tests.test_deep_investigation`。使用真实工作流和模拟模型/数据，不能替代真实标签映射、MCP 与模型联调。

## 1. 先用一条告警验收

以 `RedisMemoryHigh` 为例，只解释“指定实例的内存使用率为什么升至 98%”。`H1`：可用内存上限下降；`H2`：实际用量增长。先核实分母，再按观测选择下一项检查。以目标实例在同一时窗的监控数据可用为前提。

| 首轮 MetricAgent：核对上限 | 下一步与理由 | 允许报告的结论 |
| --- | --- | --- |
| 上限从 16 GiB 降至 4 GiB | 查变更前后 `used_memory` 是否稳定，排除用量同时暴涨 | 若用量在约 3.92 GiB 稳定，支持 H1。不能推断是谁修改了配置 |
| 上限一直是 4 GiB | 查用量的增长趋势与时间，验证 H2 | 若用量从 2 GiB 增至 3.92 GiB，支持 H2；不能直接断言内存泄漏 |
| 首轮同时取得上限与用量的可靠对比 | 若已经能区分 H1/H2，立即结束 | 不为凑轮数重复查询 |
| 两者均变化，且贡献无法区分 | 若存在新的鉴别检查则补查，否则停止 | 并列假设，说明冲突和仍需核查的数据 |
| 只有 SOP、本机 CPU 或目标数据源未连接 | 找不到同一目标的替代检查时停止 | 证据不足，列出需要补齐的指标和时窗 |

首版以这个案例和一条容器故障为验收切片。对容器反复重启，若 `docker_inspect` 发现 OOM 标志，转查该容器内存限制与历史用量；若进程以非零状态退出且无 OOM 标志，转给 `InfraAgent` 查退出前容器日志。不能把“未取得 OOM 标志”当作“已排除 OOM”。缺少容器与服务的可靠映射时，不查猜测出来的目标。

**边界：** 沿用 `fast/deep`、SSE 和 Worker 入口；不增加新专家、外部数据源、自动修复、数据库表或持久化断点续跑。这里只解决跨专家、跨轮选择调查方向的问题。专家内部仍可独立调用工具；同一轮专家互不读取对话。

## 2. 只增加一个控制节点

```mermaid
flowchart TD
    A[IncidentManager] --> B[CorrelationContext]
    B --> C[InvestigationController：初始假设或本轮复核]
    C -->|有可执行检查| P[EvidencePlan：编译本轮任务]
    P --> M[MetricAgent]
    P --> L[LogAgent]
    P --> I[InfraAgent]
    P --> R[RunbookAgent]
    M --> E[EvidenceReducer：归并本轮事实]
    L --> E
    I --> E
    R --> E
    E --> C
    C -->|结论成立或必须停止| J[RCAJudge：终局校验]
    J --> K[RemediationPlanner]
    K --> T[Report]
```

`investigation_controller` 是唯一决定下一轮的节点。初次使用 `planner_model()` 生成最多三个可检验的解释；后续复用当前 RCA 的 `report_model()` 评估支持、反证与缺口。模型只提交提案，纯函数决定是否采纳。`rca_judge` 在新路径上负责最后一次确定性校验和兼容输出，不再调用第二个裁判模型，也不回流到调查循环。这样两轮最多有一次初始规划、两次复核，不含专家内部往返。

### 接线代码

在 [graph.py](../app/workflows/deep/graph.py) 中通过 `build_deep_graph(*, investigate=False)` 按模式连边；当 `investigate=True` 时注册 `investigation_controller`，不保留旧的 `evidence_reducer → rca_judge` 直连边。四条物理分支全部进入同一个汇合点，未命中的 guard 只返回跳过标记，不启动模型和工具。

```python
from langgraph.graph import START, END

# graph.py::build_deep_graph(investigate=True) 核心连边
workflow.add_edge(START, "incident_manager")
workflow.add_edge("incident_manager", "correlation_context")
workflow.add_edge("correlation_context", "investigation_controller")
workflow.add_conditional_edges(
    "investigation_controller",
    lambda s: "collect" if s["decision"] == "collect" and s["checks"] else "finish",
    {"collect": "evidence_plan", "finish": "rca_judge"},
)
for name, _, _ in SPECIALISTS:
    workflow.add_edge("evidence_plan", name)
workflow.add_edge([name for name, _, _ in SPECIALISTS], "evidence_reducer")
workflow.add_edge("evidence_reducer", "investigation_controller")
workflow.add_edge("rca_judge", "remediation_planner")
workflow.add_edge("remediation_planner", "report")
workflow.add_edge("report", END)
```

传入现有 `SPECIALISTS` 规格元组。每轮计为 `evidence_plan → 四路并行 → evidence_reducer → controller` 四个图步骤；前后固定六步。新路径给 `recursion_limit` 留出余量（`max(原上限, 8 + 4 * rounds)`）；业务上限由决策函数保证，不依靠图递归异常退出。

## 3. 控制器和专家交换什么

新增 `app/workflows/deep/investigation.py`。复用 [ainvoke_structured](../app/ai/llm/structured.py) 和 Pydantic；以下是模型可以提交的完整提案结构。首轮 `support/against` 为空，后续引用必须来自程序提供的证据目录。模型不能写入 `round_no`、权限、预算、工具名、工具参数或最终状态。

```python
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


HypothesisId = Literal["H1", "H2", "H3"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Hypothesis(Strict):
    id: HypothesisId
    claim: str = Field(min_length=1, max_length=160)
    falsifier: str = Field(min_length=1, max_length=160)
    support: list[str] = Field(default_factory=list, max_length=6)
    against: list[str] = Field(default_factory=list, max_length=6)


class CheckRequest(Strict):
    probe: str = Field(min_length=1, max_length=64)
    tests: list[HypothesisId] = Field(min_length=1, max_length=3)
    question: str = Field(min_length=1, max_length=180)
    basis: list[str] = Field(default_factory=list, max_length=4)


class Proposal(Strict):
    hypotheses: list[Hypothesis] = Field(max_length=3)
    checks: list[CheckRequest] = Field(max_length=4)
    preferred: HypothesisId | None = None
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    gaps: list[str] = Field(default_factory=list, max_length=4)
```

模型输入只包含原始症状、已锁定的目标和时间、可用检查目录、假设、压缩事实与缺口、已尝试检查、剩余轮数。`prompts.py` 给出嵌套 JSON 示例和字段约束（当前 `_schema_hint` 只列顶层）。要求先提最能排除其他解释的问题；缺数据不算反证；禁止输出思维过程。假设 ID 唯一，已用 ID 不得改写成另一个命题。复核返回完整快照；程序保留既有反证，新增假设只能用未占用的 ID。所有跨字段关系在 Python 中复核。

第二轮请求示例：

```json
{
  "probe": "redis.used_around_limit_change",
  "tests": ["H1", "H2"],
  "question": "上限下调前后，实际用量是否也明显增加？",
  "basis": ["ev_0"]
}
```

若上限保持不变，改选 `redis.used_growth` 检查整个告警窗口的用量趋势。`ev_0` 只是本例中上限观测的编号。`probe` 是注册过的调查问题，不是模型自由编写的查询。每个检查声明所属专家、依赖事实、适用目标、时窗生成规则、工具范围、结果校验器。首轮可用 `redis.limit_history`；没有检测到上限变化点，不能选择 `redis.used_around_limit_change`。

### 图状态与写入责任

扩展 [DeepDiagnosisState](../app/workflows/deep/state.py)，保留现有 `evidences` 与 `transition_history` 的增量累加语义。下列字段均按整值覆盖，不把模型对象、连接或可变预算实例塞进 State。

| 字段 | 唯一写入方 | 语义 |
| --- | --- | --- |
| `investigation_id, scope, limits, capabilities` | 图外 runner 初始化 | 本次执行 ID、服务/实例/时窗、限制、可用检查快照 |
| `hypotheses, checks, decision, stop_reason, verdict, gaps` | controller | 当前假设、已批准检查、`collect/finish` 和终止快照；结束时清空 `checks` |
| `round_no, evidence_plan, attempted` | evidence_plan | 从 0 起，实际派遣前加 1；记录已批准检查指纹及本轮按专家分组的任务 |
| `facts, outcomes, candidates` | evidence_reducer | 按 ref 索引的可用事实、每项检查的结果和兼容候选；每轮只处理本轮新增证据 |
| `rca, remediation, response` | 各终局节点分别写入 | 每次调查仅生成一次 |

专家只追加本次新产出的 `evidences` 和 `transition_history`，禁止回传 `state` 全量或覆盖共享字段。每轮每位专家最多一项任务；同一专家的其他问题由下一轮复核重选。`EvidencePlan` 分配 `check_id`，把 `question + tests + 被引用的事实摘要 + scope` 注入该专家的 `build_user_prompt`。禁止仅重复传 `state.input`，禁止共享专家私有对话。

## 4. 决策函数和停止规则

`investigation_policy.py` 只处理校验后的值，便于离线验证。`completed` 指已完成的取证轮次，控制器和单个专家的 ReAct 往返不计入。`verdict` 的三个值是“有现场证据支持”“尚待验证”“证据不足”，不代表人工确认。

```python
def decide(*, completed, limit, budget_stop, review_error, supported,
           has_lead, progress, fresh_checks):
    partial = "tentative" if has_lead else "inconclusive"
    if review_error:
        return "finish", partial, review_error
    if supported:
        return "finish", "supported", "evidence_sufficient"
    if budget_stop:
        return "finish", partial, "budget_exhausted"
    if completed >= limit:
        return "finish", partial, "round_limit"
    if completed >= 2 and not progress:
        return "finish", partial, "no_progress"
    if not fresh_checks:
        return "finish", partial, "no_viable_check"
    return "collect", None, None
```

### 调用顺序

1. 进入 controller 先查 `ExecutionContext.budget.exceeded_reason()` 和内部截止时间。已耗尽时跳过模型，用已校验的事实收尾；`supported` 仅允许来自本次校验成功的完整结论。最后一轮仍可在剩余预算内复核，禁止再派任务。外部取消原样传播。
2. 初始提案失败，可用现有关键词路由生成一次受限的常规检查（仍须通过能力和权限校验），不凭故障名猜根因；复核失败时 `review_error=review_unavailable/invalid_proposal`，不采用旧的第一候选兜底。显式 `confidence=0` 和空引用保留，不用 `or` 填默认分数。未提供分数时报告省略数值。
3. 校验假设、证据和检查请求，再调用 `decide`。`fresh_checks` 是已去重、已截断且可以执行的集合。无论模型如何建议，首轮最多 4 项，补查每轮最多 2 项。若首轮全部失败，仍允许一次不同来源的补查；从第二轮起，`progress` 要求新增有效观测或排除了一个解释，改写文字、复制旧结果、单纯提升自评分都不算进展。
4. `supported` 要求首选假设有可核验的同目标、同故障时窗的直接事实，且关键替代解释已通过区分性观测得到检验，无未解决的关键反证。首批已注册问题用领域规则检查，例如 Redis 上限下降且用量稳定；仅观察到高占用、只有知识库命中、只有高分或模型自述均不成立。没有验证规则的开放问题最多为 `tentative`。`has_lead` 要求至少一条合法的相关现场事实支持某个假设，否则为 `inconclusive`。

### 检查与证据契约

| 检查环节 | 执行约束 |
| --- | --- |
| 目标与时间 | [deep_context.py](../app/workflows/diagnosis/deep_context.py) 加载事实后，在图外冻结 `scope`。任务 payload 有 `service/instance/alert_id`，不保证有结构化起始时间；需要时通过领域仓储按本任务关联的告警读取 `starts_at`。手动输入无可靠目标则标记未知，允许匹配手册，不把执行机指标归给远端实例 |
| 去重与派遣 | 将 `probe` 解析为规范化的 `数据源 + 信号 + 目标 + 窗口 + 聚合方式 + 对比基准`，作为检查指纹。排除当前批次及已尝试的指纹；不使用自由文本或假设 ID 去重。依赖同一检查的假设共享结果。失败后切换来源须有不同检查。修复 [guard](../app/workflows/deep/nodes/specialist_dispatch.py) 的 `agents or 全员`：新模式下缺失或空列表一律不执行 |
| 能力 | 专家注册表 ∩ 实际加载工具 ∩ 现有权限策略 ∩ 检查要求。远端指标不可用时，按同一目标寻找其他只读数据源。`LogAgent` 目前只检索模板；`RunbookAgent` 检索 SOP；`docker_logs` 属于 `InfraAgent`。知识库、Wiki、事件组仅作背景 |
| 执行 | 专家沿用 `evaluate_tools_for_allowlist → run_parallel_agent → resolve_tool_permission → tool_executor`。用保留原工具名的受限适配器锁定查询模板与目标，执行前重新验参，禁止派生新目标。每项首版仅允许一次实际只读查询，重复调用用本项结果，不因 `max_parallel` 而放宽总量。拒绝、超时、空值、无调用均记为缺口 |
| 取证 | 用工具适配层的结构化结果验证 `status/target/window/observations`，保留裁剪与审计。`status=ok` 的调用事件、`ToolMessage` 数量、模型摘要均不能单独证明取证成功。[Prometheus 工具](../app/ai/tools/prometheus.py) 已抽出可绑定绝对时窗的内部只读查询 `query_range_data()`，先收集结构化事实再格式化，同时保留旧工具调用签名和原有权限通道；`kb.pattern / kb.sop` 直接复用 `build_context()` 返回的 Top-3 结构化 `hits_meta`（来源、章节、分数、匹配片段与 `parent_id`），在 `observation.hits` 保存完整命中、在 `outcomes` 按预算透传精简命中、在 240 字报告摘要内保留多篇标题，且维持 `kind="context"` 不进入 `facts` |
| 引用 | 支持与反证只能指向本次已登记且有效的现场事实，二者互斥。失败仅进 `gap_refs`，知识只进 `context_refs`。同一查询的多份摘要不得算多份独立证据。越界、跨调查、引用 RCA 自身或无对应观测的引用均剔除并记录原因，重新计算结论。禁止把证据类型权重解释为概率 |

## 5. 让报告与审计对得上

**标识。** Worker 重试可能复用 `AgentRun`，所以每次进入 `run_diagnosis_graph` 新建 `investigation_id`。关联上下文先占用引用；之后 `evidence_plan` 按 `SPECIALIST_NAMES` 稳定顺序为本轮任务预分配 `ev_N`（每项一条，含失败）。专家在 `metadata` 返回 `investigation_id, round_no, check_id, ref, probe, kind`。报告和 reducer 共用 `metadata.ref`，旧记录才回退到列表下标。禁止将并发返回顺序、SSE 顺序或数据库 ID 当作 `ev_N`。事实表以 `(investigation_id, ref)` 查回本次来源；保留已有数据库主键。

**事件。** [event_mapper.py](../app/workflows/diagnosis/event_mapper.py) 保持 `{type, stage, message, data}`：

- 每轮 `evidence_plan` 输出轮次、任务 ID、专家和问题；`evidence` 只发新增项，补齐当前未单独映射的 `correlation_context` 摘要，过滤原始 Wiki 与私有消息。每轮 `candidates` 带轮次和累计事实索引。
- 新增 `investigation_review`（初始及每轮各一次），包含假设短句、支持/反证引用、缺口、`decision`、`stop_reason`。不输出推理草稿、原始查询或完整日志。`rca`、`remediation`、`report` 只在终局各发一次。
- [audit_runner.py](../app/workflows/diagnosis/audit_runner.py) 把计划与复核记入现有 Evidence，`source=rca`、`type=investigation_plan/investigation_review`，保留完整轮次关联；事件中心按 `type` 过滤过程记录，不能把所有 `source=rca` 都显示成最终根因。工具事件带同一 `check_id`。手动 SSE 不强建任务。履约事实走节点更新；不靠可能丢弃的 token 旁路恢复证据。
- `rca` 兼容原有字段，新增 `verdict, stop_reason, counter_evidence_ids, gap_refs, rounds`。未达到 `supported` 时，报告只给假设与只读下一步，跳过写操作模板，`runner` 禁止将其自动合入 Wiki。`supported` 也不等于已恢复或已授权执行。证据不足仍可成功生成报告，取消、运行异常和 Worker 超时按现有失败语义处理。

**预算。** 整张图共享已有 `ExecutionContext`。给 `ainvoke_structured` 增加可选用量回调，在收到响应后、解析前计费一次并发 `usage`，专家已有计数不再重复；`stats` 用同一计数器的快照校对，不再与明细相加。预算为 0 时按现有语义表示不限；仍有轮次、每轮检查数量、每项查询数和专家迭代上限。用量缺失显式标记，若启用 token 上限却取不到用量，则禁止继续补查。并发在途请求可能超过 token 阈值，不能保证精确封顶。建议内部调查时限 90 秒，取它和已有非零时限、Worker 剩余时间的最小值并预留收尾时间；每次调用绑定剩余时间，耗尽后只做本地收尾。外层 Worker 超时仍由原重试机制负责。

## 6. 实现阶段与验收清单

以下四个阶段均已落地并配套离线回放测试；下表中的 `deep/` 和 `diagnosis/` 均相对 `app/workflows/`。

| 阶段 | 已落地代码范围 | 验收与回归要点 |
| --- | --- | --- |
| 1. 锁定可信度 | `deep/nodes/{evidence_reducer,rca_judge,remediation_planner}.py`、`deep/report_renderer.py`、`diagnosis/runner.py`、[行为契约](../tests/test_behavior_contracts.py) | 模拟空引用、`0`、`ev_999`、取证超时、错误目标；失败证据不再进入支持列表，但仍在报告可见；单轮图同样保留此修复 |
| 2. 自主调查循环 | `deep/{investigation,investigation_policy}.py`、`deep/nodes/investigation_controller.py`、`deep/specialists/probes.py`、`graph.py`、`state.py`、`prompts.py`、`nodes/{evidence_plan,specialist_dispatch}.py`、`specialists/{runner,spec}.py` | `tests/test_deep_investigation.py` 注入脚本化模型与只读工具跑真实图：相同输入、不同首轮观测产生不同二轮计划；重复任务、空计划、无可用能力、非法提案、无进展能正确停止；专家乱序时各轮只归并一次 |
| 3. 接通真实边界 | `diagnosis/{deep_context,runner,event_mapper,audit_runner}.py`、`workflows/transitions.py`、`app/ai/{llm/structured,runtime/execution_context,runtime/react_loop,runtime/stream_sink,tools/prometheus}.py`、`app/domain/incidents/_task_store.py`、`mcp_servers/docker_server.py`、`frontend/js/{aiops,incidents}.js` | SSE 和 Worker 的终局一致；覆盖预算用尽、取消、审计引用、重试隔离、无重复计费；真实环境另验时窗与标签映射，未覆盖的能力标明缺失 |
| 4. 灰度开关与文档 | `app/core/config/agent.py`、`.env.example`、README、架构说明与双语仓库指南 | 已新增 `DEEP_INVESTIGATION_MAX_ROUNDS`：`0` 默认走修正后单轮图，`1–3` 启用自主调查图，试点建议设 `2`；入口按模式分开缓存编译结果，API 与 Worker 同步配置并重启，回退设 `0` 且不影响 `fast` |

首轮的成功标准是**用更少的无效检查区分不同原因**。按场景记录首条有效证据耗时、重复查询数、每轮新增事实、无效引用、错误定因、总 Token 与耗时。先比较相同快照下单轮与双轮表现；无法获得有效观测时正确停止也算通过。脚本化模型只能验证控制逻辑，不能证明真实模型诊断准确率。

## 7. 本地联调与端到端演示案例

在未部署真实 Prometheus 集群的本地开发环境中，可直接通过 [tests/mock_prom.py](../tests/mock_prom.py) 与临时容器端到端验证 Deep 自主调查、假设证伪、事件中心时间线以及 `supported` 结论自动沉淀进 LLM Wiki（经验库）的完整闭环。

### 案例 1：Redis 内存上限骤降 / 用量增长（两轮调查 → `supported` → 自动入经验库）

1. **启动模拟 Prometheus**（默认端口 `19090`，默认目标 `redis-demo:6379`）：

   ```powershell
   # 场景 A（默认）：验证 H1（内存上限从 1GiB 骤降到 512MiB，实际用量稳定）
   python tests/mock_prom.py

   # 场景 B（可选）：验证 H2（上限恒定 512MiB，实际用量线性增长）
   python tests/mock_prom.py --scenario used_growth
   ```

2. **配置 `.env` 并重启服务**：

   ```env
   DEEP_INVESTIGATION_MAX_ROUNDS=2
   PROMETHEUS_URL=http://127.0.0.1:19090
   ```

   执行 `.\scripts\stop_all.ps1` 与 `.\scripts\run_all.ps1`（macOS/Linux 用 `bash scripts/stop_all.sh` 与 `bash scripts/run_all.sh`）。

3. **发起 Deep 诊断**：在 Web UI 选择「**深度**」（选「**排队**」可在事件中心查看完整多轮时间线），输入：

   ```text
   instance=redis-demo:6379 redis 内存使用率在 10 分钟内从 46% 飙升到 93%，怀疑是内存上限被调低或业务写入增长导致，请定位根因
   ```

4. **预期行为**：
   - 自动建立种子假设 `H1`（内存上限下调）与 `H2`（实际用量增长）；
   - `limit_drop` 场景下，第 1 轮调用 `redis.limit_history` 发现 `redis_memory_max_bytes` 骤降并锁定 `drop_at`，第 2 轮自动按 `drop_at ± 5 分钟` 追查 `redis.used_around_limit_change` 证实实际用量平稳（支持 `H1`、反证 `H2`）；
   - 终局通过 [investigation_policy.py](../app/workflows/deep/investigation_policy.py) 强因果核验，输出 **`现场证据支持`（`verdict=supported`）** 与含人工确认提示的 Redis 处置建议；
   - 诊断完成后约 5–15 秒，后台 `wiki_hooks` 自动将本次结论沉淀进 LLM Wiki，可在 Web UI 顶部「**经验库**」刷新查看新增页面与日志。
   - 测试完成后关闭 `tests/mock_prom.py`，并将 `.env` 中的 `PROMETHEUS_URL` 注释或恢复为真实地址。

### 案例 2：容器异常退出两轮追查（`container.inspect` → `container.logs` + 事件中心时间线）

1. 在宿主机创建一个一次性退出测试容器：

   ```bash
   docker run --name test-crash-demo alpine sh -c "echo 'FATAL: simulated crash timeout error'; exit 1"
   ```

2. 在 Web UI 选择「**深度 + 排队**」，输入：

   ```text
   container=test-crash-demo 容器异常退出，请排查退出原因和退出前日志
   ```

3. **预期行为**：
   - 第 1 轮调用 `container.inspect` 确认 `exit_code=1` 且 `OOMKilled=False`（排除 `H1` OOM 假设）；
   - 第 2 轮自动解锁并调用 `container.logs` 抓取退出窗口内的 `fatal / error / timeout` 日志（支持 `H2` 进程异常退出）；
   - 前往「**事件中心**」点击该任务，可完整回看「本次调查时间线」、证据链与工具调用记录；因非 OOM 且未接容器内存指标，结论最高为 `tentative`（待验证假设），按安全边界跳过写操作模板且不自动入 Wiki。
   - 测试完成后清理临时容器：`docker rm test-crash-demo`。

### 案例 3：缺数据源与本机排查（防幻觉收口边界）

- **远端目标无监控接入**：未配置 `PROMETHEUS_URL` 时输入 `instance=10.0.0.12:6379 redis 内存飙升到 95%`，系统不会拿本机指标冒充远端实例，直接给出 `证据不足`、取证缺口与只读核查步骤。
- **本机资源排查**：输入 `我的电脑内存占用居高不下，系统明显卡顿`，触发 `host.resources` 与 `host.disk` 实测；可反证排除磁盘满，但在缺少进程级排行探针区分具体进程时，系统诚实列出缺口并收敛为 `inconclusive` / `tentative`，不编造根因也不自动入 Wiki。
