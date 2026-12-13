"""RAG 文档索引能力.

本模块负责文档分块、按 source 幂等覆盖写入、文档来源聚合、按 source 删除和
BM25 跨进程版本号刷新。FastAPI 类型与 HTTP 语义不进入这里; Milvus 原生访问
统一通过 ``app.infra.milvus`` 完成。
"""

from __future__ import annotations

from typing import Dict, List

from loguru import logger

from app.core.config import settings
from app.infra import milvus as milvus_store
from app.infra.sync_signal import bump_version
from app.core.exceptions import VectorStoreError
from app.ai.rag.splitter import split_markdown
from app.ai.rag.vector_store import get_vector_store


def index_document(content: str, *, source: str) -> int:
    """切分并按 source 幂等覆盖写入一份文档, 返回写入的 chunk 数量."""
    chunks = split_markdown(content, source=source)
    if not chunks:
        return 0

    # 同名文件重复上传时先清理旧 chunks, 防止向量与检索候选无限膨胀
    if milvus_store.milvus_manager.has_collection():
        try:
            replaced = milvus_store.delete_chunks_by_source(source)
            if replaced:
                logger.info(
                    f"[document-index] 覆盖 {source}: 已清理旧 {replaced} 个 chunk"
                )
        except Exception as exc:
            logger.warning(
                f"[document-index] 覆盖前清理旧 chunk 失败 (继续写入): "
                f"{type(exc).__name__}: {exc}"
            )

    try:
        get_vector_store().add_documents(chunks)
    except Exception as exc:
        logger.exception(f"[document-index] 写入向量库失败: {exc}")
        raise VectorStoreError(f"向量库写入失败: {exc}") from exc
    logger.info(f"[document-index] {source}: 索引 {len(chunks)} 个 chunk")
    bump_version("bm25")
    refresh_bm25_best_effort()
    return len(chunks)


def list_indexed_documents() -> List[Dict[str, object]]:
    """列出所有已索引文档, 按 source 聚合."""
    if not milvus_store.milvus_manager.has_collection():
        return []
    counts = milvus_store.count_chunks_by_source()
    return [
        {"source": source, "chunk_count": count}
        for source, count in sorted(counts.items())
    ]


def delete_indexed_document(source: str) -> int:
    """按 source 删除所有相关 chunks."""
    if not milvus_store.milvus_manager.has_collection():
        return 0
    try:
        deleted = milvus_store.delete_chunks_by_source(source)
    except Exception as exc:
        logger.exception(f"[document-index] 删除失败: {exc}")
        raise VectorStoreError(f"删除失败: {exc}") from exc
    if deleted:
        logger.info(f"[document-index] 删除 {source}: {deleted} 个 chunk")
        bump_version("bm25")
        refresh_bm25_best_effort()
    return deleted


def refresh_bm25_best_effort() -> None:
    """重建本进程 BM25 索引, 失败只告警并保留已有可用索引, 不阻断文档主操作."""
    if not (settings.rag_hybrid_enabled and settings.rag_bm25_refresh_on_upload):
        return
    try:
        from app.ai.rag.hybrid_retriever import refresh_bm25_index

        refresh_bm25_index()
    except Exception as exc:
        logger.warning(
            f"[document-index] BM25 刷新失败 (忽略): {type(exc).__name__}: {exc}"
        )
