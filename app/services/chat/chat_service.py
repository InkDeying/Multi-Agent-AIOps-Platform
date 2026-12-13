"""RAG 单智能体聊天服务 (流式编排).

仅负责把各子模块拼成 SSE 事件流, 具体逻辑位于:
  - app.ai.rag.retrieval              知识库检索 + context 拼接
  - app.ai.rag.query_transform                 query 改写 + 历史摘要压缩
  - app.services.chat.web_context           联网搜索 + 安全过滤
  - app.services.chat.compaction                Redis 会话记忆与压缩写回
  - app.services.chat.stream_runner         工具增强回合 + 流式 LLM 执行器
  - app.ai.runtime.policy      Prompt / 轮次 / 降级策略
"""

from __future__ import annotations

import asyncio
import time
from typing import AsyncIterator

from loguru import logger

import app.domain.chat_memory.store as rag_memory_store
from app.core.config import settings
from app.ai.rag.query_transform import rewrite_question
from app.ai.rag.retrieval import build_context
from app.ai.runtime.policy import HarnessUsageStats, get_agent_harness
from app.services.chat import prompts as chat_prompts
from app.infra.websearch import get_provider as get_web_search_provider
from app.services.chat.compaction import compact_if_needed
from app.services.chat.stream_runner import (
    RagStreamMetrics,
    select_rag_tools,
    stream_rag_answer,
)
from app.services.chat.web_context import build_web_context

# 兼容旧内部导入名
_select_rag_tools = select_rag_tools


