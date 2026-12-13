"""通用 Agent 工具执行与安全治理运行时 (Runtime).

子模块:
  - ``policy``: 模型档位、运行上限、预算评估与异常归类
  - ``execution_context``: 统一运行上下文与硬预算追踪
  - ``permissions`` / ``tool_filter``: fail-closed 三态权限与工具过滤
  - ``tool_executor``: 单工具权限/审批/超时/截断与审计执行
  - ``react_loop``: 只读并发分批 + ReAct 多轮循环
  - ``stream_sink``: 流式事件旁路
"""
