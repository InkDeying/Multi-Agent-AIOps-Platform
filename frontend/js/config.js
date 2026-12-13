// ============================================================
// 前端基础配置、会话隔离、外链安全校验与 Token 门禁辅助
// ============================================================

export const API = "/api/v1";

const CHAT_SESSION_KEY = "multi_agent_chat_session_id";
const KB_ADMIN_TOKEN_KEY = "multi_agent_kb_admin_token";
const ADMIN_TOKEN_KEY = "multi_agent_admin_token";

/**
 * 为当前浏览器生成并持久化独立的 RAG Chat session_id,
 * 避免所有用户共享硬编码的 "web-chat" 导致会话历史与上下文串线。
 */
export function getChatSessionId() {
    try {
        let sid = localStorage.getItem(CHAT_SESSION_KEY);
        if (sid && sid.trim()) return sid.trim();
        const rand =
            typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
                ? crypto.randomUUID()
                : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
        sid = `web-chat-${rand}`;
        localStorage.setItem(CHAT_SESSION_KEY, sid);
        return sid;
    } catch {
        return `web-chat-${Date.now().toString(36)}`;
    }
}

/**
 * 仅允许 http: / https: 协议的外链 URL; 拦截 javascript: / data: / vbscript: 等危险协议。
 * 非法或危险链接返回空字符串, 调用方降级为纯文本展示。
 */
export function safeHttpUrl(raw) {
    if (!raw || typeof raw !== "string") return "";
    try {
        const parsed = new URL(raw.trim(), window.location.origin);
        if (parsed.protocol === "http:" || parsed.protocol === "https:") {
            return parsed.href;
        }
        return "";
    } catch {
        return "";
    }
}

export function getKbAdminToken() {
    let token = sessionStorage.getItem(KB_ADMIN_TOKEN_KEY) || "";
    if (!token) {
        token = prompt("请输入知识库管理员 Token") || "";
        token = token.trim();
        if (!token) throw new Error("未输入管理员 Token");
        sessionStorage.setItem(KB_ADMIN_TOKEN_KEY, token);
    }
    return token;
}

export function clearKbAdminTokenOnError(status) {
    if (status === 401 || status === 403) {
        sessionStorage.removeItem(KB_ADMIN_TOKEN_KEY);
    }
}

export function getAdminToken() {
    let token = sessionStorage.getItem(ADMIN_TOKEN_KEY) || "";
    if (!token) {
        token = prompt("请输入控制面管理员 Token (服务端 ADMIN_TOKEN)") || "";
        token = token.trim();
        if (!token) throw new Error("未输入控制面管理员 Token");
        sessionStorage.setItem(ADMIN_TOKEN_KEY, token);
    }
    return token;
}

export function clearAdminTokenOnError(status) {
    if (status === 401 || status === 403) {
        sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    }
}