async def stream_chat(
    question: str,
    *,
    session_id: str = "default",
    top_k: int | None = None,
    web_search: bool = False,
    mcp_tools: bool = True,
) -> AsyncIterator[dict]:
    """流式 RAG 聊天, yield progress / thinking / token / error 事件."""
    effective_top_k = max(1, int(top_k or settings.rag_top_k))
    retrieval_data = {
        "top_k": effective_top_k,
        "candidate_k": settings.rag_retrieve_k,
        "use_hybrid": settings.rag_hybrid_enabled,
        "use_rerank": settings.rag_rerank_enabled,
    }
    logger.info(
        f"[rag] session={session_id} | question={question[:80]}... | "
        f"top_k={effective_top_k} | candidate_k={settings.rag_retrieve_k} | "
        f"web_search={web_search} | mcp_tools={mcp_tools}"
    )

    total_t0 = time.perf_counter()
    t0 = total_t0

    def progress(
        stage: str,
        label: str,
        detail: str = "",
        *,
        mark_start: bool = False,
        data: dict | None = None,
    ) -> dict:
        nonlocal t0
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        if mark_start:
            t0 = time.perf_counter()
        return {
            "type": "progress",
            "stage": stage,
            "label": label,
            "detail": detail,
            "elapsed_ms": elapsed_ms,
            "data": data or {},
        }

    session = await rag_memory_store.load_session(session_id)
    summary = session.get("summary") or "(无)"
    recent_messages = session.get("recent_messages") or []

    # ---------- Stage 1: Query rewrite ----------
    need_rewrite = bool(
        settings.rag_chat_memory_enabled
        and settings.rag_chat_rewrite_enabled
        and (recent_messages or (session.get("summary") or ""))
    )
    if need_rewrite:
        yield progress(
            "rewrite", "正在改写查询", "融合历史上下文与指代补全", mark_start=True
        )
    rewritten_question = (
        await rewrite_question(
            question,
            summary=session.get("summary") or "",
            recent_messages=recent_messages,
        )
        if need_rewrite
        else question
    )
    if need_rewrite:
        rewrite_data = {"original": question, "rewritten": rewritten_question}
        if rewritten_question != question:
            yield progress(
                "rewrite_done",
                "查询已改写",
                rewritten_question[:80],
                mark_start=True,
                data=rewrite_data,
            )
        else:
            yield progress(
                "rewrite_done",
                "查询无需改写",
                "",
                mark_start=True,
                data=rewrite_data,
            )

    # ---------- Stage 2: retrieve + web_search 并行 ----------
    pipeline_text = "Hybrid BM25+RRF" if settings.rag_hybrid_enabled else "Vector Only"
    if settings.rag_rerank_enabled:
        pipeline_text += " -> Rerank"
    yield progress(
        "retrieve",
        "正在检索知识库",
        f"top_k={effective_top_k} · candidate_k={settings.rag_retrieve_k} · {pipeline_text}",
        mark_start=True,
        data=retrieval_data | {"pipeline": pipeline_text},
    )
    if web_search:
        yield progress(
            "web", "正在联网补充资料", "", data={"provider": get_web_search_provider()}
        )

    retrieve_task = asyncio.create_task(
        build_context(rewritten_question, top_k=effective_top_k)
    )
    web_task = asyncio.create_task(
        build_web_context(
            rewritten_question,
            summary=session.get("summary") or "",
            recent_messages=recent_messages,
            enabled=web_search,
        )
    )
    try:
        try:
            context, hits, sources, hits_meta = await retrieve_task
        except Exception as exc:
            logger.exception(f"[rag] 知识库检索失败, 启用降级: {exc}")
            fallback = chat_prompts.rag_fallback(stage="retrieve", exc=exc)
            context = fallback["context"]
            hits = 0
            sources = fallback["sources"]
            hits_meta = fallback["hits_meta"]
            yield progress(
                "retrieve_degraded",
                "知识库检索降级",
                fallback["event_data"]["error_type"],
                mark_start=True,
                data=fallback["event_data"],
            )
        if hits:
            src_preview = ", ".join(dict.fromkeys(sources[:3])) if sources else ""
            yield progress(
                "retrieve_done",
                f"检索完成, 命中 {hits} 个片段",
                src_preview,
                mark_start=True,
                data=retrieval_data | {"hits": hits_meta, "pipeline": pipeline_text},
            )
        else:
            yield progress(
                "retrieve_done",
                "知识库未命中相关内容",
                "",
                mark_start=True,
                data=retrieval_data | {"hits": [], "pipeline": pipeline_text},
            )

        try:
            web_context, web_sources, web_hits, web_skip_reason = await web_task
        except Exception as exc:
            logger.exception(f"[rag] 联网补充失败, 启用降级: {exc}")
            fallback = chat_prompts.web_fallback(stage="web", exc=exc)
            web_context = fallback["context"]
            web_sources = fallback["sources"]
            web_hits = fallback["hits"]
            web_skip_reason = fallback["skip_reason"]
            if web_search:
                yield progress(
                    "web_degraded",
                    "联网补充降级",
                    fallback["event_data"]["error_type"],
                    mark_start=True,
                    data=fallback["event_data"],
                )
    finally:
        for pending_task in (retrieve_task, web_task):
            if not pending_task.done():
                pending_task.cancel()
        for pending_task in (retrieve_task, web_task):
            try:
                await pending_task
            except (asyncio.CancelledError, Exception):
                pass
    if web_search:
        if web_hits:
            yield progress(
                "web_done",
                f"联网补充完成 ({len(web_hits)} 条)",
                ", ".join(h.get("title", "")[:30] for h in web_hits[:2]),
                mark_start=True,
                data={
                    "results": web_hits,
                    "topics": [s.replace("web:", "") for s in web_sources],
                    "provider": get_web_search_provider(),
                },
            )
        else:
            yield progress(
                "web_done",
                "联网搜索已跳过",
                web_skip_reason or "未触发联网",
                mark_start=True,
                data={"results": [], "skip_reason": web_skip_reason},
            )

    logger.info(
        f"[rag] 检索命中 {hits} 篇 "
        f"(hybrid={settings.rag_hybrid_enabled}, rerank={settings.rag_rerank_enabled})"
    )

    # ---------- 注入最近 AIOps 诊断报告 (跨 session, 走 Redis) ----------
    try:
        recent_reports = await rag_memory_store.get_recent_diagnosis_reports(limit=1)
    except Exception as exc:
        logger.warning(f"[rag] 读取最近诊断报告失败: {type(exc).__name__}: {exc}")
        recent_reports = []
    if recent_reports:
        diagnosis_context = "\n\n---\n\n".join(
            f"[诊断 @ {r.get('ts', '')}]\n{(r.get('report') or '')[:1200]}"
            for r in recent_reports
        )
    else:
        diagnosis_context = "(暂无最近诊断报告)"

    harness = get_agent_harness()
    user_prompt = chat_prompts.build_rag_user_prompt(
        summary=summary,
        diagnosis_context=diagnosis_context,
        context=context,
        web_context=web_context,
        question=question,
    )

    # ---------- Stage 3: 工具回合 + 流式 LLM ----------
    rag_tools, rag_decisions = select_rag_tools() if mcp_tools else ([], {})
    tools_enabled = bool(rag_tools)
    yield progress(
        "llm_start",
        "模型正在生成回答"
        + (f" · 启用 {len(rag_tools)} 个只读工具" if tools_enabled else ""),
        "",
        mark_start=True,
        data={
            "model": harness.rag_chat_model(),
            "tools_enabled": tools_enabled,
            "tools": [t.name for t in rag_tools] if tools_enabled else [],
        },
    )

    llm_t0 = time.perf_counter()
    metrics = RagStreamMetrics()
    async for ev in stream_rag_answer(
        session_id=session_id,
        recent_messages=recent_messages,
        user_prompt=user_prompt,
        rag_tools=rag_tools,
        rag_decisions=rag_decisions,
        metrics=metrics,
    ):
        yield ev
    if metrics.failed:
        return

    # ---------- 收尾: 写 memory + 输出 stats ----------
    try:
        await rag_memory_store.append_message(
            session_id,
            role="user",
            content=question,
            rewritten_query=rewritten_question,
        )
        await rag_memory_store.append_message(
            session_id,
            role="assistant",
            content=metrics.full_answer,
            sources=sources + web_sources,
        )
        await compact_if_needed(session_id)
    except Exception as exc:
        logger.warning(f"[rag] memory 写入失败: {type(exc).__name__}: {exc}")

    llm_ms = int((time.perf_counter() - llm_t0) * 1000)
    total_ms = int((time.perf_counter() - total_t0) * 1000)
    usage_stats = HarnessUsageStats(
        input_tokens=metrics.input_tokens,
        output_tokens=metrics.output_tokens,
        total_tokens=metrics.total_tokens,
        llm_ms=llm_ms,
        total_ms=total_ms,
        tool_calls=metrics.tool_calls_count,
        tool_ms=metrics.tool_ms,
        answer_chars=len(metrics.full_answer),
        model=harness.rag_chat_model(),
        run_kind="rag_chat",
    )
    budget_event = harness.build_budget_event(harness.evaluate_budget(usage_stats))
    if budget_event:
        yield budget_event
    stats_event = harness.build_usage_stats_event(usage_stats)
    stats_event["data"]["tools_enabled"] = tools_enabled
    yield stats_event
