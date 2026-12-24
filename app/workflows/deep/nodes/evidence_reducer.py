"""EvidenceReducer：把专业 Agent 的 Evidence 归并为候选根因。

单轮模式按类型权重评分并输出稳定排序的候选根因；自主调查模式按轮次增量归并
``facts / outcomes / progress / round_summary``。类型分数只用于排序，失败或
缺失证据留在证据链，不能充当支持引用。
"""

from typing import Any

from loguru import logger

from app.workflows.deep.state import DeepDiagnosisState
from app.workflows.transitions import DEEP_EVIDENCE_REDUCED, make_transition


# 现场指标信息密度最高；运行环境其次；知识检索和历史经验作为辅助。
_EVIDENCE_BASE_SCORE: dict[str, float] = {
    "metric_snapshot": 1.0,
    "infra_snapshot": 0.90,
    "log_excerpt": 0.85,
    "runbook_match": 0.75,
    "incident_history": 0.60,
    "_default": 0.50,
}
# 限制候选文本和候选数量，避免下游 RCA prompt 无界增长。
_CANDIDATE_TEXT_LIMIT = 240
_CANDIDATES_TOP_K = 5


def is_error_evidence(evidence: dict[str, Any]) -> bool:
    """判断 Evidence 是否属于失败/缺失项（error_type、gap、零工具调用、content.error 或 stub）。"""
    metadata = evidence.get("metadata") or {}
    if metadata.get("error_type") or metadata.get("kind") == "gap" or metadata.get("tool_call_count") == 0:
        return True
    content = evidence.get("content") or {}
    return bool(content.get("error") or content.get("stub"))


def _score_evidence(evidence: dict[str, Any]) -> float:
    """按 Evidence type 评分；失败证据归零但不从证据链删除。"""
    if is_error_evidence(evidence):
        return 0.0
    evidence_type = str(evidence.get("type") or "")
    return _EVIDENCE_BASE_SCORE.get(
        evidence_type, _EVIDENCE_BASE_SCORE["_default"]
    )


def evidence_ref(index: int) -> str:
    """Return the in-memory evidence reference used throughout the deep graph."""
    return f"ev_{index}"


def ref_for(index, evidence):
    return (evidence.get("metadata") or {}).get("ref") or evidence_ref(index)


def evidence_kind(ev):
    if is_error_evidence(ev):
        return "gap"
    meta = ev.get("metadata") or {}
    if ev.get("type") not in ("metric_snapshot", "infra_snapshot"):
        return "context"
    return meta.get("kind", "fact")


_OUTCOME_KB_MAX_HITS = 3
_OUTCOME_KB_SNIPPET_CHARS = 120


def _compact_context_hits(observation: Any) -> list[dict[str, Any]]:
    """为控制器 outcomes 裁剪知识库结构化命中，控住上下文预算。"""
    raw_hits = observation.get("hits") if isinstance(observation, dict) else None
    if not isinstance(raw_hits, list):
        return []
    compact: list[dict[str, Any]] = []
    for item in raw_hits[:_OUTCOME_KB_MAX_HITS]:
        if not isinstance(item, dict):
            continue
        compact.append(
            {
                "source": str(item.get("source") or "")[:80],
                "chapter": str(item.get("chapter") or "")[:100],
                "score": item.get("score"),
                "snippet": str(item.get("snippet") or "")[:_OUTCOME_KB_SNIPPET_CHARS],
                "parent_id": str(item.get("parent_id") or "")[:64],
            }
        )
    return compact


