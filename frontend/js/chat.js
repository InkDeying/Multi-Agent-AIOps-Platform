import { API, getChatSessionId, safeHttpUrl } from "./config.js";
import { loadIncidents, selectIncidentTask } from "./incidents.js";
import { consumeSSE, escapeHtml, renderMarkdown } from "./utils.js";

// ============================================================
// RAG Chat
// ============================================================
const chatInput = document.getElementById("chat-input");
const chatSend = document.getElementById("chat-send");
const chatMessages = document.getElementById("chat-messages");
const chatWebToggle = document.getElementById("chat-web-toggle");
const chatWebState = document.getElementById("chat-web-state");
const chatMcpToggle = document.getElementById("chat-mcp-toggle");
const chatMcpState = document.getElementById("chat-mcp-state");
function bindChatToggle(button, label, enabled) {
    function render() {
        button.setAttribute("aria-pressed", enabled);
        label.textContent = enabled ? "开" : "关";
    }
    button.addEventListener("click", () => {
        enabled = !enabled;
        render();
    });
    render();
    return () => enabled;
}
const chatWebEnabled = bindChatToggle(chatWebToggle, chatWebState, false);
const chatMcpEnabled = bindChatToggle(chatMcpToggle, chatMcpState, true);
document.querySelectorAll(".suggestions button").forEach((button) => {
    button.addEventListener("click", () => {
        chatInput.value = button.textContent;
        chatInput.focus();
    });
});

// 回答在流式生成时会重绘，复制事件只绑定一次。直接读取 code，避免复制语言、按钮和视觉换行。
chatMessages.addEventListener("click", async (event) => {
    const button = event.target.closest(".copy-code");
    if (!button) return;
    const code = button.closest(".chat-code").querySelector("code");
    const label = button.querySelector("span");
    try {
        await navigator.clipboard.writeText(code.textContent);
        label.textContent = "已复制";
    } catch {
        window.getSelection()?.selectAllChildren(code);
        label.textContent = "请手动复制";
    }
    setTimeout(() => { label.textContent = "复制代码"; }, 1800);
});

chatSend.addEventListener("click", sendChat);
chatInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendChat();
    }
});

async function sendChat() {
    const question = chatInput.value.trim();
    if (!question || chatSend.disabled) return;
    chatInput.value = "";

    appendChatMsg("user", question);
    const progressBox = appendChatProgress();
    const thinkingBubble = appendThinkingBubble();
    thinkingBubble.wrap.style.display = "none"; // 等有 reasoning 再显
    const assistantBubble = appendChatMsg("assistant", "");
    assistantBubble.parentElement.style.display = "none"; // 等第一个 token 再显
    chatSend.disabled = true;

    try {
        const resp = await fetch(`${API}/chat/stream`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                session_id: getChatSessionId(),
                question,
                web_search: chatWebEnabled(),
                mcp_tools: chatMcpEnabled(),
            }),
        });

        let buf = "";
        let thinkBuf = "";
        let tokenStarted = false;
        let thinkingStarted = false;
        await consumeSSE(resp, (ev) => {
            if (ev.type === "progress") {
                appendChatProgressRow(progressBox, ev);
            } else if (ev.type === "thinking") {
                if (!thinkingStarted) {
                    thinkingStarted = true;
                    thinkingBubble.wrap.style.display = "";
                }
                thinkBuf += ev.content;
                thinkingBubble.content.textContent = thinkBuf;
                const container = document.getElementById("chat-messages");
                container.scrollTop = container.scrollHeight;
            } else if (ev.type === "token") {
                if (!tokenStarted) {
                    tokenStarted = true;
                    finalizeChatProgress(progressBox);
                    // 答案开始时把思考气泡自动折叠 (仍可点开)
                    if (thinkingStarted) collapseThinkingBubble(thinkingBubble);
                    assistantBubble.parentElement.style.display = "";
                }
                const nearBottom = chatMessages.scrollHeight - chatMessages.scrollTop - chatMessages.clientHeight < 60;
                buf += ev.content;
                assistantBubble.innerHTML = renderMarkdown(buf, { copyCode: true });
                if (nearBottom) chatMessages.scrollTop = chatMessages.scrollHeight;
            } else if (ev.type === "error") {
                finalizeChatProgress(progressBox, true);
                assistantBubble.parentElement.style.display = "";
                assistantBubble.innerHTML = `<span class="text-red-500">错误: ${escapeHtml(ev.message)}</span>`;
            }
        });
        if (!tokenStarted && !assistantBubble.textContent) {
            finalizeChatProgress(progressBox, true);
            assistantBubble.parentElement.style.display = "";
            assistantBubble.textContent = "本次未收到回答，请稍后重试。";
        }
        if (!thinkingStarted) {
            thinkingBubble.wrap.remove();
        }
    } catch (e) {
        finalizeChatProgress(progressBox, true);
        assistantBubble.parentElement.style.display = "";
        assistantBubble.innerHTML = `<span class="text-red-500">网络错误: ${escapeHtml(e.message)}</span>`;
    } finally {
        chatSend.disabled = false;
        chatInput.focus();
    }
}

