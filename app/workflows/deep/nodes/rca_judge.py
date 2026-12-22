"""单轮使用模型，调查模式仅校验终局；无有效引用时不猜根因。"""

import json
import math
from typing import Any

from loguru import logger

from app.workflows.deep.state import DeepDiagnosisState
from app.workflows.deep.nodes.evidence_reducer import evidence_kind, ref_for
from app.domain.evidence.models import EvidenceSource
from app.workflows.deep.prompts import RCA_SYSTEM_PROMPT as _RCA_SYSTEM_PROMPT
from app.workflows.transitions import DEEP_RCA_JUDGED, make_transition


def _build_rca_user_prompt(
    candidates: list[dict[str, Any]], evidences: list[dict[str, Any]]
) -> str:
    """只组装候选和 summary，不把原始工具输出带入 RCA prompt。"""
    lines: list[str] = ["候选根因 (确定性初排):"]
    for index, candidate in enumerate(candidates):
        lines.append(
            f"  C{index}: score={candidate.get('support_score', 0):.2f} "
            f"type={candidate.get('type', '')} agent={candidate.get('agent', '-')}\n"
            f"     candidate: {candidate.get('candidate', '')[:200]}\n"
            f"     evidence_ids: {candidate.get('evidence_ids', [])}"
        )
    lines.extend(["", "关键证据 summary (按 ev_i 引用; 不展示 content 原文):"])
    for index, evidence in enumerate(evidences):
        marker = f" [{evidence_kind(evidence)}]"
        lines.append(
            f"  ev_{index}{marker}: source={evidence.get('source', '')} "
            f"type={evidence.get('type', '')}\n"
            f"     summary: {str(evidence.get('summary') or '')[:200]}"
        )
    lines.extend(["", "请按系统约束输出 JSON。"])
    return "\n".join(lines)


def _parse_rca_json(text: str) -> dict[str, Any]:
    """从可能带 markdown 围栏的 LLM 输出中提取 JSON 对象。"""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw[:4].lower() == "json":
            raw = raw[4:]
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no json object in rca output")
    parsed = json.loads(raw[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("rca output is not a json object")
    return parsed


def _rca_fallback(
    candidates: list[dict[str, Any]], reason: str
) -> dict[str, Any]:
    return {
        "root_cause": "证据不足，无法判定根因",
        "ranked_candidates": [item.get("candidate", "") for item in candidates],
        "supporting_evidence_ids": [],
        "reasoning": f"无法完成根因复核：{reason}",
        "confidence": None,
        "verdict": "inconclusive",
        "via": "fallback",
    }


def _rca_evidence(rca: dict[str, Any]) -> dict[str, Any]:
    """把 RCA 判定再次压成 Evidence，供 Report 统一引用。"""
    return {
        "source": str(EvidenceSource.RCA),
        "type": "rca",
        "summary": str(rca.get("root_cause") or "")[:500],
        "content": {"rca": rca},
        "metadata": {"agent": "rca_judge", "via": rca.get("via", "")},
    }


async def rca_judge_node(state: DeepDiagnosisState) -> DeepDiagnosisState:
    """终局只执行一次，候选权重不作为模型置信度。"""
    candidates = state.get("candidates") or []
    evidences = state.get("evidences") or []
    if state.get("investigation_id"):
        from app.workflows.deep.investigation_policy import finalize

        rca = finalize(state)
        return {
            "rca": rca,
            "transition_history": [make_transition("rca_judge", DEEP_RCA_JUDGED, rca["verdict"])],
        }
    kinds = {ref_for(i, e): evidence_kind(e) for i, e in enumerate(evidences)}
    if not candidates or "fact" not in kinds.values():
        # 所有 Evidence 都失败或没有可用摘要时，仍产出可解释的空 RCA。
        logger.warning("[deep] RCAJudge: 无候选, 跳过")
        rca = _rca_fallback(candidates, "没有有效现场证据")
        rca.update(via="empty", gap_refs=[r for r, k in kinds.items() if k == "gap"])
        return {
            "rca": rca,
            "evidences": [_rca_evidence(rca)],
            "transition_history": [
                make_transition("rca_judge", DEEP_RCA_JUDGED, "no candidates")
            ],
        }

    via = "llm"
    try:
        # report_model 用于判断质量；该节点不创建工具循环。
        from app.ai.llm.factory import get_chat_llm
        from app.ai.runtime.policy import get_agent_harness

        harness = get_agent_harness()
        llm = get_chat_llm(
            model=harness.report_model(), temperature=0, streaming=False
        )
        response = await llm.ainvoke(
            [
                ("system", _RCA_SYSTEM_PROMPT),
                ("human", _build_rca_user_prompt(candidates, evidences)),
            ]
        )
        raw = getattr(response, "content", "") or ""
        parsed = _parse_rca_json(raw if isinstance(raw, str) else str(raw))
        requested = parsed.get("supporting_evidence_ids", [])
        if not isinstance(requested, list):
            raise ValueError("invalid evidence ids")
        refs = list(dict.fromkeys(r for r in requested if isinstance(r, str) and kinds.get(r) == "fact"))
        confidence = parsed.get("confidence")
        if confidence is not None and (type(confidence) not in (float, int) or
                                       not math.isfinite(confidence) or not 0 <= confidence <= 1):
            raise ValueError("invalid confidence")
        cause = str(parsed.get("root_cause") or "").strip()[:500]
        usable = bool(refs and cause and confidence != 0)
        rca = {
            "root_cause": cause if usable else "证据不足，无法判定根因",
            "ranked_candidates": list(
                parsed.get("ranked_candidates")
                or [item.get("candidate", "") for item in candidates]
            ),
            "supporting_evidence_ids": refs if usable else [],
            "reasoning": str(parsed.get("reasoning") or "")[:600] if usable else "缺少可验证的根因引用",
            "confidence": confidence if usable or confidence == 0 else None,
            "verdict": "tentative" if usable else "inconclusive",
            "via": via,
        }
        logger.info(
            f"[deep] RCAJudge: root_cause={rca['root_cause'][:60]!r} "
            f"conf={rca['confidence']}"
        )
    except Exception as exc:
        # Provider、解析或配置任一失败都不能击穿整张 deep 图。
        logger.warning(f"[deep] RCAJudge unavailable: {type(exc).__name__}")
        via = "fallback"
        rca = _rca_fallback(candidates, type(exc).__name__)

    rca["gap_refs"] = [r for r, k in kinds.items() if k == "gap"]
    return {
        "rca": rca,
        "evidences": [_rca_evidence(rca)],
        "transition_history": [
            make_transition(
                "rca_judge",
                DEEP_RCA_JUDGED,
                f"via={via} conf={rca['confidence']}",
            )
        ],
    }
