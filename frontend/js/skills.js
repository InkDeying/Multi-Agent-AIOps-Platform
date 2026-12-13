import { API } from "./config.js";
import { escapeHtml } from "./utils.js";

// ============================================================
// Skill 列表 (页面加载时拉一次, 后续诊断时高亮选中项)
// ============================================================
// 风险等级用克制的 severity 圆点表达, 而不是整卡 pastel 撞色 (与全站"圆点+单色"语言一致)
const RISK_BADGE = {
    low:    { sev: "sev-info",     label: "低风险" },
    medium: { sev: "sev-warning",  label: "中风险" },
    high:   { sev: "sev-critical", label: "高风险" },
};

export async function loadSkills() {
    const listEl = document.getElementById("skill-list");
    const countEl = document.getElementById("skill-count");
    try {
        const r = await fetch(`${API}/skills`);
        const data = await r.json();
        if (data?.code !== "SUCCESS") throw new Error(data?.message || "加载 Skill 失败");
        const skills = data?.data?.skills || [];
        countEl.textContent = `· ${skills.length} 个`;

        if (skills.length === 0) {
            listEl.innerHTML = '<span class="text-slate-400 italic col-span-full">暂无 Skill 注册</span>';
            return;
        }

        listEl.innerHTML = "";
        skills.forEach((s) => {
            const badge = RISK_BADGE[s.risk_level] || RISK_BADGE.low;
            const card = document.createElement("div");
            card.className = "skill-card border p-2";
            card.dataset.skillName = s.name;
            // tooltip 用 title (浏览器原生)
            card.title = `${s.display_name || s.name} · ${badge.label}`;
            card.innerHTML = `
                <div class="font-semibold truncate flex items-center"><span class="sev-dot ${badge.sev}"></span>${escapeHtml(s.display_name)}</div>
                <div class="text-[10px] opacity-70 font-mono truncate">${escapeHtml(s.name)}</div>
            `;
            listEl.appendChild(card);
        });
    } catch (e) {
        listEl.innerHTML = `<span class="text-red-500 col-span-full">加载失败: ${escapeHtml(e.message)}</span>`;
    }
}

export function highlightSkill(skillName, reason) {
    // 清除旧的高亮
    document.querySelectorAll(".skill-card.skill-active").forEach((el) => el.classList.remove("skill-active"));

    const card = document.querySelector(`.skill-card[data-skill-name="${CSS.escape(skillName || "")}"]`);
    const banner = document.getElementById("skill-selected-banner");
    const nameEl = document.getElementById("skill-selected-name");
    const reasonEl = document.getElementById("skill-reason");

    if (card) {
        card.classList.add("skill-active");
        card.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "nearest" });
        nameEl.textContent = card.querySelector(".font-semibold")?.textContent || skillName;
    } else {
        nameEl.textContent = skillName || "(未知)";
    }
    banner.classList.remove("hidden");

    reasonEl.textContent = "";
    reasonEl.classList.add("hidden");
}

export function clearSkillHighlight() {
    document.querySelectorAll(".skill-card.skill-active").forEach((el) => el.classList.remove("skill-active"));
    document.getElementById("skill-selected-banner").classList.add("hidden");
    document.getElementById("skill-reason").classList.add("hidden");
}
