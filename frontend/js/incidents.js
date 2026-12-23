import { API, clearAdminTokenOnError, getAdminToken } from "./config.js";
import { escapeHtml, formatDuration, renderMarkdown, setText, timeAgo } from "./utils.js";

// ============================================================
// Incident 工作台
// ============================================================
// 设计思路:
//   - 列表 + 详情两栏, 共享 incidents.items 缓存
//   - 自动 5s 拉新; 当前选中任务还在 pending/running 时, 同步刷新详情
//   - 详情面板组装: 概览 KV → 触发输入 → 错误 → 报告 markdown → 本次调查时间线 → 证据链 (按 source 分组) → Agent Runs → Tool Calls
//   - 后端 API: 见 app/api/routes/incidents.py (tasks / tasks/{id} / .../evidence / .../agent-runs / .../tool-calls)
//   - 后端不可用时 (Postgres 未就绪等) 优雅降级, 不打断其他 Tab.

export const incidents = {
    items: [],
    selectedId: null,
    selectedIds: new Set(),
    filterStatus: "all",
    search: "",
    auto: true,
    timer: null,
    inflightList: false,
    inflightDetail: false,
    inflightQueue: false,
    bulkDeleting: false,
};

export function incOnTabEnter() {
    loadIncidents();
    loadQueueStatus();
    incScheduleAutoRefresh();
}

export function incOnTabLeave() {
    if (incidents.timer) {
        clearInterval(incidents.timer);
        incidents.timer = null;
    }
}

