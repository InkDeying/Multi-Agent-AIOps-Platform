import { API } from "./config.js";
import { enableReport, showOutput } from "./diagnosis-view.js";
import { loadApprovals } from "./approvals.js";
import { clearSkillHighlight, highlightSkill } from "./skills.js";
import { consumeSSE, escapeHtml, renderMarkdown, setText } from "./utils.js";

// ============================================================
// AIOps 诊断
// ============================================================
let aiopsAbortController = null;   // 实时模式: SSE 中止器
let aiopsPollTimer = null;         // 排队模式: 状态轮询定时器
let aiopsActiveTaskId = null;      // 排队模式: 当前跟踪的 task_id
const aiopsDiagnosisModeButtons = document.querySelectorAll("[data-aiops-diagnosis-mode]");
const aiopsSubmitModeButtons = document.querySelectorAll("[data-aiops-submit-mode]");
let aiopsDiagnosisMode = "fast";       // fast | deep
let aiopsSubmitMode = "realtime";      // realtime(同步 SSE) | queue(提交排队)

document.getElementById("aiops-start").addEventListener("click", startAiops);
document.getElementById("aiops-stop").addEventListener("click", () => {
    if (aiopsAbortController) aiopsAbortController.abort();   // 实时: 断开 SSE
    aiopsStopPolling();                                       // 排队: 停止跟踪 (后台任务仍会被 Worker 跑完)
    setAiopsRunning(false);
    aiopsMonitor.stop();
    setText("aiops-status", aiopsSubmitMode === "queue" ? "已停止跟踪，任务仍在后台执行" : "已停止");
    setText("mon-stream-hint", "");
});

// 开始/停止按钮的 disabled 状态集中管理, 实时与排队两条路径共用
function setAiopsRunning(running) {
    document.getElementById("aiops-start").disabled = running;
    const stop = document.getElementById("aiops-stop");
    stop.disabled = !running;
    stop.querySelector("span").textContent = aiopsSubmitMode === "queue" ? "停止跟踪" : "停止诊断";
    for (const btn of [...aiopsDiagnosisModeButtons, ...aiopsSubmitModeButtons]) btn.disabled = running;
    document.getElementById("diagnosis-console").classList.toggle("running", running);
}

function aiopsStopPolling() {
    if (aiopsPollTimer) { clearTimeout(aiopsPollTimer); aiopsPollTimer = null; }
    aiopsActiveTaskId = null;
}

