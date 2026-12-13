"""Milvus、RAG 检索/重排、RAG Chat 记忆与联网搜索配置."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RAGConfig(BaseModel):
    """Milvus、RAG 切分/混合检索/重排、Chat 会话与联网搜索配置."""

    # ==================== Milvus 向量数据库 ====================
    milvus_host: str = Field(default="localhost", description="Milvus 主机")
    milvus_port: int = Field(default=19530, description="Milvus 端口")
    milvus_collection: str = Field(
        default="multi_agent_kb", description="Collection 名"
    )
    milvus_timeout_ms: int = Field(default=10000, description="连接超时 (毫秒)")
    milvus_hnsw_search_ef: int = Field(
        default=128,
        description=(
            "HNSW 查询时 ef 参数, 必须大于等于实际搜索 top-k. "
            "只影响查询召回/延迟, 不需要重建索引."
        ),
    )

    # ==================== RAG 基础 ====================
    # Parent-Child 切分: rag_chunk_size 是 child 块大小 (embedding 用, 小=召回准);
    # rag_parent_max_chars 是 parent 块上限 (拼 LLM context 用, 大=上下文全)。
    # 命中 child 后 retrieval 按 parent_id 去重并返回 parent_content。
    rag_top_k: int = Field(default=3, description="最终送给 LLM 的 top-k parent 文档数")
    rag_chunk_size: int = Field(
        default=300, description="Child 块大小 (字符, embedding 用; 小块召回更准)"
    )
    rag_chunk_overlap: int = Field(default=50, description="Child 块间 overlap (字符)")
    rag_parent_max_chars: int = Field(
        default=2400, description="Parent 块字符上限; 超过则二次切"
    )

    # ==================== RAG Chat 会话记忆与工具 ====================
    rag_chat_memory_enabled: bool = Field(
        default=False, description="是否启用 RAG Chat Redis 会话记忆"
    )
    rag_chat_history_turns: int = Field(
        default=3, description="回答时注入最近 N 轮对话"
    )
    rag_chat_memory_ttl_sec: int = Field(
        default=604800, description="RAG Chat 会话记忆 TTL 秒数"
    )
    rag_chat_rewrite_enabled: bool = Field(
        default=True, description="是否启用多轮问题改写"
    )
    rag_chat_compact_enabled: bool = Field(
        default=True, description="是否启用长会话摘要压缩"
    )
    rag_chat_max_messages: int = Field(
        default=12, description="超过多少条消息触发 compact"
    )
    rag_chat_compact_keep_messages: int = Field(
        default=6, description="compact 后保留最近多少条原文消息"
    )
    rag_chat_summary_max_chars: int = Field(
        default=1200, description="会话摘要最大字符数"
    )
    rag_chat_max_tool_rounds: int = Field(
        default=3,
        description=(
            "RAG Chat 工具回合最大轮次. LLM 调一次工具拿数据回来再总结算 2 轮; "
            "调多组工具串行追问算更多轮. 默认 3 轮足够'看一眼系统再回答'的场景."
        ),
    )
    rag_chat_web_search_enabled: bool = Field(
        default=False, description="是否允许 RAG Chat 使用受限联网搜索"
    )
    rag_chat_web_search_max_results: int = Field(
        default=3, description="RAG Chat 联网搜索最大结果数"
    )
    rag_chat_web_search_keywords: str = Field(
        default=(
            "redis,mysql,postgresql,mongodb,elasticsearch,kafka,rocketmq,rabbitmq,"
            "nginx,linux,docker,kubernetes,k8s,prometheus,grafana,jvm,java,python,"
            "go,nodejs,fastapi,langchain,langgraph,milvus,etcd,minio"
        ),
        description="RAG Chat 允许触发联网搜索的技术主题词, 英文逗号分隔",
    )

    # ==================== RAG 高级检索 (Hybrid Search + Reranker) ====================
    rag_retrieve_k: int = Field(
        default=20,
        description=(
            "送进 Reranker 前的候选数 (BM25 + Vector 各取这么多). "
            "为什么 20: Anthropic 实验显示 top-20 是准确率与延迟的平衡点; "
            "局限: 数值越大 rerank 延迟越高, 数值越小 reranker 发挥空间越小."
        ),
    )
    rag_hybrid_enabled: bool = Field(
        default=True,
        description=(
            "是否启用 Hybrid Search (BM25 + Vector + RRF 融合). "
            "为什么: 纯向量漏精确关键词 (服务名/错误码/数字), BM25 正好互补; "
            "局限: BM25 索引是进程内存, 多副本部署需各自构建, 新上传文档需手动或定时刷新."
        ),
    )
    rag_hybrid_bm25_weight: float = Field(
        default=0.4,
        description=(
            "Hybrid 融合中 BM25 的权重 (Vector 权重 = 1 - 该值). "
            "为什么 0.4: 语义占主导, 关键词作补充; 局限: 最优权重依赖语料, 需用 eval 脚本调优."
        ),
    )
    rag_hybrid_rrf_k: int = Field(
        default=60,
        description=(
            "RRF 融合常数. 值越小越偏向各路检索的头部结果, 值越大融合更平滑; "
            "经典默认值是 60, 但小知识库可用评测脚本调参."
        ),
    )
    rag_rerank_enabled: bool = Field(
        default=True,
        description=(
            "是否启用 Reranker. "
            "为什么: 向量相似度 ≠ 问答相关性, reranker 是 cross-encoder 能精细打分; "
            "局限: 每次查询多一次 API 调用 (约 100-300ms), 网络故障时会自动降级."
        ),
    )
    rag_rerank_provider: str = Field(
        default="dashscope",
        description="Rerank 提供方: dashscope / local. local 默认使用 FlagEmbedding.",
    )
    rag_local_rerank_backend: str = Field(
        default="flagembedding",
        description="本地 rerank 后端. 当前支持 flagembedding.",
    )
    rag_rerank_model: str = Field(
        default="gte-rerank-v2",
        description=(
            "Rerank 模型名. dashscope 推荐 gte-rerank-v2; "
            "local 推荐 BAAI/bge-reranker-v2-m3 或 Alibaba-NLP/gte-multilingual-reranker-base."
        ),
    )
    rag_local_rerank_device: str = Field(
        default="auto",
        description="本地 reranker 设备: auto / mps / cuda / cpu.",
    )
    rag_local_rerank_max_length: int = Field(
        default=512,
        description="本地 reranker 最大 token 长度. M1 上建议 512, 更大更慢.",
    )
    rag_local_rerank_batch_size: int = Field(
        default=8,
        description="本地 FlagEmbedding rerank batch size. M1 建议 4-8.",
    )
    rag_rerank_timeout_sec: float = Field(
        default=8.0,
        description="Rerank API 超时秒数. 超时即降级到纯向量结果, 不阻塞用户.",
    )
    rag_rerank_use_parent_context: bool = Field(
        default=True,
        description=(
            "rerank 时是否把 parent_content 与章节信息一起送入模型. "
            "Parent-Child RAG 中 child 负责召回, reranker 看 parent 可获得更完整排障上下文."
        ),
    )
    rag_rerank_parent_max_chars: int = Field(
        default=1200,
        description="rerank 输入中 parent_content 最大字符数, 防止候选过长导致延迟和费用过高.",
    )
    rag_bm25_refresh_on_upload: bool = Field(
        default=True,
        description=(
            "文档上传后是否立即重建 BM25 索引. "
            "为什么开: 小规模知识库重建毫秒级, 体验好; "
            "局限: 知识库很大 (10 万 chunks+) 时应改为定时刷新."
        ),
    )

    # ==================== 联网搜索 ====================
    web_search_provider: str = Field(
        default="open_websearch",
        description="联网搜索 provider: open_websearch / mock / ddgs",
    )
    open_websearch_base_url: str = Field(
        default="http://127.0.0.1:3310",
        description="open-webSearch 本地 daemon 地址",
    )
    open_websearch_engine: str = Field(
        default="bing",
        description="open-webSearch 默认搜索引擎, 如 bing / baidu / duckduckgo / startpage",
    )
    open_websearch_search_mode: str = Field(
        default="auto",
        description="open-webSearch 搜索模式: request / auto / playwright",
    )
    open_websearch_timeout_sec: float = Field(
        default=15.0,
        description="open-webSearch HTTP 调用超时秒数",
    )