async function loadQueueStatus() {
    const card = document.getElementById("inc-queue-card");
    if (!card || incidents.inflightQueue) return;
    incidents.inflightQueue = true;
    try {
        const r = await fetch(`${API}/queue/status`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = await r.json();
        if (!data.configured) {
            card.classList.add("hidden");
            return;
        }
        card.classList.remove("hidden");
        setText("inc-q-depth", data.depth != null ? String(data.depth) : "—");
        setText("inc-q-pending", data.pending != null ? String(data.pending) : "—");
        setText("inc-q-workers", data.alive_workers != null ? `${data.alive_workers}/${(data.workers || []).length}` : `${(data.workers || []).length}`);
        setText("inc-q-dlq", data.dlq_depth != null ? String(data.dlq_depth) : "—");
        // 并发槽占用 (分布式限流): 手动 / Worker
        const slots = data.slots || {};
        const fmtSlot = (s) => (s && s.used != null) ? `${s.used}/${s.limit}` : "—";
        setText("inc-q-slot-manual", fmtSlot(slots.manual_diagnosis));
        setText("inc-q-slot-worker", fmtSlot(slots.worker_diagnosis));
        // 优先级队列各级深度 (步骤4): critical/high/normal/low
        let levelStr = "";
        if (data.priority_enabled && data.depth_by_level) {
            const lv = data.depth_by_level;
            const order = ["critical", "high", "normal", "low"];
            levelStr = " · " + order.filter((k) => lv[k] != null).map((k) => `${k[0].toUpperCase()}:${lv[k]}`).join(" ");
        }
        setText("inc-q-stream", `group=${data.consumer_group || "?"}${levelStr}`);
        const warnEl = document.getElementById("inc-q-warnings");
        if (warnEl) {
            const warns = data.warnings || [];
            warnEl.textContent = warns.length ? `⚠ ${warns.join(" · ")}` : "";
        }
    } catch (e) {
        // 静默隐藏卡片, 不打断事件中心列表
        card.classList.add("hidden");
    } finally {
        incidents.inflightQueue = false;
    }
}

function incScheduleAutoRefresh() {
    if (incidents.timer) {
        clearInterval(incidents.timer);
        incidents.timer = null;
    }
    if (!incidents.auto) return;
    incidents.timer = setInterval(() => {
        loadIncidents(true);
        loadQueueStatus();
        // 选中的任务还在跑就同步刷新详情
        if (incidents.selectedId) {
            const cur = incidents.items.find((t) => t.id === incidents.selectedId);
            if (cur && (cur.status === "pending" || cur.status === "running")) {
                loadIncidentDetail(incidents.selectedId, true);
            }
        }
    }, 5000);
}

export async function loadIncidents(silent = false) {
    if (incidents.inflightList) return;
    incidents.inflightList = true;
    try {
        const r = await fetch(`${API}/incidents/tasks?limit=20`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = await r.json();
        incidents.items = Array.isArray(data?.items) ? data.items : [];
        const deletableIds = new Set(
            incidents.items.filter(isIncidentDeletable).map((item) => item.id),
        );
        incidents.selectedIds = new Set(
            [...incidents.selectedIds].filter((taskId) => deletableIds.has(taskId)),
        );
        renderIncidentStats();
        renderIncidentList();
    } catch (e) {
        if (!silent) {
            const listEl = document.getElementById("inc-list");
            if (listEl) {
                listEl.innerHTML = `
                    <div class="text-rose-500 text-center py-8 text-xs">
                        加载失败: ${escapeHtml(e.message)}
                        <div class="text-slate-400 text-[11px] mt-1">请确认后端服务与 Postgres 已启动</div>
                    </div>`;
            }
            ["inc-stat-total", "inc-stat-running", "inc-stat-pending", "inc-stat-succeeded", "inc-stat-failed"]
                .forEach((id) => setText(id, "—"));
        }
    } finally {
        incidents.inflightList = false;
    }
}

function renderIncidentStats() {
    const items = incidents.items || [];
    const by = { pending: 0, running: 0, succeeded: 0, failed: 0 };
    items.forEach((t) => {
        if (by[t.status] !== undefined) by[t.status] += 1;
    });
    setText("inc-stat-total", String(items.length));
    setText("inc-stat-running", String(by.running));
    setText("inc-stat-pending", String(by.pending));
    setText("inc-stat-succeeded", String(by.succeeded));
    setText("inc-stat-failed", String(by.failed));
    // 失败计数 >0 时数字变红 (唯一允许的状态着色), 否则保持中性 graphite
    const failedEl = document.getElementById("inc-stat-failed");
    if (failedEl) failedEl.classList.toggle("is-failed", by.failed > 0);
}

function isIncidentDeletable(task) {
    return !!task?.id && task.status !== "pending" && task.status !== "running";
}

function getFilteredIncidentItems() {
    const q = (incidents.search || "").toLowerCase().trim();
    const status = incidents.filterStatus;
    return (incidents.items || []).filter((t) => {
        if (status !== "all" && t.status !== status) return false;
        if (!q) return true;
        const p = t.payload || {};
        const hay = `${t.id || ""} ${p.alertname || ""} ${p.service || ""} ${p.query || ""} ${p.instance || ""}`.toLowerCase();
        return hay.includes(q);
    });
}

function syncIncidentBulkControls(filtered = getFilteredIncidentItems()) {
    const selectedCount = incidents.selectedIds.size;
    const countEl = document.getElementById("inc-selected-count");
    const deleteBtn = document.getElementById("inc-bulk-delete");
    const selectAll = document.getElementById("inc-select-all");
    const visibleDeletable = filtered.filter(isIncidentDeletable);
    const visibleSelected = visibleDeletable.filter((task) => incidents.selectedIds.has(task.id)).length;

    if (countEl) countEl.textContent = `已选 ${selectedCount}`;
    if (deleteBtn) {
        deleteBtn.disabled = selectedCount === 0 || incidents.bulkDeleting;
        deleteBtn.textContent = incidents.bulkDeleting ? "删除中..." : selectedCount ? `删除 ${selectedCount} 条` : "删除";
    }
    if (selectAll) {
        selectAll.disabled = visibleDeletable.length === 0 || incidents.bulkDeleting;
        selectAll.checked = visibleDeletable.length > 0 && visibleSelected === visibleDeletable.length;
        selectAll.indeterminate = visibleSelected > 0 && visibleSelected < visibleDeletable.length;
    }
}

function renderIncidentList() {
    const el = document.getElementById("inc-list");
    if (!el) return;
    const filtered = getFilteredIncidentItems();

    if (filtered.length === 0) {
        el.innerHTML = `<div class="text-slate-400 text-center py-8">${incidents.items.length === 0 ? "暂无任务，可在诊断工作台选择排队提交" : "当前过滤条件下无匹配任务"}</div>`;
        syncIncidentBulkControls(filtered);
        return;
    }

    el.innerHTML = "";
    filtered.forEach((t) => {
        const p = t.payload || {};
        const card = document.createElement("div");
        const checked = incidents.selectedIds.has(t.id);
        const deletable = isIncidentDeletable(t);
        card.className = `inc-task ${incidents.selectedId === t.id ? "selected" : ""} ${checked ? "bulk-selected" : ""}`;
        card.dataset.taskId = t.id;
        const title = p.alertname || p.query || "(无标题)";
        const idTail = (t.id || "").slice(-8);
        const svc = p.service ? `<div class="text-[11px] text-slate-500 font-mono truncate">${escapeHtml(p.service)}${p.instance ? " · " + escapeHtml(p.instance) : ""}</div>` : "";
        const retries = (t.attempts || 0) > 1 ? `<span class="text-amber-600">· 重试 ${t.attempts}</span>` : "";
        card.innerHTML = `
            <div class="flex items-center gap-2 mb-1.5">
                <input type="checkbox"
                    class="inc-task-check"
                    data-inc-select="${escapeHtml(t.id || "")}"
                    ${checked ? "checked" : ""}
                    ${deletable ? "" : "disabled title=\"任务结束后才能删除\""}
                    aria-label="选择 ${escapeHtml(title)}" />
                ${renderStatusBadge(t.status)}
                <span class="text-[10px] text-slate-400 font-mono ml-auto" title="${escapeHtml(t.id || "")}">…${escapeHtml(idTail)}</span>
            </div>
            <button class="task-title font-semibold text-slate-700 truncate mb-0.5">
                ${renderSevDot(p.severity)}${escapeHtml(title)}
            </button>
            ${svc}
            <div class="flex items-center gap-2 mt-1.5 text-[10px] text-slate-400">
                <span title="${escapeHtml(t.created_at || "")}">${timeAgo(t.created_at)}</span>
                <span>·</span>
                <span class="font-mono">${escapeHtml(t.diagnosis_mode || "fast")}</span>
                ${retries}
            </div>`;
        card.addEventListener("click", () => selectIncidentTask(t.id));
        const checkbox = card.querySelector("[data-inc-select]");
        if (checkbox) {
            checkbox.addEventListener("click", (event) => event.stopPropagation());
            checkbox.addEventListener("change", (event) => {
                event.stopPropagation();
                if (event.target.checked) incidents.selectedIds.add(t.id);
                else incidents.selectedIds.delete(t.id);
                card.classList.toggle("bulk-selected", event.target.checked);
                syncIncidentBulkControls(filtered);
            });
        }
        el.appendChild(card);
    });
    syncIncidentBulkControls(filtered);
}

export async function selectIncidentTask(taskId) {
    incidents.selectedId = taskId;
    document.querySelectorAll(".inc-task").forEach((c) => {
        c.classList.toggle("selected", c.dataset.taskId === taskId);
    });
    const detail = document.getElementById("inc-detail");
    if (detail) {
        detail.innerHTML = `<div class="text-center text-slate-400 italic py-8">加载详情...</div>`;
        if (matchMedia("(max-width: 800px)").matches) detail.scrollIntoView({ block: "start" });
    }
    await loadIncidentDetail(taskId);
}

async function loadIncidentDetail(taskId, silent = false) {
    if (!taskId) return;
    if (incidents.inflightDetail && silent) return;
    incidents.inflightDetail = true;
    try {
        const enc = encodeURIComponent(taskId);
        const [taskR, evR, arR, tcR] = await Promise.all([
            fetch(`${API}/incidents/tasks/${enc}`),
            fetch(`${API}/incidents/tasks/${enc}/evidence?limit=100`).catch(() => null),
            fetch(`${API}/incidents/tasks/${enc}/agent-runs`).catch(() => null),
            fetch(`${API}/incidents/tasks/${enc}/tool-calls`).catch(() => null),
        ]);
        if (!taskR.ok) throw new Error(`HTTP ${taskR.status}`);
        const task = await taskR.json();
        const evidence = evR && evR.ok ? (await evR.json())?.items || [] : [];
        const agentRuns = arR && arR.ok ? (await arR.json())?.items || [] : [];
        const toolCalls = tcR && tcR.ok ? (await tcR.json())?.items || [] : [];
        // 用户可能在请求飞行期间切换了选中, 只渲染仍被选中的任务
        if (incidents.selectedId === taskId) {
            renderIncidentDetail(task, evidence, agentRuns, toolCalls);
        }
    } catch (e) {
        if (!silent && incidents.selectedId === taskId) {
            const detail = document.getElementById("inc-detail");
            if (detail) {
                detail.innerHTML = `<div class="text-rose-500 py-8 text-center">详情加载失败: ${escapeHtml(e.message)}</div>`;
            }
        }
    } finally {
        incidents.inflightDetail = false;
    }
}

function renderIncidentDetail(task, evidence, agentRuns, toolCalls) {
    const detail = document.getElementById("inc-detail");
    if (!detail) return;
    const p = task.payload || {};
    const report = p.report || "";
    const error = task.error || "";
    const title = p.alertname || p.query || "(无标题)";

    const parts = [];

    // 头部
    parts.push(`
        <div class="mb-3">
            <div class="flex items-center gap-2 mb-1 flex-wrap">
                ${renderStatusBadge(task.status)}
                <span class="text-xs text-slate-500">模式 <span class="font-mono text-slate-700">${escapeHtml(task.diagnosis_mode || "fast")}</span></span>
                ${task.attempts ? `<span class="text-xs text-slate-500">尝试 ${task.attempts}/${task.max_attempts || "?"}</span>` : ""}
                ${task.priority != null ? `<span class="text-xs text-slate-500">优先级 ${task.priority}</span>` : ""}
                <button
                    data-inc-delete="${escapeHtml(task.id || "")}"
                    class="ml-auto border border-rose-300 px-2 py-1 text-xs text-rose-600 hover:bg-rose-50 disabled:cursor-not-allowed disabled:opacity-40"
                    ${task.status === "pending" || task.status === "running" ? "disabled title=\"任务结束后才能删除\"" : ""}
                >删除</button>
            </div>
            <h2 class="text-lg font-bold text-slate-800 break-words">
                ${renderSevDot(p.severity)}${escapeHtml(title)}
            </h2>
            <div class="text-[11px] text-slate-400 font-mono mt-1 flex items-center gap-2">
                <span title="${escapeHtml(task.id || "")}">ID: ${escapeHtml(task.id || "")}</span>
                <button data-inc-copy="${escapeHtml(task.id || "")}" class="text-indigo-500 hover:underline">复制</button>
            </div>
        </div>`);

    // 概览
    const kvRows = [];
    kvRows.push(`<dt>告警名</dt><dd>${escapeHtml(p.alertname || "(无)")}</dd>`);
    if (p.service)     kvRows.push(`<dt>服务</dt><dd>${escapeHtml(p.service)}</dd>`);
    if (p.instance)    kvRows.push(`<dt>实例</dt><dd>${escapeHtml(p.instance)}</dd>`);
    if (p.severity)    kvRows.push(`<dt>严重等级</dt><dd>${escapeHtml(p.severity)}</dd>`);
    if (p.fingerprint) kvRows.push(`<dt>指纹</dt><dd>${escapeHtml(p.fingerprint)}</dd>`);
    kvRows.push(`<dt>创建时间</dt><dd>${escapeHtml(task.created_at || "—")}</dd>`);
    if (task.claimed_at)  kvRows.push(`<dt>领取时间</dt><dd>${escapeHtml(task.claimed_at)}</dd>`);
    if (task.finished_at) kvRows.push(`<dt>完成时间</dt><dd>${escapeHtml(task.finished_at)} · 耗时 ${formatDuration(task.claimed_at || task.created_at, task.finished_at)}</dd>`);
    if (task.incident_group_id) kvRows.push(`<dt>事件组</dt><dd>${escapeHtml(task.incident_group_id)}</dd>`);
    if (task.status === "pending" && task.queue_position) {
        kvRows.push(`<dt>排队位置</dt><dd style="color:var(--st-pending)">第 ${task.queue_position} 位 · 前方还有 ${task.queue_position - 1} 个</dd>`);
    }
    if (task.repeat_count) kvRows.push(`<dt>重复命中</dt><dd>${task.repeat_count} 次 (去重合并)</dd>`);
    parts.push(`<div class="inc-section-title">概览</div><dl class="inc-kv">${kvRows.join("")}</dl>`);

    // 触发输入
    if (p.query) {
        parts.push(`<div class="inc-section-title">触发输入</div>
            <div class="bg-slate-50 border p-3 text-xs text-slate-700 whitespace-pre-wrap break-words">${escapeHtml(p.query)}</div>`);
    }

    // 错误
    if (error) {
        parts.push(`<div class="inc-section-title" style="color:var(--st-failed)">错误</div>
            <pre class="border p-3 text-xs whitespace-pre-wrap break-all" style="background:var(--surface-alt); color:var(--st-failed); border-color:var(--hairline);">${escapeHtml(error)}</pre>`);
    }

    // 报告
    if (report) {
        parts.push(`<div class="inc-section-title">诊断报告</div>
            <div class="prose prose-sm max-w-none border p-4 bg-white">${renderMarkdown(report)}</div>`);
    } else if (task.status === "pending" || task.status === "running") {
        parts.push(`<div class="inc-section-title">诊断报告</div>
            <div class="text-slate-400 italic text-center py-4 border bg-slate-50">诊断进行中, 报告生成后会自动刷新...</div>`);
    }

    // 关键信号: 把 RCA + top-N 高分证据顶在前面, 让"根因候选 → 支撑证据"一目了然
    if (evidence.length > 0) {
        const timeline = evidence.filter(e => ["investigation_plan", "investigation_review"].includes(e.type));
        const latest = timeline[0]?.metadata?.investigation_id;
        if (latest) {
            const rows = timeline.filter(e => e.metadata?.investigation_id === latest).reverse().map(e => {
                const d = e.content || {};
                const lines = e.type === "investigation_plan"
                    ? (d.checks || []).map(c => `${c.ref} · ${c.agent} · ${c.question}`)
                    : (d.hypotheses || []).map(h => `${h.id} ${h.claim} · 支持 ${h.support.join(", ") || "无"} · 反证 ${h.against.join(", ") || "无"}`);
                return `<div class="border-b py-2 text-xs"><strong>${escapeHtml(e.summary)}</strong>
                    <div class="whitespace-pre-wrap">${escapeHtml([...lines, ...(d.gaps || [])].join("\n"))}</div></div>`;
            });
            parts.push(`<div class="inc-section-title">本次调查时间线</div>${rows.join("")}`);
        }
        const rcaEvs = evidence.filter(e => e.type === "rca_judgement" &&
            (!latest || e.content?.rca?.investigation_id === latest));
        const scoredEvs = evidence
            .filter((e) => typeof e.score === "number" && !isNaN(e.score) && e.source !== "rca")
            .sort((a, b) => (b.score || 0) - (a.score || 0))
            .slice(0, 3);
        const keyItems = [...rcaEvs, ...scoredEvs];
        if (keyItems.length > 0) {
            parts.push(`<div class="inc-section-title">关键信号</div>`);
            const items = keyItems.map((ev) => {
                const src = ev.source || "unknown";
                const safeSrc = String(src).replace(/[^a-z0-9_]/gi, "_");
                const score = ev.score != null ? `<span class="text-[10px] font-mono" style="color:var(--st-success)">score ${Number(ev.score).toFixed(2)}</span>` : "";
                const tag = `<span class="src-tag src-tag-${escapeHtml(safeSrc)}">${escapeHtml(src)}</span>`;
                const type = ev.type ? `<span class="text-slate-600 text-[11px]">${escapeHtml(ev.type)}</span>` : "";
                return `<div class="key-signal-item">
                    <div class="flex items-center gap-2 mb-1">${tag}${type}${score}</div>
                    <div class="text-slate-800">${escapeHtml(ev.summary || "(无摘要)")}</div>
                </div>`;
            }).join("");
            parts.push(`<div class="key-signal-card"><div class="key-signal-title">根因候选 + 高分支撑证据</div>${items}</div>`);
        }

        // Runbook 引用面: 从 source=runbook 的 evidence 里提取 SOP 标题, 让 SRE 知道这次诊断引用了哪些 Runbook
        const runbookEvs = evidence.filter((e) => e.source === "runbook");
        if (runbookEvs.length > 0) {
            const chips = runbookEvs.map((ev) => {
                const title = ev.summary || ev.type || (ev.metadata && ev.metadata.title) || "(未命名 Runbook)";
                return `<span class="runbook-ref" title="${escapeHtml(ev.type || "")}">${escapeHtml(String(title).slice(0, 80))}</span>`;
            }).join("");
            parts.push(`<div class="inc-section-title">Runbook 引用 <span class="text-slate-400 font-normal">${runbookEvs.length}</span></div>
                <div>${chips}</div>`);
        }
    }

    // 证据链
    parts.push(`<div class="inc-section-title">证据链 <span class="text-slate-400 font-normal">${evidence.length} 条</span></div>`);
    if (evidence.length === 0) {
        parts.push(`<div class="text-slate-400 italic text-center py-3 border bg-slate-50">暂无证据</div>`);
    } else {
        const orderedSources = ["alert", "metric", "log", "trace", "mcp_tool_result", "runbook", "incident_history", "rca", "human_feedback"];
        const groups = {};
        evidence.forEach((e) => {
            const src = e.source || "unknown";
            (groups[src] = groups[src] || []).push(e);
        });
        const sourceKeys = orderedSources.filter((s) => groups[s]).concat(Object.keys(groups).filter((s) => !orderedSources.includes(s)));
        const cards = [];
        sourceKeys.forEach((src) => {
            groups[src].forEach((ev) => cards.push(renderEvidenceCard(ev)));
        });
        parts.push(`<div class="space-y-2">${cards.join("")}</div>`);
    }

    // Agent Runs
    if (agentRuns.length) {
        parts.push(`<div class="inc-section-title">Agent Runs <span class="text-slate-400 font-normal">${agentRuns.length}</span></div>`);
        const rows = agentRuns.map((run) => {
            const name = run.agent_name || run.name || run.role || "?";
            const tokens = run.total_tokens || run.tokens || (run.input_tokens != null ? (run.input_tokens + (run.output_tokens || 0)) : 0);
            return `<div class="flex items-center gap-2 px-2 py-1.5 border bg-slate-50 text-xs">
                <span class="font-mono font-semibold text-slate-700 truncate">${escapeHtml(name)}</span>
                ${renderStatusBadge(run.status)}
                ${tokens ? `<span class="text-slate-500">${tokens} tok</span>` : ""}
                ${run.elapsed_ms != null ? `<span class="text-slate-400 ml-auto shrink-0">${run.elapsed_ms}ms</span>` : ""}
            </div>`;
        });
        parts.push(`<div class="space-y-1">${rows.join("")}</div>`);
    }

    // Tool Calls
    if (toolCalls.length) {
        parts.push(`<div class="inc-section-title">工具调用 <span class="text-slate-400 font-normal">${toolCalls.length}</span></div>`);
        const rows = toolCalls.map((tc) => {
            const statusStr = (tc.status || "").toLowerCase();
            const ok = tc.success === true || tc.ok === true || statusStr === "succeeded" || statusStr === "ok" || statusStr === "success";
            const icon = ok ? "✓" : "✗";
            const color = ok ? "text-emerald-600" : "text-rose-600";
            const name = tc.tool_name || tc.name || "?";
            return `<div class="flex items-center gap-2 px-2 py-1 border bg-slate-50 text-xs">
                <span class="${color} font-semibold">${icon}</span>
                <span class="font-mono text-slate-700 truncate">${escapeHtml(name)}</span>
                ${tc.elapsed_ms != null ? `<span class="text-slate-400 ml-auto shrink-0">${tc.elapsed_ms}ms</span>` : ""}
            </div>`;
        });
        parts.push(`<div class="space-y-1">${rows.join("")}</div>`);
    }

    detail.innerHTML = parts.join("");

    // 复制按钮事件 (避免 inline onclick 在严格 CSP 下失效)
    detail.querySelectorAll("[data-inc-copy]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const val = btn.dataset.incCopy || "";
            if (!val) return;
            navigator.clipboard?.writeText(val).then(() => {
                const orig = btn.textContent;
                btn.textContent = "已复制 ✓";
                setTimeout(() => { btn.textContent = orig; }, 1200);
            });
        });
    });
    detail.querySelectorAll("[data-inc-delete]").forEach((btn) => {
        btn.addEventListener("click", async () => {
            const taskId = btn.dataset.incDelete || "";
            if (!taskId) return;
            if (!confirm("确认删除这条事件历史？关联的报告、证据和执行记录也会删除。")) return;
            btn.disabled = true;
            btn.textContent = "删除中...";
            try {
                const r = await fetch(`${API}/incidents/tasks/${encodeURIComponent(taskId)}`, {
                    method: "DELETE",
                    headers: { "X-Admin-Token": getAdminToken() },
                });
                const data = await r.json().catch(() => null);
                if (!r.ok) {
                    clearAdminTokenOnError(r.status);
                    throw new Error(data?.detail || `HTTP ${r.status}`);
                }
                incidents.selectedId = null;
                incidents.selectedIds.delete(taskId);
                detail.innerHTML = `<div class="text-center text-slate-400 italic py-8">事件已删除，请从左侧选择其他任务</div>`;
                await loadIncidents();
            } catch (e) {
                alert(`删除失败: ${e.message}`);
                btn.disabled = false;
                btn.textContent = "删除";
            }
        });
    });
}