// 通用的"分段开关"渲染: 诊断模式 / 提交方式 共用 .diagnosis-mode-btn 视觉
function bindSegmentToggle(buttons, attr, getCur, setCur) {
    const render = () => buttons.forEach((btn) => {
        const active = btn.dataset[attr] === getCur();
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    buttons.forEach((btn) => btn.addEventListener("click", () => {
        setCur(btn.dataset[attr]);
        render();
    }));
    render();
}

bindSegmentToggle(aiopsDiagnosisModeButtons, "aiopsDiagnosisMode",
    () => aiopsDiagnosisMode, (v) => { aiopsDiagnosisMode = v || "fast"; });
bindSegmentToggle(aiopsSubmitModeButtons, "aiopsSubmitMode",
    () => aiopsSubmitMode, (v) => { aiopsSubmitMode = v || "realtime"; });

// 监控面板状态
const aiopsMonitor = {
    startTs: 0,
    timer: null,
    toolCount: 0,
    toolFail: 0,
    tokenCount: 0,           // 字符流粗估 (流过来即累加)
    realInputTokens: 0,      // LLM usage 真实 input
    realOutputTokens: 0,     // LLM usage 真实 output
    realTotalTokens: 0,
    cacheHitTokens: 0,       // DeepSeek 才有
    cacheMissTokens: 0,
    hasRealUsage: false,
    reset() {
        this.startTs = Date.now();
        this.toolCount = 0;
        this.toolFail = 0;
        this.tokenCount = 0;
        this.realInputTokens = 0;
        this.realOutputTokens = 0;
        this.realTotalTokens = 0;
        this.cacheHitTokens = 0;
        this.cacheMissTokens = 0;
        this.hasRealUsage = false;
        setText("mon-step", "—");
        setText("mon-step-label", "正在分析故障");
        setText("mon-elapsed", "0.0s");
        setText("mon-tools", "0");
        document.getElementById("feed-count").hidden = true;
        setText("mon-tools-fail", "失败 0");
        setText("mon-tokens", "0");
        setText("mon-tokens-detail", "输入 0 · 输出 0");
        setText("mon-tokens-badge", "估算");
        document.getElementById("mon-step-label").removeAttribute("title");
        document.getElementById("mon-tokens-detail").removeAttribute("title");
        setText("mon-stream-hint", "等待中");
        setText("mon-stream", "");
        setText("mon-tool-feed", "");
        document.getElementById("mon-stream").dataset.empty = "等待实时输出…";
        if (this.timer) clearInterval(this.timer);
        this.timer = setInterval(() => {
            const s = ((Date.now() - this.startTs) / 1000).toFixed(1);
            setText("mon-elapsed", `${s}s`);
        }, 100);
    },
    stop() {
        if (this.timer) {
            clearInterval(this.timer);
            this.timer = null;
        }
    },
};

// 入口: 读取/校验输入后, 按"提交方式"分发到 实时 / 排队 两条路径
async function startAiops() {
    const query = document.getElementById("aiops-query").value.trim();
    if (!query) return alert("请输入告警内容");
    return aiopsSubmitMode === "queue"
        ? submitAiopsToQueue(query)
        : runAiopsRealtime(query);
}

// 实时模式: 同步 SSE, 直接流式展示 计划 / 步骤 / token / 报告
async function runAiopsRealtime(query) {
    const planEl = document.getElementById("aiops-plan");
    const stepsEl = document.getElementById("aiops-steps");
    const reportEl = document.getElementById("aiops-report");
    const statusEl = document.getElementById("aiops-status");
    planEl.innerHTML = '<span class="hint">正在生成诊断计划…</span>';
    stepsEl.innerHTML = "";
    reportEl.innerHTML = "";
    document.getElementById("diagnosis-console").classList.remove("queued");
    enableReport(false);
    aiopsMonitor.reset();
    statusEl.textContent = "分析中";
    clearSkillHighlight();
    setAiopsRunning(true);

    const controller = new AbortController();
    aiopsAbortController = controller;
    let hadError = false;
    let completed = false;
    try {
        const resp = await fetch(`${API}/aiops/diagnose`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                session_id: `web-${Date.now()}`,
                query,
                diagnosis_mode: aiopsDiagnosisMode,
            }),
            signal: controller.signal,
        });
        await consumeSSE(resp, (ev) => {
            if (controller.signal.aborted || hadError) return;
            if (ev?.type === "error") hadError = true;
            if (ev?.type === "complete") completed = true;
            handleAiopsEvent(ev, planEl, stepsEl, reportEl, statusEl);
        });
        if (!controller.signal.aborted && !hadError && !completed) {
            statusEl.textContent = "连接已中断，未收到完成信号";
        }
    } catch (e) {
        if (!controller.signal.aborted) {
            statusEl.textContent = "失败 ✗";
            enableReport(true, "错误信息");
            reportEl.innerHTML = `<p style="color:var(--st-failed)">错误: ${escapeHtml(e.message)}</p>`;
        }
    } finally {
        if (aiopsAbortController === controller) {
            setAiopsRunning(false);
            aiopsAbortController = null;
            aiopsMonitor.stop();
            setText("mon-stream-hint", completed ? "已结束" : "");
            document.getElementById("mon-stream").dataset.empty = "本次诊断没有实时文本";
        }
    }
}

