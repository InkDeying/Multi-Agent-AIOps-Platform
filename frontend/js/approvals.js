import { API, clearAdminTokenOnError, getAdminToken } from "./config.js";
import { escapeHtml, timeAgo } from "./utils.js";

// ============================================================
// 审批 (Approval) Inbox
// ============================================================
const approvals = { items: [], available: true, pollTimer: null };

export async function loadApprovals() {
    try {
        const r = await fetch(`${API}/approvals/pending?limit=50`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = await r.json();
        approvals.items = data.items || [];
        approvals.available = data.available !== false;
        renderApprovalBell();
        renderApprovalList();
    } catch (e) {
        approvals.available = false;
        renderApprovalBell();
        document.getElementById("approval-list").textContent = "审批服务暂不可用，请稍后刷新。";
    }
}

export function renderApprovalBell() {
    const bell = document.getElementById("approval-bell");
    const badge = document.getElementById("approval-badge");
    if (!bell || !badge) return;
    if (!approvals.available) {
        bell.classList.add("hidden");
        return;
    }
    bell.classList.remove("hidden");
    const n = approvals.items.length;
    if (n > 0) {
        badge.classList.remove("hidden");
        badge.textContent = String(n);
        bell.classList.add("has-pending");   // 静态红色强调, 取代抖动
    } else {
        badge.classList.add("hidden");
        bell.classList.remove("has-pending");
    }
}

function renderApprovalList() {
    const el = document.getElementById("approval-list");
    if (!el) return;
    const items = approvals.items || [];
    if (!items.length) {
        el.innerHTML = `<div class="text-slate-400 italic text-center py-6">无待审批请求</div>`;
        return;
    }
    el.innerHTML = "";
    items.forEach((a) => {
        const card = document.createElement("div");
        card.className = "approval-card";
        const argsPreview = a.tool_args && Object.keys(a.tool_args).length
            ? `<pre class="bg-white/60 border border-amber-200 rounded p-1.5 text-[10px] font-mono mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all">${escapeHtml(JSON.stringify(a.tool_args, null, 2))}</pre>`
            : "";
        card.innerHTML = `
            <div class="flex items-center justify-between mb-1">
                <span class="approval-tool">${escapeHtml(a.tool_name || "?")}</span>
                <span class="text-[10px] text-amber-700">${timeAgo(a.created_at)} · expires ${escapeHtml(a.expires_at || "")}</span>
            </div>
            <div class="text-amber-900 text-[11px] mb-1">${escapeHtml(a.reason || "(无原因)")}</div>
            ${a.impact_summary ? `<div class="text-[10px] text-amber-700 mb-1">影响: ${escapeHtml(a.impact_summary)}</div>` : ""}
            ${a.task_id ? `<div class="text-[10px] text-slate-500 font-mono">task: ${escapeHtml(a.task_id)}</div>` : ""}
            ${argsPreview}
            <div class="approval-actions">
                <button data-approve="${escapeHtml(a.id)}" class="approval-btn approval-btn-allow">批准 ✓</button>
                <button data-deny="${escapeHtml(a.id)}" class="approval-btn approval-btn-deny">拒绝 ✗</button>
            </div>`;
        el.appendChild(card);
    });
    el.querySelectorAll("[data-approve]").forEach((b) => b.addEventListener("click", () => decideApproval(b.dataset.approve, "approved")));
    el.querySelectorAll("[data-deny]").forEach((b) => b.addEventListener("click", () => decideApproval(b.dataset.deny, "denied")));
}

async function decideApproval(reqId, decision) {
    const reason = decision === "denied" ? prompt("拒绝原因 (可空)") : "";
    if (reason === null) return;
    try {
        const r = await fetch(`${API}/approvals/${encodeURIComponent(reqId)}/decide`, {
            method: "POST",
            headers: { "Content-Type": "application/json", "X-Admin-Token": getAdminToken() },
            body: JSON.stringify({ decision, decided_by: "web-user", reason }),
        });
        if (!r.ok) {
            clearAdminTokenOnError(r.status);
            const txt = await r.text().catch(() => "");
            throw new Error(`HTTP ${r.status}: ${txt.slice(0, 120)}`);
        }
        await loadApprovals();
    } catch (e) {
        alert(`决策失败: ${e.message}`);
    }
}

// 铃 / 关闭 / 手动刷新 事件
const bellEl = document.getElementById("approval-bell");
const panelEl = document.getElementById("approval-panel");
const panelCloseEl = document.getElementById("approval-close");
const panelRefreshEl = document.getElementById("approval-refresh");
if (bellEl) {
    bellEl.addEventListener("click", () => {
        if (!panelEl) return;
        panelEl.showModal();
        loadApprovals();
    });
}
if (panelCloseEl) panelCloseEl.addEventListener("click", () => panelEl?.close());
if (panelRefreshEl) panelRefreshEl.addEventListener("click", loadApprovals);

// 全局轮询 (每 10s, 比 incidents 慢, 因为不在所有 tab 都重要)
export function startApprovalPolling() {
    if (approvals.pollTimer) clearInterval(approvals.pollTimer);
    approvals.pollTimer = setInterval(loadApprovals, 10000);
    loadApprovals();
}
