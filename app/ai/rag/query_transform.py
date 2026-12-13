"""RAG 检索查询改写与历史摘要压缩.

本模块只负责 LLM 驱动的文本变换, 不读写 Redis 也不感知 session_id。
会话阈值、消息裁剪与写回由 ``app.services.chat.compaction`` 负责。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage
from loguru import logger

from app.ai.llm.factory import get_chat_llm
from app.ai.llm.parser import content_to_text
from app.core.config import settings

RAG_REWRITE_TEMPLATE = """你是 RAG 检索查询改写器。
请根据会话摘要、最近对话和当前问题, 把当前问题改写成一个独立、完整、适合知识库检索的问题。

要求:
1. 如果当前问题已经完整, 直接原样返回。
2. 如果出现"这个/那个/刚才/上面说的", 要补全指代。
3. 不要回答问题, 只输出改写后的查询。
4. 保留关键英文 token、错误码、参数名。

# 会话摘要
{summary}

# 最近对话
{history}

# 当前问题
{question}

# 改写后的检索问题"""

RAG_COMPACT_TEMPLATE = """请总结这段 OnCall SOP 问答历史, 保留后续追问需要的信息。

必须包含:
1. 用户正在关注的系统/组件
2. 已讨论过的告警、参数、错误码
3. 已给过的关键处置建议
4. 用户明确表达的约束或偏好
5. 仍未解决/可能继续追问的问题

要求:
- 简洁
- 不要复制大段 SOP 原文
- 保留关键英文 token
- 不超过 {max_chars} 个中文字符

# 既有摘要
{old_summary}

# 本次需要合并进摘要的较早对话
{old_messages}

# 新摘要"""


def format_history(messages: list[dict[str, Any]]) -> str:
    """把会话消息渲染成用于 Prompt 的多行文本."""
    if not messages:
        return "(无)"
    lines = []
    for item in messages:
        role = "用户" if item.get("role") == "user" else "助手"
        content = str(item.get("content") or "").strip()
        if content:
            lines.append(f"{role}: {content[:1200]}")
    return "\n".join(lines) if lines else "(无)"


def build_rewrite_prompt(*, summary: str, history: str, question: str) -> str:
    """填充查询改写模板."""
    return RAG_REWRITE_TEMPLATE.format(
        summary=summary,
        history=history,
        question=question,
    )


def build_compact_prompt(
    *,
    max_chars: int,
    old_summary: str,
    old_messages: str,
) -> str:
    """填充历史压缩模板."""
    return RAG_COMPACT_TEMPLATE.format(
        max_chars=max_chars,
        old_summary=old_summary,
        old_messages=old_messages,
    )


async def rewrite_question(
    question: str,
    *,
    summary: str,
    recent_messages: list[dict[str, Any]],
) -> str:
    """用历史上下文把当前问题改写为独立检索 query, 失败时回退原文."""
    if not summary and not recent_messages:
        return question
    try:
        prompt = build_rewrite_prompt(
            summary=summary or "(无)",
            history=format_history(recent_messages),
            question=question,
        )
        llm = get_chat_llm(
            model=settings.dashscope_router_model,
            temperature=0,
            streaming=False,
            timeout=20,
            max_retries=1,
        )
        resp = await llm.ainvoke([HumanMessage(content=prompt)])
        rewritten = content_to_text(resp.content).strip().strip("\"'")
        if rewritten:
            logger.info(f"[rag] query rewrite: {question[:80]} -> {rewritten[:120]}")
            return rewritten[:1000]
    except Exception as exc:
        logger.warning(
            f"[rag] query rewrite 失败, 使用原始问题: {type(exc).__name__}: {exc}"
        )
    return question


async def summarize_history(
    *,
    max_chars: int,
    old_summary: str,
    old_messages: list[dict[str, Any]],
) -> str | None:
    """把较早的 RAG Chat 历史压缩成新摘要."""
    if not old_messages:
        return None
    try:
        prompt = build_compact_prompt(
            max_chars=max_chars,
            old_summary=old_summary or "(无)",
            old_messages=format_history(old_messages),
        )
        llm = get_chat_llm(
            model=settings.dashscope_chat_model,
            temperature=0,
            streaming=False,
            timeout=40,
            max_retries=1,
        )
        resp = await llm.ainvoke([HumanMessage(content=prompt)])
        summary = content_to_text(resp.content).strip()
        if summary:
            return summary[: max(1, int(max_chars))]
    except Exception as exc:
        logger.warning(f"[rag] history summarization 失败: {type(exc).__name__}: {exc}")
    return None
