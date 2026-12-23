import { API, clearKbAdminTokenOnError, getKbAdminToken } from "./config.js";
import { escapeHtml } from "./utils.js";

// ============================================================
// 文档管理
// ============================================================
const uploadZone = document.getElementById("upload-zone");
const uploadInput = document.getElementById("upload-input");
const uploadResult = document.getElementById("upload-result");

uploadZone.addEventListener("click", () => uploadInput.click());
uploadInput.addEventListener("change", () => {
    const file = uploadInput.files[0];
    uploadInput.value = ""; // 上传失败后，重新选择同一文件也要触发 change。
    if (file) uploadFile(file);
});
uploadZone.addEventListener("dragover", (e) => { e.preventDefault(); uploadZone.classList.add("upload-dragover"); });
uploadZone.addEventListener("dragleave", () => uploadZone.classList.remove("upload-dragover"));
uploadZone.addEventListener("drop", (e) => {
    e.preventDefault();
    uploadZone.classList.remove("upload-dragover");
    if (e.dataTransfer.files[0]) uploadFile(e.dataTransfer.files[0]);
});
document.getElementById("docs-refresh").addEventListener("click", loadDocs);

async function uploadFile(file) {
    uploadResult.innerHTML = `<div style="color:var(--accent)">上传 ${escapeHtml(file.name)} ...</div>`;
    const formData = new FormData();
    formData.append("file", file);
    try {
        const r = await fetch(`${API}/documents/upload`, {
            method: "POST",
            headers: { "X-KB-Admin-Token": getKbAdminToken() },
            body: formData,
        });
        const data = await r.json().catch(() => null);
        if (!r.ok) {
            clearKbAdminTokenOnError(r.status);
            throw new Error(data?.detail || data?.message || `HTTP ${r.status}`);
        }
        if (data.code === "SUCCESS") {
            uploadResult.innerHTML = `<div class="text-emerald-600">✓ 已索引 ${data.data.chunks_indexed} 个 chunk (${data.data.bytes} bytes)</div>`;
            loadDocs();
        } else {
            uploadResult.innerHTML = `<div class="text-red-500">✗ ${escapeHtml(data?.message || "上传失败")}</div>`;
        }
    } catch (e) {
        uploadResult.innerHTML = `<div class="text-red-500">✗ ${escapeHtml(e.message)}</div>`;
    }
}

export async function loadDocs() {
    const listEl = document.getElementById("docs-list");
    listEl.innerHTML = '<span class="text-sm text-slate-400 italic">加载中...</span>';
    try {
        const r = await fetch(`${API}/documents`);
        const data = await r.json();
        const docs = data?.data?.documents || [];
        if (docs.length === 0) {
            listEl.innerHTML = '<span class="text-sm text-slate-400 italic">暂无文档, 请先上传</span>';
            return;
        }
        listEl.innerHTML = "";
        docs.forEach((d) => {
            const div = document.createElement("div");
            div.className = "doc-card";
            div.innerHTML = `
                <div>
                    <div class="font-semibold text-sm">${escapeHtml(d.source)}</div>
                    <div class="text-xs text-slate-500">${d.chunk_count} 个 chunk</div>
                </div>
                <button class="text-red-500 hover:text-red-700 text-sm" data-source="${escapeHtml(d.source)}">删除</button>
            `;
            div.querySelector("button").addEventListener("click", (e) => {
                if (confirm(`确认删除 ${d.source}?`)) deleteDoc(d.source);
            });
            listEl.appendChild(div);
        });
    } catch (e) {
        listEl.innerHTML = `<span class="text-red-500">加载失败: ${escapeHtml(e.message)}</span>`;
    }
}

async function deleteDoc(source) {
    try {
        const r = await fetch(`${API}/documents/${encodeURIComponent(source)}`, {
            method: "DELETE",
            headers: { "X-KB-Admin-Token": getKbAdminToken() },
        });
        const data = await r.json().catch(() => null);
        if (!r.ok || data?.code !== "SUCCESS") {
            clearKbAdminTokenOnError(r.status);
            throw new Error(data?.detail || data?.message || `HTTP ${r.status}`);
        }
        loadDocs();
    } catch (e) {
        alert(`删除失败: ${e.message}`);
    }
}
