"""诊断执行编排引擎 (runner / event_mapper / wiki_hooks / deep_context / audit_runner).

负责 fast / deep 诊断图的运行编排、上下文预加载、事件流映射、受控后台 Wiki 沉淀与
Worker 侧 Postgres 完整审计落库。不涉及 HTTP / SSE / Redis 队列消费。
"""