function renderEvidenceCard(ev) {
    const src = ev.source || "unknown";
    const safeSrc = String(src).replace(/[^a-z0-9_]/gi, "_");
    const score = ev.score != null ? `<span class="text-emerald-600 text-[10px]">score ${Number(ev.score).toFixed(2)}</span>` : "";
    const contentJson = ev.content && typeof ev.content === "object" && Object.keys(ev.content).length
        ? JSON.stringify(ev.content, null, 2)
        : "";
    const occurred = ev.occurred_at || ev.created_at || "";
    return `<div class="evidence-card src-${escapeHtml(safeSrc)}">
        <div class="ev-header">
            <span class="src-tag src-tag-${escapeHtml(safeSrc)}">${escapeHtml(src)}</span>
            <span class="text-slate-700 font-medium text-[11px]">${escapeHtml(ev.type || "")}</span>
            ${score}
            <span class="text-slate-400 text-[10px] ml-auto">${escapeHtml(occurred)}</span>
        </div>
        <div class="text-slate-700">${escapeHtml([ev.metadata?.ref, ev.summary || "(无摘要)"].filter(Boolean).join(" · "))}</div>
        ${contentJson ? `<details class="mt-1"><summary class="text-[10px] text-slate-500 cursor-pointer hover:text-indigo-600">查看原始 content</summary><pre class="ev-content">${escapeHtml(contentJson)}</pre></details>` : ""}
    </div>`;
}

