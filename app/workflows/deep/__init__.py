"""Deep diagnosis graph package."""

from app.workflows.deep.state import DeepDiagnosisState


def build_deep_graph(*, investigate=False):
    """Lazily build the deep evidence diagnosis graph."""
    from app.workflows.deep.graph import build_deep_graph as build

    return build(investigate=investigate)


__all__ = ["DeepDiagnosisState", "build_deep_graph"]