// 排队模式: 提交到 Redis 队列, 后台 Worker 执行; 前端轮询任务状态直到出报告。
// 价值: 高并发下 API 立刻返回, 不被长诊断拖住; 能看到"排队位置"。
async function submitAiopsToQueue(query) {
    const planEl = document.getElementById("aiops-plan");
    const stepsEl = document.getElementById("aiops-steps");
    const reportEl = document.getElementById("aiops-report");
    const statusEl = document.getElementById("aiops-status");

    planEl.textContent = "排队模式由后台 Worker 执行";
    stepsEl.textContent = "可在事件中心查看执行记录与证据链";
    clearSkillHighlight();
    document.getElementById("diagnosis-console").classList.add("queued");
    enableReport(true, "任务状态");
    reportEl.innerHTML = '<div class="text-slate-400 italic">提交中...</div>';
    statusEl.textContent = "提交排队中...";
    aiopsStopPolling();
    setAiopsRunning(true);
    // 入队请求返回前无法撤销，等拿到任务 ID 后再允许停止跟踪。
    document.getElementById("aiops-stop").disabled = true;

    try {
        const r = await fetch(`${API}/aiops/diagnose/submit`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ query, mode: aiopsDiagnosisMode, session_id: `web-${Date.now()}` }),
        });
        const data = await r.json().catch(() => null);
        if (r.status === 429) {
            const retry = data?.detail?.retry_after ?? data?.retry_after;
            reportEl.innerHTML = `<p style="color:var(--st-pending)">提交过于频繁，请${retry ? `在 ${escapeHtml(retry)} 秒后` : "稍后"}重试</p>`;
            statusEl.textContent = "已限流";
            setAiopsRunning(false);
            return;
        }
        if (!r.ok || !data?.task_id) {
            throw new Error(data?.message || data?.detail || `HTTP ${r.status}`);
        }
        statusEl.textContent = data.task_created ? "已入队" : "复用进行中任务";
        aiopsActiveTaskId = data.task_id;
        document.getElementById("aiops-stop").disabled = false;
        renderAiopsTaskStatus({
            id: data.task_id, status: "pending",
            queue_position: data.queue_position, payload: {},
        });
        pollAiopsTask(data.task_id);
    } catch (e) {
        reportEl.innerHTML = `<p style="color:var(--st-failed)">提交失败: ${escapeHtml(e.message)}</p>`;
        statusEl.textContent = "失败 ✗";
        setAiopsRunning(false);
    }
}

// 每 2s 轮询一次任务状态, 直到 succeeded/failed/cancelled; 期间被停止/替换则自动退出
function pollAiopsTask(taskId) {
    const tick = async () => {
        if (aiopsActiveTaskId !== taskId) return;
        let task = null;
        try {
            const r = await fetch(`${API}/incidents/tasks/${encodeURIComponent(taskId)}`);
            if (r.ok) task = await r.json();
        } catch (_) { /* 网络抖动, 下一轮再试 */ }
        if (aiopsActiveTaskId !== taskId) return;
        if (task) {
            renderAiopsTaskStatus(task);
            if (["succeeded", "failed", "cancelled"].includes(task.status)) {
                setAiopsRunning(false);
                aiopsActiveTaskId = null;
                return;
            }
        }
        aiopsPollTimer = setTimeout(tick, 2000);
    };
    tick();
}

// 把一条任务的当前状态渲染到报告区 (排队/运行用状态卡, 完成则渲染 markdown 报告)
function renderAiopsTaskStatus(task) {
    const reportEl = document.getElementById("aiops-report");
    const statusEl = document.getElementById("aiops-status");
    const p = task.payload || {};
    const panel = (title, sub) => `
        <div class="border p-4" style="border-color:var(--hairline);background:var(--surface-alt)">
            <div class="flex items-center gap-2">
                <span class="rag-spinner inline-block w-2 h-2" style="background:var(--accent)"></span>
                <span class="font-semibold" style="color:var(--text-primary)">${escapeHtml(title)}</span>
            </div>
            <div class="text-xs mt-1" style="color:var(--text-muted)">${escapeHtml(sub)}</div>
            <div class="text-[10px] font-mono mt-2" style="color:var(--text-muted)">task ${escapeHtml(task.id || "")}</div>
        </div>`;

    switch (task.status) {
        case "pending": {
            const pos = task.queue_position;
            statusEl.textContent = "排队中";
            reportEl.innerHTML = panel("排队中", pos ? `前方还有 ${pos - 1} 个任务` : "等待 Worker 领取");
            break;
        }
        case "running":
            statusEl.textContent = "运行中";
            reportEl.innerHTML = panel("运行中", "后台 Worker 正在诊断…");
            break;
        case "succeeded":
            enableReport(true);
            statusEl.textContent = "报告已生成";
            reportEl.innerHTML = p.report
                ? renderMarkdown(p.report)
                : '<p class="text-slate-400 italic">任务完成，但未返回报告</p>';
            break;
        case "failed":
        case "cancelled":
            statusEl.textContent = task.status === "failed" ? "失败 ✗" : "已取消";
            reportEl.innerHTML = `<p style="color:var(--st-failed)">${task.status === "failed" ? "诊断失败" : "已取消"}: ${escapeHtml(task.error || "")}</p>`;
            break;
    }
}

