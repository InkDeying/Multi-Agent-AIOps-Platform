"""L4 智能体诊断工作流层: fast / deep 双诊断图、共享状态转换枚举与诊断编排引擎."""


def build_fast_graph():
    """懒加载并编译 fast 诊断图 (Skill Router -> Planner -> Executor -> Replanner)."""
    from app.workflows.fast import build_fast_graph as _build

    return _build()


def build_deep_graph():
    """懒加载并编译 deep 深度多专家诊断图."""
    from app.workflows.deep import build_deep_graph as _build

    return _build()


__all__ = ["build_fast_graph", "build_deep_graph"]
