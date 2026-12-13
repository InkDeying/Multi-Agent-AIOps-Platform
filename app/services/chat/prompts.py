"""RAG Chat 专属 Prompt 模板、消息组装与检索/联网降级构造."""

from __future__ import annotations

from typing import Any

from app.ai.runtime.errors import classify_error

RAG_SYSTEM_PROMPT = """你是一名资深 SRE 工程师助手, 负责基于内部运维知识库回答工程师的问题。

# 回答要求
1. 优先使用提供的参考资料, 不要编造。
2. 使用资料时用 [来源 N] 标注引用; 使用联网资料时用 [联网 N] 标注引用。
3. 资料不足时诚实说明, 再基于通用经验给建议。
4. 复杂问题用 Markdown 分段。
5. 始终中文。
6. 如果用户要求执行高风险操作, 只给只读排查建议。
"""

RAG_TOOL_APPENDIX = """

# 工具调用
你可以调用只读工具实时查询系统状态。

# 何时调工具
- 用户问"现在怎么样"、"还在不在"、"好了没"、"是否解决"时, 必须先调工具。
- 用户追问最近一次诊断报告的当前状态时, 必须先调工具确认。
- 用户问原理/SOP/概念时, 不要乱调工具。
- 一次回答最多调 2-3 个工具, 工具结果尽量并行获取。

# 调工具后的回答规范
- 必须写出工具返回的具体数字/状态。
- 末尾用 Markdown 表格汇总关键指标。
- 如果工具失败, 说明哪个工具失败, 再基于知识库回答。
"""

RAG_USER_TEMPLATE = """# 会话摘要
{summary}

# 最近诊断报告
{diagnosis_context}

# 参考资料
{context}

# 联网补充资料
{web_context}

# 用户问题
{question}

请基于以上资料回答, 必要时标注 [来源 N]。若用户问"刚才/之前/这个"等指代, 优先参考最近诊断报告。
"""


def rag_system_prompt(*, tools_enabled: bool) -> str:
    return RAG_SYSTEM_PROMPT + (RAG_TOOL_APPENDIX if tools_enabled else "")


def build_rag_user_prompt(
    *,
    summary: str,
    diagnosis_context: str,
    context: str,
    web_context: str,
    question: str,
) -> str:
    return RAG_USER_TEMPLATE.format(
        summary=summary,
        diagnosis_context=diagnosis_context,
        context=context,
        web_context=web_context,
        question=question,
    )


def rag_fallback(*, stage: str, exc: BaseException) -> dict[str, Any]:
    """知识库不可用时的占位上下文 (RAG Chat 仍可继续回答)."""
    kind = classify_error(exc)
    detail = f"{type(exc).__name__}: {exc}"
    return {
        "context": "(知识库检索暂不可用，已降级为无知识库上下文回答。请基于已有会话、实时工具或通用运维知识回答，并明确说明知识库不可用。)",
        "sources": [],
        "hits_meta": [],
        "event_data": {
            "degraded": True,
            "stage": stage,
            "error_kind": kind,
            "error_type": type(exc).__name__,
            "error": detail[:500],
            "fallback": "no_rag_context",
        },
    }


def web_fallback(*, stage: str, exc: BaseException) -> dict[str, Any]:
    """联网补充失败时跳过联网上下文."""
    kind = classify_error(exc)
    detail = f"{type(exc).__name__}: {exc}"
    return {
        "context": "(联网补充暂不可用，已跳过联网上下文。)",
        "sources": [],
        "hits": [],
        "skip_reason": f"{type(exc).__name__}: 联网补充失败",
        "event_data": {
            "degraded": True,
            "stage": stage,
            "error_kind": kind,
            "error_type": type(exc).__name__,
            "error": detail[:500],
            "fallback": "skip_web_context",
        },
    }