function renderStatusBadge(status) {
    const map = {
        pending: "排队",
        running: "运行中",
        succeeded: "成功",
        failed: "失败",
        cancelled: "已取消",
        timeout: "超时",
    };
    const label = map[status] || status || "未知";
    const valid = ["pending", "running", "succeeded", "failed", "cancelled"];
    const cls = valid.includes(status) ? `inc-badge-${status}` : "inc-badge-unknown";
    return `<span class="inc-badge ${cls}">${escapeHtml(label)}</span>`;
}

function renderSevDot(severity) {
    const s = String(severity || "").toLowerCase();
    let cls = "sev-unknown";
    if (s.includes("critical") || s === "high" || s === "p0" || s === "p1") cls = "sev-critical";
    else if (s.includes("warn") || s === "medium" || s === "p2")              cls = "sev-warning";
    else if (s.includes("info") || s === "low" || s === "p3")                 cls = "sev-info";
    return `<span class="sev-dot ${cls}" title="${escapeHtml(severity || "")}"></span>`;
}

async function deleteSelectedIncidents() {
    if (incidents.bulkDeleting || incidents.selectedIds.size === 0) return;
    const taskIds = [...incidents.selectedIds];
    if (!confirm(`确认删除选中的 ${taskIds.length} 条事件历史？关联的报告、证据和执行记录也会删除。`)) return;

    incidents.bulkDeleting = true;
    syncIncidentBulkControls();
    try {
        const r = await fetch(`${API}/incidents/tasks/bulk-delete`, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Admin-Token": getAdminToken() },
            body: JSON.stringify({ task_ids: taskIds }),
        });
        const data = await r.json().catch(() => null);
        if (!r.ok) {
            clearAdminTokenOnError(r.status);
            throw new Error(data?.detail || `HTTP ${r.status}`);
        }

        const deletedIds = new Set((data?.items || []).map((item) => item.task_id));
        taskIds.forEach((taskId) => incidents.selectedIds.delete(taskId));
        if (incidents.selectedId && deletedIds.has(incidents.selectedId)) {
            incidents.selectedId = null;
            const detail = document.getElementById("inc-detail");
            if (detail) {
                detail.innerHTML = `<div class="text-center text-slate-400 italic py-8">已批量删除 ${data.deleted || deletedIds.size} 条事件，请从左侧选择其他任务</div>`;
            }
        }
        await loadIncidents();

        const skipped = data?.skipped_active?.length || 0;
        const missing = data?.not_found?.length || 0;
        if (skipped || missing) {
            alert(`已删除 ${data.deleted || 0} 条；跳过进行中 ${skipped} 条；未找到 ${missing} 条。`);
        }
    } catch (e) {
        alert(`批量删除失败: ${e.message}`);
    } finally {
        incidents.bulkDeleting = false;
        syncIncidentBulkControls();
    }
}