// --- RAG Chat 思考过程气泡 (qwen3/qwen-plus-latest 等支持 thinking 的模型才会有) ---
function appendThinkingBubble() {
    const container = document.getElementById("chat-messages");
    const wrap = document.createElement("div");
    wrap.className = "flex justify-start";
    wrap.innerHTML = `
      <div class="rag-thinking bg-slate-50 border border-slate-200 rounded-lg px-3 py-2 text-xs text-slate-500 max-w-[85%] space-y-1">
        <button class="rag-thinking-head flex items-center gap-1.5 cursor-pointer select-none" aria-expanded="true">
          <span class="font-medium text-slate-600">思考过程</span>
          <span class="rag-thinking-toggle ml-auto text-[10px] text-slate-400">▼ 收起</span>
        </button>
        <pre class="rag-thinking-content whitespace-pre-wrap font-sans text-[11px] leading-relaxed text-slate-500 max-h-48 overflow-auto"></pre>
      </div>`;
    container.appendChild(wrap);
    container.scrollTop = container.scrollHeight;

    const box = wrap.querySelector(".rag-thinking");
    const content = wrap.querySelector(".rag-thinking-content");
    const head = wrap.querySelector(".rag-thinking-head");
    const toggle = wrap.querySelector(".rag-thinking-toggle");
    head.addEventListener("click", () => {
        const hidden = content.classList.toggle("hidden");
        head.setAttribute("aria-expanded", !hidden);
        toggle.textContent = hidden ? "▶ 展开" : "▼ 收起";
    });
    return { wrap, box, content, head, toggle };
}

function collapseThinkingBubble(bundle) {
    if (!bundle || !bundle.content) return;
    bundle.content.classList.add("hidden");
    bundle.head.setAttribute("aria-expanded", false);
    if (bundle.toggle) bundle.toggle.textContent = "▶ 展开";
}

// --- RAG Chat 进度条 (类似 AIOps 步骤卡片) ---
function appendChatProgress() {
    const container = document.getElementById("chat-messages");
    const wrap = document.createElement("div");
    wrap.className = "flex justify-start";
    wrap.innerHTML = `
      <div class="rag-progress border px-3 py-2 text-xs text-slate-600 space-y-1 max-w-[85%]" style="background: var(--surface-alt);">
        <div class="rag-progress-head font-medium flex items-center gap-2" style="color: var(--accent);">
          <span class="rag-spinner status-dot is-running inline-block"></span>
          <span>正在检索并生成回答…</span>
        </div>
        <div class="rag-progress-rows space-y-0.5"></div>
      </div>`;
    container.appendChild(wrap);
    container.scrollTop = container.scrollHeight;
    return wrap.querySelector(".rag-progress");
}

function appendChatProgressRow(box, ev) {
    if (!box) return;
    const rows = box.querySelector(".rag-progress-rows");
    const icon = iconForRagStage(ev.stage);
    const elapsed = Number.isFinite(ev.elapsed_ms) && ev.elapsed_ms > 0
        ? `<span class="ml-1 text-[10px] text-indigo-500">${ev.elapsed_ms}ms</span>`
        : "";

    const detailsHtml = renderRagStageDetails(ev.stage, ev.data || {});
    const hasDetails = !!detailsHtml;

    const row = document.createElement("div");
    row.className = "rag-progress-row";

    const headLine = document.createElement(hasDetails ? "button" : "div");
    headLine.className = "flex items-center gap-1.5 flex-wrap" + (hasDetails ? " cursor-pointer hover:bg-indigo-100/40 rounded px-0.5 -mx-0.5" : "");
    headLine.innerHTML = `
      <span class="shrink-0">${icon}</span>
      <span class="text-slate-700 font-medium">${escapeHtml(ev.label || ev.stage || "")}</span>
      ${ev.detail ? `<span class="text-slate-400 truncate">${escapeHtml(ev.detail)}</span>` : ""}
      ${elapsed}
      ${hasDetails ? `<span class="rag-toggle text-[10px] text-indigo-500 ml-auto select-none">▶ 详情</span>` : ""}`;
    row.appendChild(headLine);

    if (hasDetails) {
        headLine.setAttribute("aria-expanded", false);
        const panel = document.createElement("div");
        panel.className = "rag-details mt-1 ml-5 hidden text-[11px] text-slate-600 bg-white border border-indigo-100 rounded p-2 space-y-1";
        panel.innerHTML = detailsHtml;
        row.appendChild(panel);
        headLine.addEventListener("click", () => {
            const opened = !panel.classList.contains("hidden");
            panel.classList.toggle("hidden");
            headLine.setAttribute("aria-expanded", !opened);
            const tog = headLine.querySelector(".rag-toggle");
            if (tog) tog.textContent = opened ? "▶ 详情" : "▼ 收起";
        });
    }

    rows.appendChild(row);
    const container = document.getElementById("chat-messages");
    container.scrollTop = container.scrollHeight;
}

