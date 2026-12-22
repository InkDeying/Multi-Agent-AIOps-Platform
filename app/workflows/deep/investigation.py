"""模型仅能提出假设和检查请求，执行范围、引用与停止条件由程序管理。"""

import asyncio
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.ai.runtime.execution_context import get_execution_context

HypothesisId = Literal["H1", "H2", "H3"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Hypothesis(Strict):
    id: HypothesisId
    claim: str = Field(min_length=1, max_length=160)
    falsifier: str = Field(min_length=1, max_length=160)
    support: list[str] = Field(default_factory=list, max_length=6)
    against: list[str] = Field(default_factory=list, max_length=6)


class CheckRequest(Strict):
    probe: str = Field(min_length=1, max_length=64)
    tests: list[HypothesisId] = Field(min_length=1, max_length=3)
    question: str = Field(min_length=1, max_length=180)
    basis: list[str] = Field(default_factory=list, max_length=4)


class Proposal(Strict):
    hypotheses: list[Hypothesis] = Field(max_length=3)
    checks: list[CheckRequest] = Field(max_length=4)
    preferred: HypothesisId | None = None
    confidence: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    gaps: list[str] = Field(default_factory=list, max_length=4)


def remaining(state) -> float:
    ctx = get_execution_context()
    if ctx and ctx.budget.exceeded_reason():
        return 0.0
    return max(0.0, state["limits"]["deadline"] - time.monotonic())


def timebox(state):
    seconds = remaining(state)
    if not seconds:
        raise TimeoutError("调查预算耗尽")
    return asyncio.timeout(seconds)