function handleAiopsEvent(ev, planEl, stepsEl, reportEl, statusEl) {
    const t = ev.type;
    const d = ev.data || {};
    function addProgress(title, lines) {
        const row = document.createElement("div");
        row.className = "step-item done text-xs whitespace-pre-wrap break-words";
        row.textContent = [title, ...lines].join("\n");
        stepsEl.appendChild(row);
        stepsEl.scrollTop = stepsEl.scrollHeight;
        // 专家间的私有对话不对外展示。监控只回放已经公开的调查事件。
        const output = document.getElementById("mon-stream");
        output.append(`${row.textContent}\n\n`);
        output.scrollTop = output.scrollHeight;
        setText("mon-step-label", title);
        setText("mon-stream-hint", "调查中");
    }

    if (t === "start") {
        statusEl.textContent = "分析中";
    } else if (t === "mode_selected") {
        statusEl.textContent = ev.message || "分析中";
        if (d.effective_mode === "deep") {
            planEl.textContent = "正在分析告警与历史线索…";
            document.getElementById("mon-stream").dataset.empty = "正在梳理告警和历史线索…";
        }
    } else if (t === "investigation_review") {
        const done = d.decision === "finish";
        const title = done ? "调查结束，正在汇总报告" : d.round_no ? `第 ${d.round_no} 轮复核` : "初始假设";
        const lines = (d.hypotheses || []).map(h =>
            `${h.id} ${h.claim} · 支持 ${h.support.join(", ") || "无"} · 反证 ${h.against.join(", ") || "无"}`);
        if (d.stop_reason) lines.push(`停止原因：${d.stop_reason}`);
        addProgress(title, [...lines, ...(d.gaps || [])]);
        statusEl.textContent = title;
        if (done && !d.round_no) planEl.textContent = "未派遣检查，请查看调查缺口。";
    } else if (t === "evidence_plan") {
        const title = d.round_no ? `第 ${d.round_no} 轮取证` : "专业取证";
        const lines = d.checks?.map(c => `${c.agent} · ${c.question}`) || d.agents;
        if (d.round_no) setText("mon-step", `第 ${d.round_no} 轮`);
        planEl.textContent = `${title}：${lines.join("；")}`;
        addProgress(title, lines);
        statusEl.textContent = title;
    } else if (t === "evidence") {
        const meta = d.metadata || {};
        const label = { gap: "缺口", fact: "现场", context: "参考" }[meta.kind] || "证据";
        addProgress(`${meta.ref || ""} ${label} · ${d.agent}`, [d.summary]);
    } else if (t === "rca") {
        addProgress("根因复核", [d.rca.root_cause]);
    } else if (t === "skill_selected") {
        highlightSkill(d.skill, d.reason);
        statusEl.textContent = "已匹配技能，正在规划";
    } else if (t === "plan") {
        planEl.innerHTML = "";
        (d.plan || []).forEach((step, i) => {
            const div = document.createElement("div");
            div.className = "flex items-start space-x-2";
            div.innerHTML = `<span class="bg-indigo-100 text-indigo-700 rounded-full w-5 h-5 text-xs flex items-center justify-center flex-shrink-0 mt-0.5">${i + 1}</span><span class="text-slate-700">${escapeHtml(step)}</span>`;
            planEl.appendChild(div);
        });
        statusEl.textContent = `已生成 ${d.plan.length} 步计划`;
    } else if (t === "step_start") {
        // 创建 "executing" 卡片, 后续 step_token 往里追加流式内容
        let div = stepsEl.querySelector(`[data-step-iter="${d.iteration}"]`);
        if (!div) {
            div = document.createElement("div");
            div.className = "step-item executing";
            div.dataset.stepIter = String(d.iteration);
            div.innerHTML = `<div class="font-semibold text-xs text-indigo-700 mb-1">▶ 步骤 ${escapeHtml(String(d.iteration))}</div>
                <div class="text-xs text-slate-600 mb-1">${escapeHtml(d.step || "")}</div>
                <div class="step-stream text-xs text-slate-500 whitespace-pre-wrap break-words"></div>`;
            stepsEl.appendChild(div);
        }
        stepsEl.scrollTop = stepsEl.scrollHeight;
        statusEl.textContent = `正在执行第 ${d.iteration} 步...`;
        // 监控面板: 更新当前步骤 + 清空实时输出 (每步重置)
        setText("mon-step", String(d.iteration));
        setText("mon-step-label", (d.step || "").slice(0, 40));
        document.getElementById("mon-step-label").title = d.step || "";
        setText("mon-stream-hint", "生成中...");
        const stream = document.getElementById("mon-stream");
        if (stream) stream.textContent = "";
    } else if (t === "step_token") {
        const iter = d.iteration || 0;
        const content = d.content || "";
        let div = stepsEl.querySelector(`[data-step-iter="${iter}"]`);
        if (!div) {
            // 兜底: 没收到 step_start 就先建一张卡
            div = document.createElement("div");
            div.className = "step-item executing";
            div.dataset.stepIter = String(iter);
            div.innerHTML = `<div class="font-semibold text-xs text-indigo-700 mb-1">▶ 步骤 ${escapeHtml(String(iter))}</div>
                <div class="step-stream text-xs text-slate-500 whitespace-pre-wrap break-words"></div>`;
            stepsEl.appendChild(div);
        }
        const stream = div.querySelector(".step-stream");
        if (stream) {
            stream.textContent += content;
            if (stream.textContent.length > 2000) {
                stream.textContent = "..." + stream.textContent.slice(-1800);
            }
        }
        stepsEl.scrollTop = stepsEl.scrollHeight;
        // 监控面板: 大屏实时输出 + token 累计 (按字符数粗估)
        const monStream = document.getElementById("mon-stream");
        if (monStream) {
            monStream.textContent += content;
            if (monStream.textContent.length > 4000) {
                monStream.textContent = "..." + monStream.textContent.slice(-3600);
            }
            monStream.scrollTop = monStream.scrollHeight;
        }
        aiopsMonitor.tokenCount += content.length;
        // 真实 usage 还没回来时, 用字符流粗估占位; usage 一到就被覆盖.
        if (!aiopsMonitor.hasRealUsage) {
            setText("mon-tokens", String(aiopsMonitor.tokenCount));
            setText("mon-tokens-detail", `~流字符 ${aiopsMonitor.tokenCount}`);
        }
    } else if (t === "usage") {
        // 后端 tool_runner 在每轮 LLM 末帧 emit, DeepSeek/DashScope 都通过
        // stream_options.include_usage / stream_usage=true 拿到真实 token.
        // 这里把多轮累加, 给 SRE 看真实成本.
        aiopsMonitor.hasRealUsage = true;
        aiopsMonitor.realInputTokens  += d.input_tokens  || 0;
        aiopsMonitor.realOutputTokens += d.output_tokens || 0;
        aiopsMonitor.realTotalTokens  += d.total_tokens  || 0;
        if (d.cache_hit_tokens != null)  aiopsMonitor.cacheHitTokens  += d.cache_hit_tokens;
        if (d.cache_miss_tokens != null) aiopsMonitor.cacheMissTokens += d.cache_miss_tokens;
        setText("mon-tokens", String(aiopsMonitor.realOutputTokens));
        const parts = [
            `输入 ${aiopsMonitor.realInputTokens}`,
            `输出 ${aiopsMonitor.realOutputTokens}`,
        ];
        if (aiopsMonitor.cacheHitTokens > 0 || aiopsMonitor.cacheMissTokens > 0) {
            parts.push(`缓存命中 ${aiopsMonitor.cacheHitTokens}`);
        }
        const detailEl = document.getElementById("mon-tokens-detail");
        if (detailEl) {
            detailEl.textContent = parts.join(" · ");
            detailEl.title = `合计 ${aiopsMonitor.realTotalTokens} tokens` +
                (d.model ? ` · ${d.model}` : "");
        }
        setText("mon-tokens-badge", "API 实测");
    } else if (t === "tool_call") {
        // 监控面板: 工具调用累计 + 流水列表
        aiopsMonitor.toolCount += 1;
        const ok = (d.success ?? d.ok) !== false;
        if (!ok) aiopsMonitor.toolFail += 1;
        setText("mon-tools", String(aiopsMonitor.toolCount));
        setText("feed-count", String(aiopsMonitor.toolCount));
        document.getElementById("feed-count").hidden = false;
        setText("mon-tools-fail", `失败 ${aiopsMonitor.toolFail}`);
        const feed = document.getElementById("mon-tool-feed");
        if (feed) {
            const row = document.createElement("div");
            const statusIcon = ok ? "✓" : "✗";
            const statusColor = ok ? "text-emerald-600" : "text-rose-600";
            const elapsed = d.elapsed_ms != null ? `${d.elapsed_ms}ms` : "";
            row.className = "flex items-center gap-2 px-2 py-1 rounded hover:bg-slate-50 border-b border-slate-100";
            row.innerHTML = `<span class="${statusColor} font-semibold">${statusIcon}</span>
                <span class="font-mono text-slate-700 truncate">${escapeHtml(d.name || "?")}</span>
                <span class="text-slate-400 ml-auto shrink-0">${escapeHtml(elapsed)}</span>`;
            feed.appendChild(row);
            feed.scrollTop = feed.scrollHeight;
        }
    } else if (t === "step_complete") {
        // 把之前 executing 的卡片收紧成 done + 替换为结果预览
        const iter = d.iteration || 0;
        let div = stepsEl.querySelector(`[data-step-iter="${iter}"]`);
        if (!div) {
            div = document.createElement("div");
            div.dataset.stepIter = String(iter);
            stepsEl.appendChild(div);
        }
        div.className = "step-item done";
        div.innerHTML = `<div class="font-semibold text-xs text-emerald-700 mb-1">✓ 步骤 ${escapeHtml(String(iter))}</div>
            <div class="text-xs text-slate-600 mb-1">${escapeHtml(d.step || "")}</div>
            <div class="text-xs text-slate-500 italic">${escapeHtml((d.result_preview || "").slice(0, 200))}</div>`;
        stepsEl.scrollTop = stepsEl.scrollHeight;
        statusEl.textContent = `已完成 ${d.iteration} 步`;
    } else if (t === "replan") {
        const div = document.createElement("div");
        div.className = "step-item executing";
        div.innerHTML = `<div class="text-xs" style="color:var(--accent)">Replanner 调整: 剩余 ${(d.plan || []).length} 步</div>`;
        stepsEl.appendChild(div);
        stepsEl.scrollTop = stepsEl.scrollHeight;
    } else if (t === "report") {
        enableReport(true);
        reportEl.innerHTML = renderMarkdown(d.report || "");
        statusEl.textContent = "报告已生成";
        setText("mon-stream-hint", "已完成");
    } else if (t === "tool_pending_approval") {
        showOutput("mon-tool-feed");
        // 工具被 ASK 路由阻塞, 等审批. 在工具流水里加一行黄色待批提示, 并把状态栏标黄
        const feed = document.getElementById("mon-tool-feed");
        if (feed) {
            const row = document.createElement("div");
            row.className = "flex items-center gap-2 px-2 py-1 border";
            row.style.borderLeft = "2px solid var(--st-pending)";
            row.dataset.approvalId = d.approval_id || "";
            row.innerHTML = `<span class="font-mono truncate" style="color:var(--text-secondary)">${escapeHtml(d.tool || "?")}</span>
                <span class="text-[10px] ml-auto shrink-0" style="color:var(--st-pending)">待审批</span>`;
            feed.appendChild(row);
            feed.scrollTop = feed.scrollHeight;
        }
        statusEl.textContent = `工具 ${d.tool || "?"} 待人工审批 (id=${d.approval_id || "?"}), 去顶栏"审批"处理`;
        // 抢一次审批列表刷新 (renderApprovalBell 会据数量给铃加红色强调)
        if (typeof loadApprovals === "function") loadApprovals();
    } else if (t === "tool_approval_resolved") {
        const feed = document.getElementById("mon-tool-feed");
        if (feed && d.approval_id) {
            const row = feed.querySelector(`[data-approval-id="${CSS.escape(d.approval_id)}"]`);
            if (row) {
                const ok = d.status === "approved";
                row.className = "flex items-center gap-2 px-2 py-1 border";
                row.style.borderLeft = `2px solid ${ok ? "var(--st-success)" : "var(--st-failed)"}`;
                const col = ok ? "var(--st-success)" : "var(--st-failed)";
                const icon = ok ? "✓" : "✗";
                row.innerHTML = `<span class="font-semibold" style="color:${col}">${icon}</span>
                    <span class="font-mono truncate" style="color:${col}">${escapeHtml(d.tool || "?")}</span>
                    <span class="text-[10px] ml-auto shrink-0" style="color:${col}">${escapeHtml(d.status || "?")}</span>`;
            }
        }
        if (typeof loadApprovals === "function") loadApprovals();
    } else if (t === "complete") {
        statusEl.textContent = "完成 ✓";
    } else if (t === "error") {
        enableReport(true, "错误信息");
        // 并发已满: 不是死路, 给一个"改为排队提交"的一键出口 (端到端打通排队体验)
        const limited = ev.stage === "concurrency_limited" || /并发|稍后重试|排队/.test(ev.message || "");
        const friendly = friendlyAiopsError(ev);
        reportEl.innerHTML =
            `<p style="color:var(--st-failed)">${escapeHtml(friendly.title)}</p>` +
            (friendly.detail ? `<p class="text-xs mt-2 whitespace-pre-wrap" style="color:var(--text-muted)">${escapeHtml(friendly.detail)}</p>` : "") +
            (limited ? `<button id="aiops-fallback-queue" class="mt-2 px-3 py-1.5 text-xs text-white" style="background:var(--accent)">改为排队提交</button>` : "");
        statusEl.textContent = "失败 ✗";
        if (limited) {
            const btn = document.getElementById("aiops-fallback-queue");
            if (btn) btn.addEventListener("click", () => {
                const q = document.getElementById("aiops-query").value.trim();
                if (q && !document.getElementById("aiops-start").disabled) {
                    document.querySelector('[data-aiops-submit-mode="queue"]').click();
                    submitAiopsToQueue(q);
                }
            });
        }
    }
}

function friendlyAiopsError(ev) {
    const msg = ev?.message || "";
    const data = ev?.data || {};
    const raw = [msg, data.error_type, data.error, data.detail].filter(Boolean).join("\n");
    if (/402|Insufficient Balance|余额不足|quota|额度不足/i.test(raw)) {
        return {
            title: "模型调用失败：账号余额或额度不足",
            detail: "请检查 .env 中配置的模型 API Key 对应账号是否还有余额，或切换到可用的模型/Key 后重新启动服务。",
        };
    }
    if (/401|unauthorized|invalid api key|api key/i.test(raw)) {
        return {
            title: "模型调用失败：API Key 无效或未授权",
            detail: "请检查 .env 中的 DASHSCOPE_API_KEY / DEEPSEEK_API_KEY 等模型配置。",
        };
    }
    return { title: `错误: ${msg}`, detail: "" };
}

