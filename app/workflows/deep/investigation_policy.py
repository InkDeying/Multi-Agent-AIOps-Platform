"""与模型和存储无关的调查收敛、反证和引用规则。"""


def decide(
    *,
    completed,
    limit,
    budget_stop,
    review_error,
    supported,
    has_lead,
    progress,
    fresh_checks,
):
    partial = "tentative" if has_lead else "inconclusive"
    if review_error:
        return "finish", partial, review_error
    if supported:
        return "finish", "supported", "evidence_sufficient"
    if budget_stop:
        return "finish", partial, "budget_exhausted"
    if completed >= limit:
        return "finish", partial, "round_limit"
    if completed >= 2 and not progress:
        return "finish", partial, "no_progress"
    if not fresh_checks:
        return "finish", partial, "no_viable_check"
    return "collect", None, None


def seed_hypotheses(scope, query):
    """固定可验证命题的含义；H3 可由控制器按现场线索补充。"""
    if scope["instance"] and "redis" in (scope["service"] + query).lower():
        pairs = [
            ("Redis 内存上限下调导致占用率升高", "上限保持不变"),
            ("Redis 实际用量增长导致占用率升高", "实际用量稳定"),
        ]
    elif scope["container"]:
        pairs = [
            ("容器内存触及限制并发生 OOM 退出", "退出记录明确未发生 OOM"),
            ("容器进程异常退出", "正常退出或明确 OOM"),
        ]
    else:
        return []
    return [
        dict(id=f"H{i}", claim=c, falsifier=f, support=[], against=[])
        for i, (c, f) in enumerate(pairs, 1)
    ]


def validate_proposal(proposal, prior, facts):
    old = {h["id"]: h for h in prior}
    hypotheses = []
    ids = {h.id for h in proposal.hypotheses}
    if len(ids) != len(proposal.hypotheses) or not old.keys() <= ids:
        raise ValueError("假设重复或丢失")
    if proposal.preferred and proposal.preferred not in ids:
        raise ValueError("首选假设未登记")
    gaps = [s[:160] for s in proposal.gaps]
    for h in proposal.hypotheses:
        previous = old.get(h.id)
        if previous and h.claim != previous["claim"]:
            raise ValueError("已有命题被替换")
        valid = {ref for ref, f in facts.items() if h.id in f["tests"]}
        against = set(h.against) | set((previous or {}).get("against", []))
        if (against | set(h.support)) - valid or against.intersection(h.support):
            gaps.append(f"{h.id} 引用了无效或冲突证据，已排除")
        hypotheses.append(
            dict(
                h.model_dump(),
                support=sorted((set(h.support) & valid) - against),
                against=sorted(against & valid),
            )
        )
    return hypotheses, gaps


def select_checks(proposal, choices, facts, completed):
    ids = {h.id for h in proposal.hypotheses}
    selected = {}
    for request in proposal.checks:
        binding = choices.get(request.probe)
        if (
            not binding
            or not set(request.tests) <= ids
            or not set(request.basis) <= facts.keys()
        ):
            continue
        agent = binding["agent"]
        if agent in selected:
            if selected[agent]["key"] == binding["key"]:
                selected[agent]["tests"] = sorted(
                    set(selected[agent]["tests"] + request.tests)
                )
            continue
        if len(selected) < (2 if completed else 4):
            selected[agent] = {**binding, **request.model_dump()}
    return list(selected.values())


def assess(state):
    """仅支持已登记的因果规则；未知故障最高为待验证。"""
    h = next(
        (x for x in state.get("hypotheses", []) if x["id"] == state.get("preferred")),
        None,
    )
    if not h or h["against"] or state.get("confidence") == 0:
        return None, False
    facts = state.get("facts", {})
    evidence = {facts[r]["probe"]: facts[r] for r in h["support"] if r in facts}
    if not evidence:
        return None, False
    seeds = seed_hypotheses(state["scope"], state["input"])
    if not any(s["id"] == h["id"] and s["claim"] == h["claim"] for s in seeds):
        return h, False
    pair = evidence.get("redis.memory_pair", {})
    limit = pair.get("limit") or evidence.get("redis.limit_history")
    used = (
        pair.get("used")
        or evidence.get("redis.used_around_limit_change")
        or evidence.get("redis.used_growth")
    )
    if (
        h["claim"].startswith("Redis")
        and limit
        and used
        and limit["low"] > 0
        and used["last"] >= 0.9 * limit["last"]
    ):
        if h["id"] == "H1":
            drop = limit.get("drop_at", 0)
            return h, (
                limit["last"] <= 0.90 * limit["first"]
                and used["begin"] < drop <= used["finish"]
                and used["high"] <= 1.05 * used["low"]
                and limit["low"] == limit["last"]
                and limit["changes"] == 1
            )
        return h, limit["high"] == limit["low"] and used["last"] > used["first"] * 1.1
    exit_info = evidence.get("container.inspect")
    memory = evidence.get("container.memory")
    if (
        h["claim"].startswith("容器")
        and exit_info
        and memory
        and exit_info["oom"]
        and (exit_info["limit"] or 0) > 0
    ):
        return h, h["id"] == "H1" and memory["last"] >= exit_info["limit"] * 0.90
    return h, False


def finalize(state):
    lead, supported = assess(state)
    verdict = state["verdict"]
    if verdict == "supported" and not supported:
        verdict = "tentative"
    if not lead:
        verdict = "inconclusive"
    outcomes = state.get("outcomes", {})
    return {
        "investigation_id": state["investigation_id"],
        "rounds": state["round_no"],
        "scope": state["scope"],
        "root_cause": lead["claim"] if lead else "证据不足，无法判定根因",
        "verdict": verdict,
        "stop_reason": state["stop_reason"],
        "via": "investigation",
        "hypotheses": state["hypotheses"],
        "ranked_candidates": [h["claim"] for h in state["hypotheses"]],
        "supporting_evidence_ids": lead["support"] if lead else [],
        "counter_evidence_ids": sorted(
            {r for h in state["hypotheses"] for r in h["against"]}
        ),
        "gap_refs": [r for r, o in outcomes.items() if o["kind"] == "gap"],
        "context_refs": [
            ev["metadata"]["ref"]
            for ev in state.get("evidences", [])
            if ev.get("metadata", {}).get("kind") == "context"
        ],
        "gaps": state["gaps"],
        "confidence": state.get("confidence")
        if lead or state.get("confidence") == 0
        else None,
        "reasoning": "；".join(state["facts"][r]["summary"] for r in lead["support"])
        if lead
        else "无充分现场观测或存在未解决的反证。",
    }
