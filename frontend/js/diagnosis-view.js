// 诊断输入和结果视图。切换视图不改动输出节点，保留流式文本和滚动位置。
const query = document.getElementById("aiops-query");
const examples = document.getElementById("examples");
const samples = {
    host: query.defaultValue,
    container: "本机的 Docker 容器频繁重启，服务时断时续，请排查容器状态、退出原因和最近日志。",
    network: "本机浏览器打开网站经常超时，最近 10 分钟多次出现，请检查网络连通性和 DNS 解析。",
    redis: "instance=redis-demo:6379 Redis 内存使用率在 10 分钟内从 46% 飙升到 93%，请排查是内存上限下调还是业务写入增长。",
};
function countCharacters() {
    document.getElementById("query-size").textContent = query.value.length;
}
function fillQuery(value) {
    query.value = value;
    countCharacters();
    examples.open = false;
    query.focus();
}
countCharacters();
query.addEventListener("input", countCharacters);
query.addEventListener("keydown", (e) => {
    if (!e.isComposing && e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        document.getElementById("aiops-start").click();
    }
});
examples.querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => fillQuery(samples[btn.dataset.example]));
});
document.getElementById("clear-query").addEventListener("click", () => fillQuery(""));
document.addEventListener("click", (e) => {
    if (!examples.contains(e.target)) examples.open = false;
});

const monitor = document.getElementById("diagnosis-console");
const expand = document.getElementById("expand-console");
function expandConsole(active) {
    monitor.classList.toggle("expanded", active);
    expand.setAttribute("aria-pressed", active);
    expand.setAttribute("aria-label", active ? "收起监控" : "展开监控");
    expand.title = expand.getAttribute("aria-label");
    expand.querySelector("use").setAttribute("href", `/icons.svg#${active ? "shrink" : "expand"}`);
}
expand.addEventListener("click", () => expandConsole(!monitor.classList.contains("expanded")));
document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || document.querySelector("dialog[open], .drawer-open")) return;
    if (examples.open) {
        examples.open = false;
        examples.querySelector("summary").focus();
    } else if (monitor.classList.contains("expanded")) {
        expandConsole(false);
        expand.focus();
    }
});

const outputButtons = monitor.querySelectorAll(".output-switch [aria-controls]");
const reportButton = monitor.querySelector('[aria-controls="aiops-report"]');
const copy = document.getElementById("copy-output");
const hint = document.getElementById("mon-stream-hint");
let currentOutput = document.getElementById("mon-stream");

function syncOutputActions() {
    copy.disabled = !currentOutput.hasChildNodes();
}

export function showOutput(id) {
    currentOutput = document.getElementById(id);
    for (const btn of outputButtons) {
        const target = btn.getAttribute("aria-controls");
        btn.setAttribute("aria-pressed", id === target);
        document.getElementById(target).classList.toggle("hidden", id !== target);
    }
    hint.hidden = id !== "mon-stream";
    syncOutputActions();
}

export function enableReport(enabled, label = "诊断报告") {
    reportButton.disabled = !enabled;
    document.getElementById("report-label").textContent = label;
    showOutput(enabled ? "aiops-report" : "mon-stream");
}

outputButtons.forEach((btn) => btn.addEventListener("click", () => showOutput(btn.getAttribute("aria-controls"))));
const outputObserver = new MutationObserver(syncOutputActions);
monitor.querySelectorAll(".output").forEach((el) => outputObserver.observe(el, { childList: true }));
let feedbackTimer;
copy.addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(currentOutput.innerText);
        copy.dataset.feedback = "已复制";
    } catch {
        copy.dataset.feedback = "请手动复制";
    }
    clearTimeout(feedbackTimer);
    feedbackTimer = setTimeout(() => delete copy.dataset.feedback, 2000);
});