function renderRagStageDetails(stage, data) {
    if (!data || typeof data !== "object") return "";
    if (stage === "rewrite_done") {
        const orig = data.original || "";
        const rew = data.rewritten || "";
        if (!orig && !rew) return "";
        return `
          <div><span class="text-slate-400">原始:</span> ${escapeHtml(orig)}</div>
          <div><span class="text-slate-400">改写:</span> ${escapeHtml(rew)}</div>`;
    }
    if (stage === "retrieve_done") {
        const hits = Array.isArray(data.hits) ? data.hits : [];
        if (!hits.length) return `<div class="text-slate-400">无命中片段</div>`;
        const meta = `<div class="text-slate-400 mb-1">top_k=${data.top_k ?? "?"} · candidate_k=${data.candidate_k ?? "?"} · ${escapeHtml(data.mode || data.pipeline || "")}</div>`;
        const items = hits.map((h, i) => {
            const score = (h.score !== null && h.score !== undefined) ? `<span class="text-emerald-600">score ${h.score}</span>` : "";
            const chap = h.chapter ? ` · 章节: ${escapeHtml(h.chapter)}` : "";
            return `
              <div class="border-l-2 border-indigo-200 pl-2">
                <div class="font-medium text-slate-700">${i + 1}. ${escapeHtml(h.source || "未知")} ${score}${chap}</div>
                <div class="text-slate-500">${escapeHtml(h.preview || "")}</div>
              </div>`;
        }).join("");
        return meta + items;
    }
    if (stage === "web_done") {
        const results = Array.isArray(data.results) ? data.results : [];
        if (!results.length) {
            const reason = data.skip_reason || "未触发联网";
            return `<div class="text-slate-400">${escapeHtml(reason)}</div>`;
        }
        const meta = data.provider ? `<div class="text-slate-400 mb-1">provider=${escapeHtml(data.provider)}</div>` : "";
        const items = results.map((r, i) => {
            const rawUrl = r.url || "";
            const safeUrl = safeHttpUrl(rawUrl);
            const titleEsc = escapeHtml(r.title || "(无标题)");
            const titleHtml = safeUrl
                ? `<a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="text-indigo-600 hover:underline">${titleEsc}</a>`
                : titleEsc;
            return `
              <div class="border-l-2 border-emerald-200 pl-2">
                <div class="font-medium">${i + 1}. ${titleHtml}</div>
                ${rawUrl ? `<div class="text-[10px] text-slate-400 break-all">${escapeHtml(rawUrl)}</div>` : ""}
                <div class="text-slate-500">${escapeHtml(r.snippet || "")}</div>
              </div>`;
        }).join("");
        return meta + items;
    }
    if (stage === "stats") {
        return `
          <div>模型: <span class="font-medium">${escapeHtml(data.model || "?")}</span></div>
          <div>输入 tokens: <span class="font-medium">${data.input_tokens ?? 0}</span></div>
          <div>输出 tokens: <span class="font-medium">${data.output_tokens ?? 0}</span></div>
          <div>合计 tokens: <span class="font-medium">${data.total_tokens ?? 0}</span></div>
          <div>生成耗时: <span class="font-medium">${data.llm_ms ?? 0} ms</span></div>
          <div>总耗时: <span class="font-medium">${data.total_ms ?? 0} ms</span></div>
          <div>回答字数: <span class="font-medium">${data.answer_chars ?? 0}</span></div>
          ${data.tools_enabled ? '<div class="text-emerald-600">工具回合: 已启用</div>' : ''}`;
    }
    if (stage === "llm_start") {
        const tools = Array.isArray(data.tools) ? data.tools : [];
        if (data.tools_enabled && tools.length) {
            const chips = tools.map(name => `<span class="inline-block px-1.5 py-0.5 mr-1 mb-1 font-mono text-[10px] border" style="background: var(--surface-alt); color: var(--text-secondary); border-color: var(--hairline);">${escapeHtml(name)}</span>`).join("");
            return `
              <div class="text-slate-500 mb-1">模型: <span class="font-medium">${escapeHtml(data.model || "?")}</span></div>
              <div class="text-slate-500 mb-1">已为模型启用 ${tools.length} 个只读工具, 模型可按需自主调用:</div>
              <div class="flex flex-wrap">${chips}</div>`;
        }
        return `<div class="text-slate-500">模型: <span class="font-medium">${escapeHtml(data.model || "?")}</span> · 工具回合: 未启用</div>`;
    }
    if (stage === "tool_call") {
        const ok = (data.status || "").toLowerCase() === "ok";
        const statusColor = ok ? "text-emerald-600" : "text-rose-600";
        const statusIcon = ok ? "✓" : "✗";
        return `
          <div>工具: <span class="font-mono text-slate-700">${escapeHtml(data.name || "?")}</span></div>
          <div>状态: <span class="${statusColor} font-medium">${statusIcon} ${escapeHtml(data.status || "?")}</span></div>
          <div>耗时: <span class="font-medium">${data.elapsed_ms ?? 0} ms</span></div>
          <div>输出: <span class="font-medium">${data.result_chars ?? 0} 字符</span></div>
          ${data.read_only === false ? '<div class="text-amber-600">⚠ 非只读工具</div>' : ''}`;
    }
    return "";
}

