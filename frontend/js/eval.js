import { API } from "./config.js";
import { escapeHtml } from "./utils.js";

// ============================================================
// 评估面板 (Documents Tab 内嵌)
// ============================================================
const evalState = { items: [], selectedName: null };

export async function loadEvalReports() {
    const list = document.getElementById("eval-list");
    if (!list) return;
    try {
        const r = await fetch(`${API}/eval/reports?limit=30`);
        const data = await r.json();
        evalState.items = data.items || [];
        if (!evalState.items.length) {
            list.textContent = data.note || "暂无报告";
            return;
        }
        list.innerHTML = "";
        evalState.items.forEach((rep) => {
            const card = document.createElement("button");
            card.className = `eval-card ${evalState.selectedName === rep.name ? "selected" : ""}`;
            card.dataset.name = rep.name;
            const s = rep.summary || {};
            let metrics = "";
            if (rep.mode === "retrieval") {
                const tags = [
                    `hit@${s.k || "?"}=${(s.hit_at_k != null ? s.hit_at_k.toFixed(3) : "—")}`,
                    `mrr=${(s.mrr_at_k != null ? s.mrr_at_k.toFixed(3) : "—")}`,
                    `recall=${(s.recall_at_k != null ? s.recall_at_k.toFixed(3) : "—")}`,
                ];
                metrics = tags.map((t) => `<span class="eval-metric">${escapeHtml(t)}</span>`).join("");
            } else if (rep.mode === "ragas") {
                const tags = [
                    `faith=${(s.faithfulness != null ? s.faithfulness.toFixed(3) : "—")}`,
                    `rel=${(s.answer_relevancy != null ? s.answer_relevancy.toFixed(3) : "—")}`,
                    `cprec=${(s.context_precision != null ? s.context_precision.toFixed(3) : "—")}`,
                    `crecall=${(s.context_recall != null ? s.context_recall.toFixed(3) : "—")}`,
                ];
                metrics = tags.map((t) => `<span class="eval-metric">${escapeHtml(t)}</span>`).join("");
            }
            card.innerHTML = `
                <div class="flex items-center justify-between mb-1">
                    <span class="font-semibold text-slate-700 uppercase text-[10px] tracking-wider">${escapeHtml(rep.mode)}</span>
                    <span class="text-[10px] text-slate-400">${escapeHtml(rep.generated_at || "")}</span>
                </div>
                <div class="text-[10px] text-slate-400 mb-1">${rep.summary?.rows || 0} 题 · ${(rep.summary?.elapsed_sec || 0).toFixed(1)}s</div>
                <div>${metrics}</div>`;
            card.addEventListener("click", () => loadEvalReport(rep.name));
            list.appendChild(card);
        });
    } catch (e) {
        list.innerHTML = `<div class="text-rose-500 text-xs">加载失败: ${escapeHtml(e.message)}</div>`;
    }
}

