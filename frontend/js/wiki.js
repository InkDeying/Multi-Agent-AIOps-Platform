import { API } from "./config.js";
import { escapeHtml, renderMarkdown, setText, timeAgo } from "./utils.js";

// 渲染 wiki markdown: 在普通 markdown 基础上把 [[category/slug]] 渲染成可点击 chip
function renderWikiMarkdown(md) {
    if (!md) return "";
    const html = renderMarkdown(md);
    return html.replace(/\[\[([a-z0-9_\-]+)\/([a-z0-9_\-]+)\]\]/gi, (_, cat, slug) =>
        `<button class="wikilink" data-wiki-ref="${escapeHtml(cat)}/${escapeHtml(slug)}">[[${escapeHtml(cat)}/${escapeHtml(slug)}]]</button>`
    );
}

// ============================================================
// 经验库 (Wiki) Tab 控制器
// ============================================================
const wiki = { pages: [], selectedRef: null, cat: "all", loaded: false };

export async function wikiOnTabEnter() {
    if (wiki.loaded) return;
    wiki.loaded = true;
    await Promise.all([loadWikiOverview(), loadWikiPages(), loadWikiLog()]);
}

async function loadWikiOverview() {
    const line = document.getElementById("wiki-overview-line");
    try {
        const r = await fetch(`${API}/wiki/overview`);
        const data = await r.json();
        if (!data.enabled) {
            line.textContent = "Wiki 未启用 (WIKI_ENABLED=False)";
            return;
        }
        const pages = data.pages || {};
        line.textContent = `${(pages.patterns || 0)} 个故障模式 · ${(pages.services || 0)} 个服务页 · ${data.recall_enabled ? "召回开启" : "召回关闭"}`;
    } catch (e) {
        line.textContent = `加载失败: ${e.message}`;
    }
}

async function loadWikiPages() {
    const el = document.getElementById("wiki-pages");
    try {
        const r = await fetch(`${API}/wiki/pages?limit=300`);
        const data = await r.json();
        wiki.pages = data.items || [];
        renderWikiPageList();
    } catch (e) {
        el.innerHTML = `<span class="text-rose-500">加载失败: ${escapeHtml(e.message)}</span>`;
    }
}

function renderWikiPageList() {
    const el = document.getElementById("wiki-pages");
    if (!el) return;
    const filtered = wiki.pages.filter((p) => wiki.cat === "all" || p.category === wiki.cat);
    if (!filtered.length) {
        el.innerHTML = `<div class="text-slate-400 italic text-center py-6">无 wiki 页 (跑一次诊断自动 ingest)</div>`;
        return;
    }
    el.innerHTML = "";
    filtered.forEach((p) => {
        const card = document.createElement("button");
        card.className = `wiki-page-card ${wiki.selectedRef === p.ref ? "selected" : ""}`;
        card.dataset.ref = p.ref;
        const catTag = `<span class="wiki-cat-tag wiki-cat-${p.category}">${p.category}</span>`;
        const modified = p.modified_at ? timeAgo(p.modified_at) : "";
        card.innerHTML = `
            <div class="flex items-center gap-1 mb-0.5">
                ${catTag}
                <span class="font-semibold text-slate-700 truncate">${escapeHtml(p.slug)}</span>
            </div>
            <div class="text-slate-500 text-[11px] truncate">${escapeHtml(p.preview || "(空页)")}</div>
            <div class="text-slate-400 text-[10px] mt-0.5">${modified}</div>`;
        card.addEventListener("click", () => loadWikiPage(p.category, p.slug));
        el.appendChild(card);
    });
}

async function loadWikiPage(category, slug) {
    const ref = `${category}/${slug}`;
    wiki.selectedRef = ref;
    document.querySelectorAll(".wiki-page-card").forEach((c) => c.classList.toggle("selected", c.dataset.ref === ref));
    setText("wiki-page-title", ref);
    setText("wiki-page-meta", "");
    const content = document.getElementById("wiki-page-content");
    content.scrollTop = 0;
    if (matchMedia("(max-width: 800px)").matches) content.parentElement.scrollIntoView({ block: "start" });
    content.innerHTML = `<div class="text-slate-400 italic text-center py-8">加载中...</div>`;
    try {
        const r = await fetch(`${API}/wiki/pages/${encodeURIComponent(category)}/${encodeURIComponent(slug)}`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = await r.json();
        if (wiki.selectedRef !== ref) return;
        content.innerHTML = renderWikiMarkdown(data.content || "");
        setText("wiki-page-meta", `${data.size_bytes || 0} bytes · ${timeAgo(data.modified_at)}`);
        // 给所有 wikilink 接点击 → 跳转
        content.querySelectorAll(".wikilink").forEach((a) => {
            a.addEventListener("click", (e) => {
                e.preventDefault();
                const refStr = a.dataset.wikiRef || "";
                const [cat2, slug2] = refStr.split("/");
                if (cat2 && slug2) loadWikiPage(cat2, slug2);
            });
        });
    } catch (e) {
        content.innerHTML = `<div class="text-rose-500">加载失败: ${escapeHtml(e.message)}</div>`;
    }
}

async function loadWikiLog() {
    const el = document.getElementById("wiki-log");
    try {
        const r = await fetch(`${API}/wiki/log?limit=30`);
        const data = await r.json();
        const items = data.items || [];
        if (!items.length) {
            el.innerHTML = `<span class="italic">暂无 ingest 流水</span>`;
            return;
        }
        el.innerHTML = items.map((e) =>
            `<div><span class="text-indigo-500">${escapeHtml(e.date)}</span> ${escapeHtml(e.entry)}</div>`
        ).join("");
    } catch (e) {
        el.innerHTML = `<span class="text-rose-500">加载失败</span>`;
    }
}

// wiki cat 切换 & 刷新按钮
document.querySelectorAll("[data-wiki-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
        document.querySelectorAll("[data-wiki-cat]").forEach((b) => b.classList.remove("inc-chip-active"));
        btn.classList.add("inc-chip-active");
        wiki.cat = btn.dataset.wikiCat || "all";
        renderWikiPageList();
    });
});
const wikiRefreshBtn = document.getElementById("wiki-refresh");
if (wikiRefreshBtn) {
    wikiRefreshBtn.addEventListener("click", () => {
        wiki.loaded = false;
        wikiOnTabEnter();
    });
}