function finalizeChatProgress(box, failed = false) {
    if (!box) return;
    const head = box.querySelector(".rag-progress-head");
    if (head) {
        head.innerHTML = failed
            ? `<span class="text-red-500">✗ 检索流程中断</span>`
            : `<span class="text-emerald-600">✓ 检索流程完成</span>`;
    }
}

function iconForRagStage(stage) {
    // 极简: 进度行已有文字标签, 这里只用单色 done/进行中 标记, 不用 emoji.
    switch (stage) {
        case "rewrite_done":
        case "retrieve_done":
        case "web_done":
        case "stats":        return "·";
        default:             return "·";
    }
}

function appendChatMsg(role, content) {
    const container = document.getElementById("chat-messages");
    // 清掉初始提示
    document.getElementById("chat-welcome")?.remove();

    const wrap = document.createElement("div");
    wrap.className = "flex " + (role === "user" ? "justify-end" : "justify-start");
    const bubble = document.createElement("div");
    bubble.className = role === "user" ? "chat-msg user" : "chat-msg assistant prose";
    bubble.textContent = content;
    wrap.appendChild(bubble);
    container.appendChild(wrap);
    container.scrollTop = container.scrollHeight;
    return bubble;
}


// ============================================================
// Chat → Incident 升级按钮
// ============================================================
const chatEscalateBtn = document.getElementById("chat-escalate");
if (chatEscalateBtn) {
    chatEscalateBtn.addEventListener("click", async () => {
        let query = (chatInput.value || "").trim();
        if (!query) {
            // 用最近一条用户消息作为升级内容
            const lastUser = Array.from(document.querySelectorAll("#chat-messages .chat-msg.user")).pop();
            query = lastUser ? lastUser.textContent.trim() : "";
        }
        if (!query) {
            alert("先在输入框写一句话, 或先提问过一次再点升级");
            return;
        }
        chatEscalateBtn.disabled = true;
        const origText = chatEscalateBtn.textContent;
        chatEscalateBtn.textContent = "升级中...";
        try {
            const r = await fetch(`${API}/incidents/from_chat`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    session_id: getChatSessionId(),
                    query,
                    title: query.slice(0, 60),
                    severity: "warning",
                    diagnosis_mode: "fast",
                }),
            });
            if (!r.ok) {
                const txt = await r.text().catch(() => "");
                throw new Error(`HTTP ${r.status}: ${txt.slice(0, 200)}`);
            }
            const data = await r.json();
            chatEscalateBtn.textContent = "已升级 ✓";
            // 自动跳事件中心 + 选中新任务
            const incTab = document.querySelector('[data-tab="incidents"]');
            if (incTab) incTab.click();
            // 给 worker 写入流的几秒缓冲, 然后选中
            setTimeout(async () => {
                await loadIncidents();
                if (data.task_id) selectIncidentTask(data.task_id);
            }, 800);
        } catch (e) {
            chatEscalateBtn.textContent = "失败";
            alert(`升级失败: ${e.message}`);
        } finally {
            setTimeout(() => {
                chatEscalateBtn.disabled = false;
                chatEscalateBtn.textContent = origText;
            }, 2500);
        }
    });
}