// 过滤 chip / 搜索 / 刷新 / 自动开关 事件绑定
document.querySelectorAll("[data-inc-status]").forEach((btn) => {
    btn.addEventListener("click", () => {
        document.querySelectorAll("[data-inc-status]").forEach((b) => b.classList.remove("inc-chip-active"));
        btn.classList.add("inc-chip-active");
        incidents.filterStatus = btn.dataset.incStatus || "all";
        renderIncidentList();
    });
});
const incSearchEl = document.getElementById("inc-search");
if (incSearchEl) {
    incSearchEl.addEventListener("input", (e) => {
        incidents.search = e.target.value || "";
        renderIncidentList();
    });
}
const incRefreshEl = document.getElementById("inc-refresh");
if (incRefreshEl) {
    incRefreshEl.addEventListener("click", () => {
        loadIncidents();
        loadQueueStatus();
        if (incidents.selectedId) loadIncidentDetail(incidents.selectedId);
    });
}
const incAutoEl = document.getElementById("inc-auto");
if (incAutoEl) {
    incAutoEl.addEventListener("change", (e) => {
        incidents.auto = !!e.target.checked;
        incScheduleAutoRefresh();
    });
}
const incSelectAllEl = document.getElementById("inc-select-all");
if (incSelectAllEl) {
    incSelectAllEl.addEventListener("change", (e) => {
        getFilteredIncidentItems().filter(isIncidentDeletable).forEach((task) => {
            if (e.target.checked) incidents.selectedIds.add(task.id);
            else incidents.selectedIds.delete(task.id);
        });
        renderIncidentList();
    });
}
const incBulkDeleteEl = document.getElementById("inc-bulk-delete");
if (incBulkDeleteEl) {
    incBulkDeleteEl.addEventListener("click", deleteSelectedIncidents);
}
