"""Fast diagnosis graph package."""

from app.workflows.fast.state import PlanExecuteState


def build_fast_graph():
    """Lazily build the fast Skill-Plan-Execute-Replan graph."""
    from app.workflows.fast.graph import build_fast_graph as build

    return build()


__all__ = ["PlanExecuteState", "build_fast_graph"]
