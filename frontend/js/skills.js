import { API } from "./config.js";
import { escapeHtml, renderMarkdown } from "./utils.js";

const riskLabels = { low: "低风险", medium: "中风险", high: "高风险" };
const icons = {
    host_resource_diagnosis: ["cpu", "blue"],
    container_diagnosis: ["cube", "violet"],
    network_diagnosis: ["globe", "teal"],
    generic_oncall: ["headset", "amber"],
};
const list = document.getElementById("skill-list");
const count = document.getElementById("skill-count");
const banner = document.getElementById("skill-selected-banner");
const dialog = document.getElementById("skill-dialog");

async function showSkill(skill) {
    const detail = document.getElementById("skill-detail");
    document.getElementById("skill-title").textContent = skill.display_name || skill.name;
    document.getElementById("skill-meta").textContent = `${skill.name} · ${riskLabels[skill.risk_level] || "未知风险"}`;
    detail.textContent = "正在加载排查手册…";
    dialog.showModal();
    const request = new AbortController();
    dialog.addEventListener("close", () => request.abort(), { once: true });
    try {
        const r = await fetch(`${API}/skills/${encodeURIComponent(skill.name)}`, { signal: request.signal });
        const data = await r.json();
        if (!r.ok || !data.data) throw new Error("没有可用的排查手册");
        detail.innerHTML = renderMarkdown(data.data.playbook || skill.description);
    } catch (e) {
        if (!request.signal.aborted) detail.textContent = skill.description || "加载技能详情失败";
    }
}

export async function loadSkills() {
    list.innerHTML = '<span class="hint">正在加载技能…</span>';
    try {
        const r = await fetch(`${API}/skills`);
        const data = await r.json();
        if (!r.ok || data?.code !== "SUCCESS") throw new Error("技能服务暂不可用");
        const skills = data.data?.skills || [];
        count.textContent = String(skills.length);
        list.replaceChildren();
        if (!skills.length) list.textContent = "暂无已注册的技能";
        for (const skill of skills) {
            const [icon, color] = icons[skill.name] ?? ["layers", "blue"];
            const name = skill.display_name || skill.name;
            const risk = riskLabels[skill.risk_level] || "未知风险";
            const card = document.createElement("button");
            card.className = "skill-card";
            card.dataset.skillName = skill.name;
            card.dataset.risk = skill.risk_level;
            card.title = `${name} · ${risk} · 查看排查手册`;
            card.setAttribute("aria-haspopup", "dialog");
            card.innerHTML = `
                <span class="tile ${color}"><svg><use href="/icons.svg#${icon}"/></svg></span>
                <span class="skill-info"><strong class="truncate">${escapeHtml(name.split(" (")[0])}</strong>
                <span class="truncate">${escapeHtml(skill.name)}</span></span>
                <span class="skill-risk">${risk}</span><svg><use href="/icons.svg#right"/></svg>`;
            card.addEventListener("click", () => showSkill(skill));
            list.appendChild(card);
        }
    } catch {
        count.textContent = "";
        list.innerHTML = '<div class="empty">暂时无法加载技能<button class="refresh">重新加载</button></div>';
        list.querySelector("button").addEventListener("click", loadSkills);
    }
}

export function highlightSkill(skillName, reason) {
    clearSkillHighlight();
    const card = list.querySelector(`[data-skill-name="${CSS.escape(skillName || "")}"]`);
    if (card) {
        card.classList.add("skill-active");
        // 只移动技能列表，避免诊断过程中页面跳回输入框。
        list.scrollTop = card.offsetTop - list.offsetTop;
    }
    document.getElementById("skill-selected-name").textContent = card?.querySelector("strong").textContent || skillName || "未知";
    banner.classList.remove("hidden");
    const reasonEl = document.getElementById("skill-reason");
    reasonEl.textContent = reason || "";
    reasonEl.classList.toggle("hidden", !reason);
}

export function clearSkillHighlight() {
    list.querySelector(".skill-active")?.classList.remove("skill-active");
    banner.classList.add("hidden");
}
