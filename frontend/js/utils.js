// ============================================================
// 通用工具: SSE 消费、HTML 转义、极简 Markdown、DOM/时间辅助
// ============================================================

export async function consumeSSE(response, onEvent) {
    if (!response.ok) {
        const text = await response.text().catch(() => "");
        throw new Error(`HTTP ${response.status}: ${text.slice(0, 200)}`);
    }
    if (!response.body) {
        throw new Error("浏览器不支持 ReadableStream");
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    // SSE 标准支持 \r\n / \n / \r 三种分隔, 这里全兼容
    const blockSplit = /\r?\n\r?\n|\n\n/;
    const lineSplit = /\r?\n/;

    while (true) {
        const { done, value } = await reader.read();
        if (done) {
            // 处理最后剩下的 buffer
            if (buffer.trim()) parseBlock(buffer);
            break;
        }
        buffer += decoder.decode(value, { stream: true });

        // 切出所有完整的 event block
        let parts = buffer.split(blockSplit);
        buffer = parts.pop();  // 最后一段可能不完整, 留到下次
        for (const block of parts) parseBlock(block);
    }

    function parseBlock(block) {
        for (const line of block.split(lineSplit)) {
            if (line.startsWith("data:")) {
                const payload = line.slice(5).trim();
                if (!payload) continue;
                try {
                    onEvent(JSON.parse(payload));
                } catch (e) {
                    console.warn("[SSE] JSON parse error:", payload, e);
                }
            }
        }
    }
}

export function escapeHtml(s) {
    if (s == null) return "";
    return String(s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

// 只在正文中解析行内标记，用户和模型的 HTML 都按纯文本处理。
function inlineMarkdown(text) {
    return escapeHtml(text).replace(/`([^`\n]+)`|\*\*([^*\n]+)\*\*/g, (_, code, bold) =>
        code !== undefined ? `<code>${code}</code>`
            : `<strong>${bold.replace(/`([^`]+)`/g, "<code>$1</code>")}</strong>`
    );
}

// 按块渲染，代码内容不再经过标题、列表和换行替换。流式输出尚未闭合的围栏也按代码展示。
export function renderMarkdown(md, { copyCode = false } = {}) {
    if (!md) return "";
    const lines = String(md).replace(/\r\n?/g, "\n").split("\n");
    const blocks = [];
    let paragraph = [];
    function flushParagraph() {
        if (!paragraph.length) return;
        blocks.push(`<p>${paragraph.map(inlineMarkdown).join("<br>")}</p>`);
        paragraph = [];
    }

    const listItem = /^\s*(?:[-*+]|(\d{1,9})[.)])\s+(.+)$/;
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        const fence = line.match(/^\s*(`{3,}|~{3,})([^`~]*)$/);
        const heading = line.match(/^\s*(#{1,6})\s+(.+)$/);
        const item = line.match(listItem);
        if (line.trim() && !fence && !heading && !item) {
            paragraph.push(line);
            continue;
        }
        flushParagraph();
        if (fence) {
            const marker = fence[1];
            const code = [];
            while (++i < lines.length) {
                const end = lines[i].trim();
                if (end.startsWith(marker) && /^(?:`+|~+)$/.test(end)) break;
                code.push(lines[i]);
            }
            const pre = `<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`;
            if (copyCode) {
                const language = escapeHtml(fence[2].trim().split(/\s+/, 1)[0] || "代码");
                blocks.push(`<div class="chat-code"><div class="code-toolbar"><span>${language}</span>
                    <button type="button" class="copy-code"><svg aria-hidden="true"><use href="/icons.svg#copy"/></svg><span>复制代码</span></button>
                </div>${pre}</div>`);
            } else {
                blocks.push(pre);
            }
        } else if (heading) {
            const tag = `h${heading[1].length}`;
            blocks.push(`<${tag}>${inlineMarkdown(heading[2])}</${tag}>`);
        } else if (item) {
            const ordered = Boolean(item[1]);
            const tag = ordered ? "ol" : "ul";
            const start = ordered && item[1] !== "1" ? ` start="${item[1]}"` : "";
            const rows = [item[2]];
            while (i + 1 < lines.length) {
                const next = lines[i + 1].match(listItem);
                if (!next || Boolean(next[1]) !== ordered) break;
                rows.push(next[2]);
                i++;
            }
            blocks.push(`<${tag}${start}>${rows.map(row => `<li>${inlineMarkdown(row)}</li>`).join("")}</${tag}>`);
        }
    }
    flushParagraph();
    return blocks.join("");
}

export function setText(id, v) {
    const el = document.getElementById(id);
    if (el) el.textContent = v;
}

export function timeAgo(iso) {
    if (!iso) return "—";
    const t = new Date(iso).getTime();
    if (!t || isNaN(t)) return "—";
    const diff = (Date.now() - t) / 1000;
    if (diff < 0) return "刚刚";
    if (diff < 60) return `${Math.floor(diff)} 秒前`;
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    return `${Math.floor(diff / 86400)} 天前`;
}

export function formatDuration(startIso, endIso) {
    if (!startIso || !endIso) return "—";
    const ms = new Date(endIso).getTime() - new Date(startIso).getTime();
    if (isNaN(ms) || ms < 0) return "—";
    if (ms < 1000) return `${ms}ms`;
    if (ms < 60000) return `${(ms / 1000).toFixed(1)}s`;
    const m = Math.floor(ms / 60000);
    const s = Math.floor((ms % 60000) / 1000);
    return `${m}m ${s}s`;
}