async function loadEvalReport(name) {
    evalState.selectedName = name;
    document.querySelectorAll(".eval-card").forEach((c) => c.classList.toggle("selected", c.dataset.name === name));
    const detail = document.getElementById("eval-detail");
    detail.innerHTML = `<div class="text-slate-400 italic">加载中...</div>`;
    if (matchMedia("(max-width: 800px)").matches) detail.scrollIntoView({ block: "start" });
    try {
        const r = await fetch(`${API}/eval/reports/${encodeURIComponent(name)}`);
        const data = await r.json();
        if (evalState.selectedName !== name) return;
        let html = `<div class="font-semibold text-slate-700 mb-2">${escapeHtml(name)}</div>`;
        html += `<div class="text-slate-500 mb-3">mode=${data.mode} · 题量=${data.rows} · 用时=${(data.elapsed_sec || 0).toFixed(1)}s · 明细 ${data.details_count} 条</div>`;
        if (data.mode === "retrieval") {
            const metrics = [
                ["hit_at_k", data.hit_at_k],
                ["mrr_at_k", data.mrr_at_k],
                ["recall_at_k", data.recall_at_k],
            ];
            html += `<div class="space-y-1 mb-3">${metrics.map(([k, v]) => `<div>${k}: <span class="font-mono font-semibold ${gradeClass(v)}">${formatScore(v)}</span></div>`).join("")}</div>`;
            html += `<div class="text-slate-500 mb-2">配置: hybrid=${data.hybrid} · rerank=${data.rerank} · retrieve_k=${data.retrieve_k} · bm25_w=${data.bm25_weight} · rrf_k=${data.rrf_k}</div>`;
        } else if (data.mode === "ragas") {
            const av = data.averages || {};
            const oe = data.openevals_averages || {};
            const all = { ...av, ...oe };
            html += `<div class="grid grid-cols-2 gap-2 mb-3">${Object.entries(all).map(([k, v]) => `<div>${k}: <span class="font-mono font-semibold ${gradeClass(v)}">${formatScore(v)}</span></div>`).join("")}</div>`;
        }
        html += `<button id="eval-low" class="mt-2 px-3 py-1 text-xs text-white" style="background:var(--accent)">查看低分题</button>`;
        html += `<div id="eval-low-list" class="mt-3"></div>`;
        detail.innerHTML = html;
        const lowBtn = document.getElementById("eval-low");
        if (lowBtn) lowBtn.addEventListener("click", () => loadEvalLowScores(name, data.mode));
    } catch (e) {
        detail.innerHTML = `<div class="text-rose-500">加载失败: ${escapeHtml(e.message)}</div>`;
    }
}

async function loadEvalLowScores(name, mode) {
    const listEl = document.getElementById("eval-low-list");
    if (!listEl) return;
    listEl.innerHTML = `<div class="text-slate-400 italic text-xs">加载低分题...</div>`;
    const metric = mode === "ragas" ? "faithfulness" : "hit";
    try {
        const r = await fetch(`${API}/eval/reports/${encodeURIComponent(name)}/low-scores?metric=${metric}&threshold=0.5&limit=20`);
        const data = await r.json();
        const items = data.items || [];
        if (!items.length) {
            listEl.innerHTML = `<div class="text-emerald-600 text-xs">✓ 没有低于 0.5 的样本, 整体表现良好</div>`;
            return;
        }
        const rows = items.map((it) => {
            const q = it.question || it.query || "";
            const sc = typeof it.score === "object" ? JSON.stringify(it.score) : String(it.score);
            return `<div class="border-l-2 border-rose-400 pl-2 py-1">
                <div class="text-slate-700 font-medium text-[11px]">[${escapeHtml(String(it.scenario || ""))}] ${escapeHtml(q.slice(0, 120))}</div>
                <div class="text-rose-600 text-[10px] font-mono">score: ${escapeHtml(sc)}</div>
                ${it.answer ? `<div class="text-slate-500 text-[10px] mt-0.5">answer: ${escapeHtml(it.answer)}</div>` : ""}
            </div>`;
        }).join("");
        listEl.innerHTML = `<div class="space-y-1.5 max-h-[260px] overflow-y-auto">${rows}</div>`;
    } catch (e) {
        listEl.innerHTML = `<div class="text-rose-500 text-xs">加载失败: ${escapeHtml(e.message)}</div>`;
    }
}

function formatScore(v) {
    if (v == null) return "—";
    if (typeof v !== "number") return String(v);
    return v.toFixed(3);
}

function gradeClass(v) {
    if (v == null || typeof v !== "number") return "";
    if (v >= 0.8) return "text-emerald-700";
    if (v >= 0.5) return "text-amber-700";
    return "text-rose-700";
}

const evalRefreshBtn = document.getElementById("eval-refresh");
if (evalRefreshBtn) evalRefreshBtn.addEventListener("click", loadEvalReports);

