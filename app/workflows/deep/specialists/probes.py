"""受限只读检查。模型选择问题；目标、参数、结果判定均由代码控制。"""

import asyncio
import json
import math
import re
from datetime import datetime
from typing import NamedTuple

from app.workflows.deep.specialists.registry import SPECIALIST_SPECS


class Probe(NamedTuple):
    agent: str
    tool: str
    signal: str
    question: str


def metric(signal, question):
    return Probe("metric_agent", "prom_query_range", signal, question)


PROBES = {
    "redis.limit_history": metric("redis_memory_max_bytes", "内存上限是否下降？"),
    "redis.memory_pair": metric(
        "memory_pair", "一次对比上限、用量（单轮或已明确要求对比时选择）"
    ),
    "redis.used_growth": metric("redis_memory_used_bytes", "上限稳定时用量是否增长？"),
    "redis.used_around_limit_change": metric(
        "redis_memory_used_bytes", "上限下降前后用量是否稳定？"
    ),
    "container.inspect": Probe(
        "infra_agent", "docker_inspect", "exit", "确认容器退出状态与内存限制"
    ),
    "container.logs": Probe(
        "infra_agent", "docker_logs", "errors", "退出前有什么错误类型？"
    ),
    "container.memory": metric(
        "container_memory_usage_bytes", "退出前用量是否接近容器内存限制？"
    ),
    "host.resources": Probe(
        "metric_agent", "get_local_cpu_memory", "cpu_memory", "本机 CPU 和内存使用率"
    ),
    "host.disk": Probe(
        "infra_agent", "get_local_disk_usage", "disk", "本机磁盘分区峰值使用率"
    ),
    "kb.pattern": Probe(
        "log_agent", "search_knowledge_base", "告警规则", "检索匹配的告警规则"
    ),
    "kb.sop": Probe(
        "runbook_agent", "search_knowledge_base", "排查手册", "检索相关排查手册"
    ),
}


def available_probes(scope, query, mode):
    from app.ai.runtime.permissions import parse_permission_mode
    from app.ai.runtime.tool_filter import evaluate_tools_for_allowlist
    from app.ai.tools.registry import get_meta

    result = []
    for spec in SPECIALIST_SPECS:
        tools = spec.load_tools()
        visible, decisions = evaluate_tools_for_allowlist(
            tools,
            allowed_names={t.name for t in tools if get_meta(t.name).read_only},
            mode=parse_permission_mode(mode),
        )
        for name, probe in PROBES.items():
            if spec.name != probe.agent or not any(
                t.name == probe.tool for t in visible
            ):
                continue
            if decisions[probe.tool].behavior != "allow":
                continue
            if name.startswith("redis.") and not (
                scope["instance"] and "redis" in (scope["service"] + query).lower()
            ):
                continue
            if name.startswith("container.") and not scope["container"]:
                continue
            if name.startswith("host.") and (
                scope["instance"]
                or scope["container"]
                or scope["service"]
                or not re.search(r"本机|我的电脑|这台机器|本地电脑", query)
            ):
                continue
            result.append(name)
    return result


def eligible(state):
    """只提供满足前置事实且从未执行的检查。"""
    scope = state["scope"]
    facts = state.get("facts", {})
    previous = {f["probe"]: f for f in facts.values()}
    limit = previous.get("redis.limit_history", {})
    exit_info = previous.get("container.inspect", {})
    choices = {}
    for name in state["capabilities"]:
        probe = PROBES[name]
        start, end = scope["start"], scope["end"]
        target = (
            scope["container"] if name.startswith("container.") else scope["instance"]
        )
        if name.startswith("host."):
            target = "local"
        if name.startswith("redis."):
            if state.get("round_no") and (
                name == "redis.memory_pair"
                or any(
                    o["probe"] == "redis.memory_pair"
                    for o in state.get("outcomes", {}).values()
                )
            ):
                continue
            if state["limits"]["rounds"] == 1 and name != "redis.memory_pair":
                continue
        if name == "redis.used_around_limit_change":
            if not limit.get("drop_at"):
                continue
            start = max(start, limit["drop_at"] - 300)
            end = min(end, limit["drop_at"] + 300)
        if name == "redis.used_growth" and (not limit or limit.get("drop_at")):
            continue
        if name in ("container.memory", "container.logs"):
            if exit_info.get("oom") is not (
                name == "container.memory"
            ) or not exit_info.get("exit_code"):
                continue
            end = exit_info["finished"]
            if end <= start:
                continue
        key = json.dumps([probe.tool, probe.signal, target, start, end])
        if key not in state.get("attempted", []):
            choices[name] = dict(
                agent=probe.agent, target=target, start=start, end=end, key=key
            )
    return choices


