// ============================================================
// Multi-Agent AIOps Platform - Frontend Entry (Native ES Module)
// ============================================================

import { API } from "./config.js";
import { loadSkills } from "./skills.js";
import { startApprovalPolling } from "./approvals.js";
import { incOnTabEnter, incOnTabLeave } from "./incidents.js";
import { loadDocs } from "./documents.js";
import { loadEvalReports } from "./eval.js";
import { wikiOnTabEnter } from "./wiki.js";
import "./aiops.js";
import "./chat.js";

// ---------- Tab 切换 ----------
document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("tab-active"));
        document.querySelectorAll(".tab-pane").forEach((p) => p.classList.add("hidden"));
        btn.classList.add("tab-active");
        const tab = btn.dataset.tab;
        document.getElementById(`tab-${tab}`).classList.remove("hidden");
        if (tab === "documents") {
            loadDocs();
            loadEvalReports();
        }
        if (tab === "incidents") incOnTabEnter();
        else incOnTabLeave();
        if (tab === "wiki") wikiOnTabEnter();
    });
});

// ---------- 健康检查 ----------
async function checkHealth() {
    try {
        const r = await fetch(`${API}/health/ready`);
        const data = await r.json();
        const ready = data?.data?.status === "ready";
        const mcpOk = data?.data?.dependencies?.mcp?.status === "ok";
        const dot = document.getElementById("health-dot");
        const text = document.getElementById("health-text");
        if (ready && mcpOk) {
            dot.className = "status-dot is-success";
            text.textContent = `就绪 · MCP ${data.data.dependencies.mcp.tools_count} 工具`;
        } else if (ready) {
            dot.className = "status-dot is-pending";
            text.textContent = "就绪 · MCP 未连";
        } else {
            dot.className = "status-dot is-failed";
            text.textContent = "Milvus 不可用";
        }
    } catch {
        document.getElementById("health-text").textContent = "服务不可达";
    }
}

checkHealth();
setInterval(checkHealth, 15000);
loadSkills();
startApprovalPolling();
