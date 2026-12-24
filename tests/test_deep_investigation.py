"""Deep 调查离线回放：不访问模型、外部工具或事实库。"""

import json
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.workflows.deep.nodes.evidence_reducer import evidence_reducer_node
from app.workflows.deep.nodes.rca_judge import rca_judge_node
from app.workflows.deep.nodes.remediation_planner import remediation_planner_node
from app.workflows.diagnosis.runner import run_diagnosis_graph
from app.core.config import settings
from langchain_core.messages import AIMessage


class ScriptedModel:
    """只替代模型边界，让真实的工具权限、ReAct、归并与事件映射参与回放。"""

    def bind(self, **kwargs):
        return self

    def bind_tools(self, tools):
        return SimpleNamespace(
            astream=lambda messages: self.stream(messages, tools[0].name)
        )

    async def stream(self, messages, tool):
        calls = [] if len(messages) > 2 else [{"id": "t1", "name": tool, "args": {}}]
        yield AIMessage(
            content="私有消息",
            tool_calls=calls,
            usage_metadata=dict(input_tokens=2, output_tokens=1, total_tokens=3),
        )

    async def ainvoke(self, messages):
        data = json.loads(messages[-1]["content"])
        hypotheses = data["hypotheses"]
        facts = data["facts"]
        available = data["available"]
        checks = []
        for name in available:
            if getattr(self, "pair", False) and name == "redis.limit_history":
                continue
            if not name.startswith("kb.") or getattr(self, "include_kb", False):
                checks.append(
                    dict(
                        tests=["H1", "H2"],
                        probe=name,
                        question="请复核",
                        basis=list(facts),
                    )
                )
        preferred = None
        if facts:
            first = next(iter(facts.values()))
            idx = (
                0
                if first.get("drop_at")
                or first.get("oom")
                or first["probe"] == "redis.memory_pair"
                else 1
            )
            hypotheses[idx]["support"] = list(facts)
            preferred = hypotheses[idx]["id"]
        if facts and getattr(self, "repeat", False):
            checks = [
                dict(probe="redis.limit_history", question="换种说法重查", tests=["H1"])
            ]
        if facts and getattr(self, "conflict", False):
            hypotheses[0]["against"] = list(facts)
        return AIMessage(
            content=json.dumps(
                dict(hypotheses=hypotheses, checks=checks, preferred=preferred)
            ),
            usage_metadata=dict(input_tokens=3, output_tokens=2, total_tokens=5),
        )


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def replay(self, query="Redis 内存 98% instance=cache-a"):
        self.events = [
            e async for e in run_diagnosis_graph(query, diagnosis_mode="deep")
        ]
        kinds = [e["type"] for e in self.events]
        self.assertNotIn(
            "error", kinds, [e["message"] for e in self.events if e["type"] == "error"]
        )
        self.assertNotIn("step_token", kinds)
        self.assertEqual(kinds.count("report"), 1)
        self.assertEqual(kinds.count("rca"), 1)
        return next(e["data"]["rca"] for e in self.events if e["type"] == "rca")

    async def test_choices_depend_on_observation(self):
        for drop, probe in [
            (True, "redis.used_around_limit_change"),
            (False, "redis.used_growth"),
        ]:
            self.drop = drop
            rca = await self.replay()
            self.assertEqual(rca["verdict"], "supported", rca)
            plans = [
                e["data"]["checks"][0]["probe"]
                for e in self.events
                if e["type"] == "evidence_plan"
            ]
            self.assertEqual(plans, ["redis.limit_history", probe])
            self.assertEqual(rca["supporting_evidence_ids"], ["ev_0", "ev_1"])
            stats = next(e["data"] for e in self.events if e["stage"] == "stats")
            self.assertEqual(stats["total_tokens"], 27)
        self.assertEqual(len(self.calls), 4)

    async def test_conclusive_first_round_conflict_and_duplicate(self):
        self.model.pair = True
        rca = await self.replay()
        self.assertEqual((rca["rounds"], rca["verdict"]), (1, "supported"))
        self.model.conflict = True
        rca = await self.replay()
        self.assertFalse(rca["supporting_evidence_ids"])
        self.assertEqual(rca["counter_evidence_ids"], ["ev_0"])
        self.model.pair = self.model.conflict = False
        self.model.repeat = True
        rca = await self.replay()
        self.assertEqual((rca["rounds"], rca["stop_reason"]), (1, "no_viable_check"))
        self.assertEqual(len(self.calls), 3)

    async def test_invalid_fields_and_cancellation(self):
        from app.workflows.deep.investigation import Proposal

        with self.assertRaises(ValueError):
            Proposal.model_validate(dict(hypotheses=[], checks=[], command="write"))
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def waiting(messages):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(self.model, "ainvoke", side_effect=waiting):
            task = asyncio.create_task(self.replay())
            await asyncio.wait_for(started.wait(), timeout=10)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(cancelled.is_set())
        self.wiki.assert_not_called()

    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 60
        self.model = ScriptedModel()
        self.calls = []
        self.drop = True
        self.enterContext(patch.object(settings, "deep_investigation_max_rounds", 2))
        self.enterContext(patch.object(settings, "deep_diagnosis_enabled", True))
        self.enterContext(patch.object(settings, "harness_max_total_tokens", 0))
        self.enterContext(
            patch("app.ai.llm.factory.get_chat_llm", return_value=self.model)
        )
        self.enterContext(
            patch("app.workflows.diagnosis.deep_context.recall_block", return_value="")
        )
        self.wiki = self.enterContext(
            patch("app.workflows.diagnosis.runner.schedule_wiki_ingest")
        )
        from app.ai.tools.prometheus import prom_query_range

        self.tools = [prom_query_range]
        self.enterContext(
            patch("app.ai.tools.loader.get_base_tools", return_value=self.tools)
        )
        self.enterContext(
            patch("app.ai.tools.prometheus.query_range_data", self.series)
        )

    async def test_wrong_target_and_unknown_target(self):
        rca = await self.replay("Redis 98% instance=cache-b")
        self.assertEqual(rca["gap_refs"], ["ev_0"])
        self.assertEqual(rca["verdict"], "inconclusive")
        rca = await self.replay("Redis 98%")
        self.assertEqual(rca["rounds"], 0)
        self.assertEqual(rca["stop_reason"], "no_viable_check")
        self.assertEqual(len(self.calls), 1)
        self.wiki.assert_not_called()

    async def test_worker_retry_keeps_separate_investigations(self):
        from app.workflows.diagnosis import audit_runner as audit, deep_context

        repo, runs, records = AsyncMock(), AsyncMock(), AsyncMock()
        task = {
            "incident_id": "inc",
            "incident_group_id": "group",
            "diagnosis_mode": "deep",
            "payload": {
                "query": "Redis 内存告警",
                "alert_id": "a",
                "instance": "cache-a",
            },
        }
        repo.get_task.return_value = task
        repo.investigation_alert.return_value = {"instance": "cache-a", "labels": {}}
        repo.get_incident_group.return_value = {"alert_count": 1}
        runs.list_runs_for_task.return_value = [{"id": "run", "input_ref": "input"}]
        records.create.return_value = "db-id"
        with (
            patch.object(audit, "incident_repository", repo),
            patch.object(deep_context, "incident_repository", repo),
            patch.object(audit, "agent_run_repository", runs),
            patch.object(audit, "evidence_repository", records),
        ):
            for _ in range(2):
                res = await audit.run_diagnosis_with_audit("task", task)
                self.assertEqual(res.total_tokens, 27)
                self.assertEqual(res.tool_call_count, 2)
        rows = [c.args[0] for c in records.create.await_args_list]
        ids = {
            e.content["rca"]["investigation_id"]
            for e in rows
            if e.type == "rca_judgement"
        }
        self.assertEqual(len(ids), 2)
        for identity in ids:
            events = [e for e in rows if e.metadata.get("investigation_id") == identity]
            self.assertEqual(sum(e.type == "investigation_plan" for e in events), 2)
            self.assertEqual(sum(e.type == "investigation_review" for e in events), 3)
            self.assertEqual(
                [e.metadata["ref"] for e in events if "ref" in e.metadata],
                ["ev_0", "ev_1", "ev_2"],
            )

    async def test_parallel_completion_order_does_not_define_refs(self):
        ready = asyncio.Event()
        self.model.include_kb = True

        async def lookup(args):
            if "告警规则" in args["query"]:
                await asyncio.wait_for(ready.wait(), 5)
            else:
                ready.set()
            return "运维手册"

        self.tools.append(SimpleNamespace(name="search_knowledge_base", ainvoke=lookup))
        rca = await self.replay()
        summaries = [
            e["data"]["metadata"] for e in self.events if e["type"] == "evidence"
        ]
        self.assertEqual(
            {m["ref"]: m["agent"] for m in summaries},
            {
                "ev_0": "log_agent",
                "ev_1": "metric_agent",
                "ev_2": "runbook_agent",
                "ev_3": "metric_agent",
            },
        )
        self.assertEqual(rca["supporting_evidence_ids"], ["ev_1", "ev_3"])
        self.assertEqual(sum(e["type"] == "candidates" for e in self.events), 2)

    async def test_no_progress_and_missing_usage(self):
        with patch.object(settings, "deep_investigation_max_rounds", 3):
            original = self.series

            async def interrupted(expr, *args):
                if "used_bytes" in expr:
                    raise TimeoutError
                return await original(expr, *args)

            with patch("app.ai.tools.prometheus.query_range_data", interrupted):
                rca = await self.replay()
                self.assertEqual(
                    (rca["rounds"], rca["stop_reason"]), (2, "no_progress")
                )
        with (
            patch.object(settings, "harness_max_total_tokens", 500),
            patch.object(self.model, "ainvoke", return_value=AIMessage(content="{}")),
        ):
            rca = await self.replay()
            self.assertEqual(
                (rca["rounds"], rca["stop_reason"]), (0, "budget_exhausted")
            )
            self.assertTrue(
                next(
                    e["data"]["usage_missing"]
                    for e in self.events
                    if e["stage"] == "stats"
                )
            )

    async def test_exhaustion_and_review_failure(self):
        with patch.object(settings, "harness_max_total_tokens", 4):
            self.assertEqual((await self.replay())["stop_reason"], "budget_exhausted")
            self.assertFalse(self.calls)
        with patch.object(settings, "deep_investigation_max_rounds", 1):
            self.assertEqual(
                (await self.replay("Redis instance=cache-b"))["stop_reason"],
                "round_limit",
            )
        with patch.object(self.model, "ainvoke", side_effect=TimeoutError):
            rca = await self.replay()
            self.assertEqual(rca["stop_reason"], "review_unavailable")
            self.assertEqual(rca["rounds"], 1)
            self.assertFalse(rca["supporting_evidence_ids"])
        self.wiki.assert_not_called()

    async def test_container_forks(self):
        from datetime import datetime, timezone
        import time

        end = int(time.time()) - 60
        stamp = datetime.fromtimestamp(end, timezone.utc).isoformat()
        inspect = AsyncMock()
        logs = AsyncMock(
            return_value=f"## docker logs worker (tail=50)\n{stamp} fatal private-log"
        )
        self.tools.extend(
            [
                SimpleNamespace(name="docker_inspect", ainvoke=inspect),
                SimpleNamespace(name="docker_logs", ainvoke=logs),
            ]
        )
        for oom in (True, False, None):
            inspect.return_value = json.dumps(
                dict(
                    container="worker",
                    finished_at=stamp,
                    oom=oom,
                    limit=100,
                    exit_code=137,
                )
            )
            rca = await self.replay("容器重启 container=worker")
            self.assertNotIn("private-log", str(self.events))
            probes = [
                e["data"]["checks"][0]["probe"]
                for e in self.events
                if e["type"] == "evidence_plan"
            ]
            self.assertEqual(
                probes,
                ["container.inspect"]
                + (
                    []
                    if oom is None
                    else ["container.memory" if oom else "container.logs"]
                ),
            )
            if oom is None:
                self.assertEqual(rca["verdict"], "inconclusive")
            elif oom:
                self.assertEqual(rca["verdict"], "supported")
        self.assertEqual(logs.await_count, 1)

    async def test_kb_probe_preserves_top3_structured_hits_in_outcomes_and_report(self):
        from app.ai.tools.knowledge import search_knowledge_base
        from app.workflows.deep.specialists.probes import bind_probe, observe

        long_preview = "现象说明：" + ("超长第一段内容" * 80)
        mysql_chapter = "MySQL On-Call SOP / 第二章 连接类问题 / 2.1 连接数打满 (Too many connections)"
        hits_meta = [
            {
                "source": "oncall_eval_runbooks.md",
                "chapter": "OnCall / Redis / Redis 连接池耗尽排查",
                "preview": f"[OnCall / Redis / Redis 连接池耗尽排查] {long_preview}",
                "score": 0.9123,
                "parent_id": "pid-1",
            },
            {
                "source": "mysql_oncall_sop.md",
                "chapter": mysql_chapter,
                "preview": (
                    f"[{mysql_chapter}] ## 2.1 连接数打满 #### 排查 "
                    "```sql SHOW VARIABLES LIKE 'max_connections'; ```"
                ),
                "score": 0.8456,
                "parent_id": "pid-2",
            },
            {
                "source": "0212__redis__high-mem.md",
                "chapter": "Redis 告警 / 内存碎片率排查",
                "preview": "[Redis 告警 / 内存碎片率排查] 关注 mem_fragmentation_ratio 与 swap 指标",
                "score": 0.7012,
                "parent_id": "pid-3",
            },
        ]
        self.tools.append(search_knowledge_base)
        self.model.include_kb = True

        seen_outcomes = []
        orig_ainvoke = self.model.ainvoke

        async def capture(messages):
            payload = json.loads(messages[-1]["content"])
            if payload.get("outcomes"):
                seen_outcomes.append(payload["outcomes"])
            return await orig_ainvoke(messages)

        with (
            patch(
                "app.ai.rag.retrieval.build_context",
                AsyncMock(return_value=(long_preview, 3, [h["source"] for h in hits_meta], hits_meta)),
            ),
            patch.object(self.model, "ainvoke", side_effect=capture),
        ):
            rca = await self.replay()

        # kb.pattern 与 kb.sop 两条探针在 outcomes 中均保留全部 3 条结构化命中
        kb_by_probe = {}
        for batch in seen_outcomes:
            for item in batch.values():
                if item.get("probe") in {"kb.pattern", "kb.sop"}:
                    kb_by_probe[item["probe"]] = item
        self.assertEqual(set(kb_by_probe), {"kb.pattern", "kb.sop"})
        for item in kb_by_probe.values():
            self.assertEqual(item["kind"], "context")
            self.assertEqual(len(item["hits"]), 3)
            self.assertEqual([h["parent_id"] for h in item["hits"]], ["pid-1", "pid-2", "pid-3"])
            self.assertTrue(all(len(h["snippet"]) <= 120 for h in item["hits"]))
            # 去重章节前缀后，120 字预算内能保留关键排查命令且不重复 [chapter]
            self.assertFalse(item["hits"][1]["snippet"].startswith(f"[{mysql_chapter}]"))
            self.assertIn("SHOW VARIABLES LIKE 'max_connections'", item["hits"][1]["snippet"])

        # 知识库证据严守 context 身份，不混入支持根因的现场事实引用
        self.assertEqual(rca["supporting_evidence_ids"], ["ev_1", "ev_3"])
        self.assertIn("ev_0", rca["context_refs"])

        # 最终报告 240 字展示窗内 3 篇命中标题/来源均可见
        report_text = next(e["data"]["report"] for e in self.events if e["type"] == "report")
        self.assertIn("命中 3 篇知识", report_text)
        self.assertIn("连接数打满", report_text)
        self.assertIn("内存碎片率", report_text)

        # 空命中仍触发 gap（不伪造 context）
        with patch(
            "app.ai.rag.retrieval.build_context",
            AsyncMock(return_value=("(知识库未命中相关内容)", 0, [], [])),
        ):
            empty_rca = await self.replay()
        self.assertIn("ev_0", empty_rca["gap_refs"])

        # 同一受限探针重复调用只执行一次底层检索
        build_mock = AsyncMock(
            return_value=(long_preview, 3, [h["source"] for h in hits_meta], hits_meta)
        )
        with patch("app.ai.rag.retrieval.build_context", build_mock):
            bound, _ = bind_probe(
                search_knowledge_base,
                {"probe": "kb.sop", "target": "cache-a", "start": 0, "end": 60},
                "Redis 内存高",
            )
            first_out, second_out = await asyncio.gather(bound.ainvoke({}), bound.ainvoke({}))
        self.assertEqual(build_mock.await_count, 1)
        self.assertEqual(first_out, second_out)

        # 自定义/mock 工具返回多段 Markdown 时同样能解析出全部 3 条并剥离重复前缀
        md_raw = (
            f"## 来源 1 | a.md | 章节: 第一章\n[第一章] {long_preview}\n\n"
            "## 来源 2 | b.md | 章节: 第二章\n[第二章] 第二篇核心步骤\n\n"
            "## 来源 3 | c.md | 章节: 第三章\n第三篇补充\n"
        )
        mock_tool = SimpleNamespace(name="search_knowledge_base", ainvoke=AsyncMock(return_value=md_raw))
        summary, obs = await observe(
            mock_tool,
            {"probe": "kb.sop", "target": "cache-a", "start": 0, "end": 60},
            "Redis 内存高",
        )
        self.assertLessEqual(len(summary), 240)
        self.assertEqual(len(obs["hits"]), 3)
        self.assertEqual([h["source"] for h in obs["hits"]], ["a.md", "b.md", "c.md"])
        self.assertEqual(obs["hits"][1]["snippet"], "第二篇核心步骤")
        self.assertIn("第二章", summary)
        self.assertIn("第三章", summary)

    async def series(self, expr, start, end, step):
        self.calls.append(expr)
        signal = expr.split("{")[0]
        if signal.startswith("container_"):
            return {
                "result": [
                    {
                        "metric": {"__name__": signal, "name": "worker"},
                        "values": [[t, "99"] for t in range(start, end + 1, step)],
                    }
                ]
            }
        result = []
        for selector in expr.split(" or "):
            name = selector.split("{")[0]
            before, after = (
                (16 if self.drop else 4, 4)
                if "max" in name
                else (3.92 if self.drop else 2, 3.92)
            )
            points = [
                [t, str(before if t < (start + end) / 2 else after)]
                for t in range(start, end + 1, step)
            ]
            result.append(
                {"metric": {"__name__": name, "instance": "cache-a"}, "values": points}
            )
        return {"result": result}


class LegacyRcaTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_invented_support_or_confidence(self):
        state = {
            "evidences": [
                {
                    "type": "metric_snapshot",
                    "summary": "CPU 97%",
                    "metadata": {"tool_call_count": 1},
                },
                {
                    "type": "infra_snapshot",
                    "summary": "timeout",
                    "content": {"error": True},
                },
                {"type": "log_excerpt", "summary": "手册模板"},
            ]
        }
        state.update(await evidence_reducer_node(state))
        for refs in ([], ["ev_999", "ev_1", "ev_2"]):
            response = SimpleNamespace(
                content=json.dumps(
                    {
                        "root_cause": "CPU",
                        "confidence": 0,
                        "supporting_evidence_ids": refs,
                    }
                )
            )
            with patch("app.ai.llm.factory.get_chat_llm") as model:
                model.return_value.ainvoke = AsyncMock(return_value=response)
                result = (await rca_judge_node(state))["rca"]
            self.assertEqual(result["confidence"], 0)
            self.assertEqual(result["supporting_evidence_ids"], [])
            self.assertEqual(result["verdict"], "inconclusive")
        with patch("app.ai.llm.factory.get_chat_llm", side_effect=TimeoutError):
            result = (await rca_judge_node(state))["rca"]
        self.assertFalse(result["supporting_evidence_ids"])
        self.assertNotEqual(result["confidence"], 1)
        steps = remediation_planner_node({"rca": result})["remediation"]["steps"]
        self.assertTrue(all(step.startswith("[只读]") for step in steps))