def summarize_series(series, signal, label, check):
    start, end = check["start"], check["end"]
    labels = series["metric"]
    if labels.get(label) != check["target"] or labels.get("__name__") != signal:
        raise ValueError("指标目标不匹配")
    points = [(int(t), float(v)) for t, v in series["values"]]
    if (
        len(points) < 2
        or points[0][0] > start + 60
        or points[-1][0] < end - 60
        or any(
            not start <= t <= end or not math.isfinite(v) or v < 0 for t, v in points
        )
        or any(not 0 < b[0] - a[0] <= 60 for a, b in zip(points, points[1:]))
    ):
        raise ValueError("采样不完整")
    values = [v for _, v in points]
    first, last = values[0], values[-1]
    result = dict(
        first=first,
        last=last,
        low=min(values),
        high=max(values),
        begin=points[0][0],
        finish=points[-1][0],
        samples=len(points),
    )
    if signal == "redis_memory_max_bytes" and last < first:
        result["changes"] = sum(a != b for a, b in zip(values, values[1:]))
        result["drop_at"] = next(t for t, v in points if v < first)
    return f"{signal}: {first:g} → {last:g} bytes（{len(points)} 个样本）", result


async def observe_series(probe, check):
    from app.ai.tools.prometheus import query_range_data

    pair = probe.signal == "memory_pair"
    signals = (
        ["redis_memory_max_bytes", "redis_memory_used_bytes"]
        if pair
        else [probe.signal]
    )
    label = "instance" if signals[0].startswith("redis_") else "name"
    selector = "{" + label + "=" + json.dumps(check["target"]) + "}"
    expr = " or ".join(s + selector for s in signals)
    data = await query_range_data(expr, check["start"], check["end"], 15)
    series = {s["metric"]["__name__"]: s for s in data["result"]}
    if len(data["result"]) != len(signals) or set(series) != set(signals):
        raise ValueError("缺失或歧义序列")
    results = [summarize_series(series[s], s, label, check) for s in signals]
    if not pair:
        return results[0]
    return "；".join(x[0] for x in results), dict(
        limit=results[0][1], used=results[1][1]
    )


_KB_MAX_HITS = 3
_KB_SNIPPET_CHARS = 240
_KB_SUMMARY_BUDGET = 240
_KB_SECTION_RE = re.compile(
    r"^##\s*来源\s*\d+\s*\|\s*([^|\n]+?)(?:\s*\|\s*章节:\s*([^\n]+))?\s*$",
    re.MULTILINE,
)


def _collapse_ws(text: str) -> str:
    return " ".join(str(text or "").split())


def _strip_chapter_prefix(snippet: str, chapter_full: str) -> str:
    if chapter_full:
        return snippet.removeprefix(f"[{chapter_full}]").strip()
    return snippet


