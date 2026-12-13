"""Karpathy LLM Wiki 模式: LLM 维护的互链 markdown 事故知识库."""

from app.ai.wiki.store import ingest_diagnosis, lint, recall_block

__all__ = ["ingest_diagnosis", "recall_block", "lint"]
