import { API } from "./config.js";
import { loadSkills } from "./skills.js";
import { startApprovalPolling } from "./approvals.js";
import { incOnTabEnter, incOnTabLeave } from "./incidents.js";
import { loadDocs } from "./documents.js";
import { loadEvalReports } from "./eval.js";
import { wikiOnTabEnter } from "./wiki.js";
import "./aiops.js";
import "./chat.js";

// 窄屏抽屉和桌面折叠栏共用一套导航，保留页面 DOM 及运行中的诊断。
const sidebar = document.getElementById("sidebar");
const toggle = document.getElementById("nav-toggle");
const scrim = document.getElementById("scrim");
const workspace = document.querySelector(".workspace");
const narrow = matchMedia("(max-width: 900px)");
const tabs = sidebar.querySelectorAll("[data-tab]");
const title = document.getElementById("page-title");

function setDrawer(open) {
    const wasOpen = !scrim.hidden;
    document.body.classList.toggle("drawer-open", open);
    sidebar.inert = narrow.matches && !open;
    workspace.inert = open;
    scrim.hidden = !open;
    toggle.setAttribute("aria-expanded", narrow.matches ? open : !document.body.classList.contains("compact"));
    if (open) sidebar.querySelector(".tab-active").focus();
    else if (wasOpen && narrow.matches) toggle.focus({ preventScroll: true });
}

toggle.addEventListener("click", () => {
    if (narrow.matches) return setDrawer(true);
    toggle.setAttribute("aria-expanded", !document.body.classList.toggle("compact"));
});
scrim.addEventListener("click", () => setDrawer(false));
document.getElementById("nav-close").addEventListener("click", () => setDrawer(false));
document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !scrim.hidden) setDrawer(false);
});
narrow.addEventListener("change", () => setDrawer(false));
setDrawer(false);

tabs.forEach((btn) => {
    btn.addEventListener("click", () => {
        if (!scrim.hidden) setDrawer(false);
        const tab = btn.dataset.tab;
        for (const item of tabs) {
            const active = item === btn;
            item.classList.toggle("tab-active", active);
            if (active) item.setAttribute("aria-current", "page");
            else item.removeAttribute("aria-current");
            document.getElementById(item.getAttribute("aria-controls")).classList.toggle("hidden", !active);
        }
        title.textContent = btn.title;
        document.title = `${btn.title} · AIOps`;
        document.getElementById("nav-group").textContent = ["documents", "wiki"].includes(tab) ? "知识管理" : "工作空间";
        window.scrollTo(0, 0);
        if (narrow.matches) title.focus({ preventScroll: true });
        if (tab === "documents") {
            loadDocs();
            loadEvalReports();
        }
        if (tab === "incidents") incOnTabEnter();
        else incOnTabLeave();
        if (tab === "wiki") wikiOnTabEnter();
    });
});

document.getElementById("guide-open").addEventListener("click", () => {
    if (!scrim.hidden) setDrawer(false);
    document.getElementById("guide-dialog").showModal();
});
document.querySelectorAll(".dialog-close").forEach((btn) => {
    btn.addEventListener("click", () => btn.closest("dialog").close());
});
document.querySelectorAll("dialog").forEach((dialog) => {
    dialog.addEventListener("click", (e) => {
        if (e.target === dialog) dialog.close();
    });
});

async function checkHealth() {
    const dot = document.getElementById("health-dot");
    const text = document.getElementById("health-text");
    try {
        const r = await fetch(`${API}/health/ready`);
        const { data } = await r.json();
        const state = data?.detail ?? data;
        const { mcp, milvus, postgres, redis_incident_queue: redis } = state?.dependencies || {};
        if (r.ok && state?.status === "ready") {
            const connected = mcp?.status === "ok";
            dot.className = connected ? "status-dot is-success" : "status-dot is-pending";
            text.textContent = connected ? `服务就绪 · MCP ${mcp.tools_count ?? 0} 个工具` : "服务就绪 · MCP 未连接";
        } else {
            dot.className = "status-dot is-failed";
            const down = Object.entries({ Milvus: milvus, Postgres: postgres, Redis: redis })
                .filter(([, dep]) => dep?.status === "down").map(([name]) => name);
            text.textContent = down.length ? `${down.join("、")} 不可用` : "服务未就绪";
        }
    } catch {
        dot.className = "status-dot is-failed";
        text.textContent = "服务不可达";
    }
}

checkHealth();
setInterval(checkHealth, 15000);
loadSkills();
startApprovalPolling();