def _normalize_kb_hits(hits_meta: list[dict]) -> list[dict]:
    """规范化知识库命中条目，去重章节前缀并保留来源、章节、相关性分数与匹配片段。"""
    hits = []
    for item in hits_meta[:_KB_MAX_HITS]:
        if not isinstance(item, dict):
            continue
        source = _collapse_ws(item.get("source") or "")[:120]
        chapter_full = _collapse_ws(item.get("chapter") or "")
        chapter = chapter_full[:120]
        raw_snippet = _collapse_ws(item.get("preview") or item.get("snippet") or "")
        snippet = _strip_chapter_prefix(raw_snippet, chapter_full)[:_KB_SNIPPET_CHARS]
        parent_id = _collapse_ws(item.get("parent_id") or "")[:64]
        raw_score = item.get("score")
        score = None
        if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) and math.isfinite(raw_score):
            score = round(float(raw_score), 4)
        if not (source or chapter or snippet):
            continue
        hits.append(
            {
                "source": source,
                "chapter": chapter,
                "score": score,
                "snippet": snippet,
                "parent_id": parent_id,
            }
        )
    return hits


def _parse_kb_markdown(raw: str) -> list[dict]:
    """兜底解析纯文本/Markdown 形式的知识库返回（供 mock 或自定义工具兼容）。"""
    matches = list(_KB_SECTION_RE.finditer(raw))
    if not matches:
        snippet = _collapse_ws(raw)[:_KB_SNIPPET_CHARS]
        return (
            [{"source": "", "chapter": "", "score": None, "snippet": snippet, "parent_id": ""}]
            if snippet
            else []
        )
    hits = []
    for idx, match in enumerate(matches[:_KB_MAX_HITS]):
        body_start = match.end()
        body_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
        chapter_full = _collapse_ws(match.group(2) or "")
        raw_snippet = _collapse_ws(raw[body_start:body_end])
        hits.append(
            {
                "source": _collapse_ws(match.group(1))[:120],
                "chapter": chapter_full[:120],
                "score": None,
                "snippet": _strip_chapter_prefix(raw_snippet, chapter_full)[:_KB_SNIPPET_CHARS],
                "parent_id": "",
            }
        )
    return hits