def _reduce_round(state):
    facts = dict(state.get("facts", {}))
    outcomes = dict(state.get("outcomes", {}))
    assignments = state["evidence_plan"]["assignments"]
    progress = False
    for ev in state.get("evidences", []):
        meta = ev.get("metadata", {})
        check = assignments.get(meta.get("agent"))
        if not check or any(meta.get(k) != v for k, v in check["meta"].items()):
            continue
        ref = meta["ref"]
        if ref in outcomes:
            continue
        content = ev["content"]
        kind = evidence_kind(ev)
        if kind == "fact" and (not content.get("observation") or content.get("target") != check["target"]
                               or content.get("window") != [check["start"], check["end"]]):
            kind = "gap"
        outcome = {"kind": kind, "probe": check["probe"], "summary": ev["summary"][:320]}
        if kind == "context":
            hits = _compact_context_hits(content.get("observation"))
            if hits:
                outcome["hits"] = hits
        outcomes[ref] = outcome
        if kind == "fact":
            facts[ref] = {**outcome, **content["observation"], "tests": check["tests"]}
            progress = True
    return {
        "facts": facts, "outcomes": outcomes, "progress": progress,
        "round_summary": {"round_no": state["round_no"], "investigation_id": state["investigation_id"],
                          "fact_refs": sorted(facts)},
        "candidates": [dict(candidate=f["summary"], type=f["probe"], evidence_ids=[ref])
                       for ref, f in facts.items()],
        "transition_history": [make_transition("evidence_reducer", DEEP_EVIDENCE_REDUCED, f"facts={len(facts)}")],
    }


async def evidence_reducer_node(state: DeepDiagnosisState) -> DeepDiagnosisState:
    """归并 Evidence，生成稳定排序的候选根因列表。

    单轮模式下每条非 error Evidence 产生一个候选，排序键为 score 降序和 type 字典序，
    确保相同输入下结果稳定。自主调查模式下委托 ``_reduce_round`` 增量汇总本轮
    ``facts / outcomes / progress / round_summary`` 供控制器复核。
    """
    if state.get("investigation_id"):
        return _reduce_round(state)
    evidences = state.get("evidences") or []
    if not evidences:
        logger.warning("[deep] EvidenceReducer: 无 Evidence, 产空候选")
        return {
            "candidates": [],
            "transition_history": [
                make_transition(
                    "evidence_reducer", DEEP_EVIDENCE_REDUCED, "no evidence"
                )
            ],
        }

    # 先为每条 Evidence 分配稳定的内存引用，再统一计算失败引用。
    scored: list[tuple[int, float, dict[str, Any]]] = []
    error_refs: list[str] = []
    for index, evidence in enumerate(evidences):
        score = _score_evidence(evidence)
        if is_error_evidence(evidence):
            error_refs.append(ref_for(index, evidence))
        scored.append((index, score, evidence))

    # 失败引用单独保留，不混入支持证据。
    candidates_all: list[dict[str, Any]] = []
    for index, score, evidence in scored:
        if score <= 0:
            continue
        summary = str(evidence.get("summary") or "").strip()
        if not summary:
            continue
        candidate = {
            "candidate": summary[:_CANDIDATE_TEXT_LIMIT],
            "support_score": round(score, 3),
            "evidence_ids": [ref_for(index, evidence)],
            "source": str(evidence.get("source") or ""),
            "type": str(evidence.get("type") or ""),
        }
        agent = (evidence.get("metadata") or {}).get("agent")
        if agent:
            candidate["agent"] = agent
        candidates_all.append(candidate)

    # score 优先，type 作为稳定的第二排序键。
    candidates_all.sort(key=lambda item: (-item["support_score"], item["type"]))
    candidates = candidates_all[:_CANDIDATES_TOP_K]
    logger.info(
        f"[deep] EvidenceReducer: 收到 {len(evidences)} 条 Evidence "
        f"(error={len(error_refs)}), 得 {len(candidates)} 候选"
    )
    return {
        "candidates": candidates,
        "transition_history": [
            make_transition(
                "evidence_reducer",
                DEEP_EVIDENCE_REDUCED,
                f"evidences={len(evidences)} errors={len(error_refs)} "
                f"candidates={len(candidates)}",
            )
        ],
    }