def _format_kb_summary(hits: list[dict], *, budget: int = _KB_SUMMARY_BUDGET) -> str:
    """将 Top-N 命中压成紧凑摘要，确保在 240 字窗口内多篇来源与标题均可见。"""
    if len(hits) == 1 and not hits[0]["source"] and not hits[0]["chapter"]:
        return hits[0]["snippet"][:budget]
    prefix = f"命中 {len(hits)} 篇知识："
    per_hit = max(36, (budget - len(prefix) - max(0, len(hits) - 1)) // len(hits))
    parts = []
    for idx, hit in enumerate(hits, 1):
        score_tag = f"[{hit['score']:.2f}] " if hit["score"] is not None else ""
        title = hit["chapter"].split(" / ")[-1].strip() if hit["chapter"] else ""
        src = hit["source"].rsplit("/", 1)[-1].strip() if hit["source"] else ""
        if title and src:
            room = max(12, per_hit - len(f"{idx}. {score_tag}") - 2)
            src_short = src[: min(len(src), max(10, room // 3))]
            title_short = title[: max(8, room - len(src_short))]
            label = f"{title_short}({src_short})"
        else:
            label = (title or src or hit["snippet"])[: max(12, per_hit - len(f"{idx}. {score_tag}"))]
        parts.append(f"{idx}. {score_tag}{label}")
    summary = prefix + "；".join(parts)
    if len(hits) == 1 and hits[0]["snippet"] and len(summary) + 6 < budget:
        rest = budget - len(summary) - 3
        summary += " — " + hits[0]["snippet"][:rest]
    return summary[:budget]


def _text(raw):
    if isinstance(raw, list):
        return "\n".join(v.get("text", "") for v in raw if isinstance(v, dict))
    return str(raw)


async def observe(tool, check, query):
    probe = PROBES[check["probe"]]
    target = check["target"]
    if check["probe"].startswith("host."):
        raw = _text(await tool.ainvoke({}))
        if probe.signal == "disk":
            peak = max(map(float, re.findall(r"\|\s*([\d.]+)%\s*\|", raw)))
            return f"采集机磁盘峰值 {peak}%", {"peak": peak}
        cpu, memory = [
            float(re.search(pattern, raw).group(1))
            for pattern in (r"CPU 总使用率: ([\d.]+)%", r"内存使用率: ([\d.]+)%")
        ]
        return f"采集机 CPU {cpu}% · 内存 {memory}%", dict(cpu=cpu, memory=memory)
    if probe.tool == "prom_query_range":
        from app.ai.tools.prometheus import prom_query_range

        if tool is not prom_query_range:
            raise ValueError("未知指标提供方")
        return await observe_series(probe, check)
    if probe.tool == "search_knowledge_base":
        from app.ai.tools.knowledge import search_knowledge_base

        kb_query = f"{probe.signal} {query[:300]}"
        if tool is search_knowledge_base:
            from app.ai.rag.retrieval import build_context

            _raw, hit_count, _sources, hits_meta = await build_context(kb_query)
            if hit_count <= 0 or not hits_meta:
                raise ValueError("无知识命中")
            hits = _normalize_kb_hits(hits_meta)
        else:
            raw = _text(await tool.ainvoke({"query": kb_query})).strip()
            if not raw or raw.startswith(("知识库中没有", "[失败", "[拒绝")):
                raise ValueError("无知识命中")
            hits = _parse_kb_markdown(raw)
        if not hits:
            raise ValueError("无知识命中")
        return _format_kb_summary(hits), {"hits": hits}
    if probe.tool == "docker_inspect":
        result = json.loads(
            _text(await tool.ainvoke({"name": target, "observation": True}))
        )
        end = int(datetime.fromisoformat(result["finished_at"]).timestamp())
        if (
            result["container"] != target
            or not check["start"] <= end <= check["end"]
            or type(result["oom"]) is not bool
            or type(result["exit_code"]) is not int
        ):
            raise ValueError("缺少目标退出观测")
        limit = result.get("limit")
        return (
            f"退出码 {result['exit_code']}，OOMKilled={result['oom']}，内存限制 {limit}",
            dict(
                oom=result["oom"],
                exit_code=result["exit_code"],
                finished=end,
                limit=limit if type(limit) is int else None,
            ),
        )
    if probe.tool == "docker_logs":
        raw = _text(
            await tool.ainvoke(
                dict(name=target, window_start=check["start"], window_end=check["end"])
            )
        )
        if not raw.startswith(f"## docker logs {target} "):
            raise ValueError("日志对象不匹配")
        kinds = set()
        for line in raw.splitlines():
            try:
                ts = datetime.fromisoformat(line.split(" ", 1)[0]).timestamp()
            except ValueError:
                continue
            if check["start"] <= ts <= check["end"]:
                kinds.update(
                    re.findall(
                        r"\b(?:panic|fatal|error|timeout|oom|exception)\b", line.lower()
                    )
                )
        if not kinds:
            raise ValueError("缺少有效退出日志")
        return "退出前日志类型：" + "、".join(sorted(kinds)), {"errors": sorted(kinds)}
    raise ValueError("未注册的检查")


def bind_probe(tool, check, query):
    """冻结入参；并发重复调用也只能读取同一份结果。"""
    from langchain_core.tools import StructuredTool
    from app.workflows.deep.investigation import Strict

    lock = asyncio.Lock()
    result = {}

    async def collect() -> str:
        async with lock:
            if not result:
                result["attempted"] = True
                summary, observation = await observe(tool, check, query)
                result.update(summary=summary, observation=observation)
            if "summary" not in result:
                raise ValueError("无有效观测")
            return result["summary"]

    return StructuredTool.from_function(
        coroutine=collect,
        name=tool.name,
        args_schema=Strict,
        description=PROBES[check["probe"]].question + " 参数已固定，传空对象。",
    ), result
