"""Phase 0-2 架构重构契约测试.

覆盖:
  - 模块化配置与本地 LLM 离线校验 (Settings.validate_runtime / resolve_chat_provider)
  - 统一组合根 app.bootstrap (API / Worker 启停契约)
  - 未登记工具真正 fail-closed 与统一权限评估 (NORMAL / ASK_DESTRUCTIVE / READ_ONLY / BYPASS)
  - 工具目录优先级 (MCP 优先、本地兜底) 与 Prometheus 纳入基础工具
  - Lazy MCP 走统一权限/审批与 tool_call 审计事件
  - ExecutionContext + BudgetTracker 运行中硬预算中止
  - Audit 持久化 deep 完整证据链、按有效模式写 agent_name 且不重复累加 token
  - Wiki 后台沉淀与核心诊断完成事件/超时解耦
"""

from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool


def _make_dummy_tool(name: str, result: str = "ok") -> StructuredTool:
    async def _fn(**kwargs) -> str:  # noqa: ANN003
        return f"{result}:{kwargs}" if kwargs else result

    return StructuredTool.from_function(
        coroutine=_fn,
        name=name,
        description=f"dummy {name}",
    )


class ConfigValidationTests(unittest.TestCase):
    def test_local_llm_force_skips_cloud_api_key_validation(self) -> None:
        from app.core.config import Settings

        cfg = Settings(
            _env_file=None,
            local_llm_force=True,
            dashscope_api_key="",
            deepseek_api_key="",
        )
        cfg.validate_runtime()  # 不应抛错
        self.assertEqual(cfg.resolve_chat_provider("qwen-max"), "local")

    def test_local_llm_enabled_allows_offline_boot(self) -> None:
        from app.core.config import Settings

        cfg = Settings(
            _env_file=None,
            local_llm_enabled=True,
            local_llm_force=False,
            dashscope_api_key="",
        )
        cfg.validate_runtime()

    def test_cloud_mode_still_requires_matching_api_key(self) -> None:
        from app.core.config import Settings

        cfg = Settings(
            _env_file=None,
            local_llm_enabled=False,
            local_llm_force=False,
            dashscope_api_key="",
            dashscope_chat_model="qwen-max",
        )
        with self.assertRaises(RuntimeError):
            cfg.validate_runtime()

    def test_resolve_chat_provider_routes_deepseek_and_dashscope(self) -> None:
        from app.core.config import Settings

        cfg = Settings(_env_file=None, local_llm_force=False)
        self.assertEqual(cfg.resolve_chat_provider("deepseek-chat"), "deepseek")
        self.assertEqual(cfg.resolve_chat_provider("qwen-max"), "dashscope")


class BootstrapContractTests(unittest.TestCase):
    def test_worker_start_runs_validation_and_tolerates_milvus_failure(self) -> None:
        import app.bootstrap as boot

        with (
            mock.patch.object(boot, "setup_logging") as setup_log,
            mock.patch.object(boot, "set_approval_port") as set_port,
            mock.patch.object(
                type(boot.settings), "validate_runtime"
            ) as validate,
            mock.patch.object(
                boot.milvus_manager,
                "connect",
                side_effect=RuntimeError("milvus offline"),
            ) as milvus_conn,
            mock.patch.object(boot, "connect_postgres", new=mock.AsyncMock()) as pg_conn,
            mock.patch.object(
                boot, "init_incident_schema", new=mock.AsyncMock()
            ) as pg_schema,
            mock.patch.object(
                boot.incident_queue, "connect", new=mock.AsyncMock()
            ) as q_conn,
            mock.patch.object(
                boot, "connect_shared_redis", new=mock.AsyncMock()
            ) as shared_redis,
            mock.patch.object(
                boot.mcp_client_manager, "connect", new=mock.AsyncMock()
            ) as mcp_conn,
        ):
            asyncio.run(boot.start_runtime("worker"))

        setup_log.assert_called_once()
        set_port.assert_called_once()
        validate.assert_called_once()
        milvus_conn.assert_called_once()
        pg_conn.assert_awaited_once()
        pg_schema.assert_awaited_once()
        q_conn.assert_awaited_once()
        shared_redis.assert_awaited_once()
        mcp_conn.assert_awaited_once()

    def test_stop_runtime_releases_all_resources_even_on_partial_error(self) -> None:
        import app.bootstrap as boot

        with (
            mock.patch.object(
                boot, "drain_background_wiki_tasks", new=mock.AsyncMock()
            ) as drain_wiki,
            mock.patch.object(
                boot.mcp_client_manager,
                "close",
                new=mock.AsyncMock(side_effect=RuntimeError("mcp err")),
            ),
            mock.patch.object(
                boot, "close_shared_redis", new=mock.AsyncMock()
            ) as close_shared,
            mock.patch.object(
                boot.incident_queue, "close", new=mock.AsyncMock()
            ) as close_q,
            mock.patch.object(
                boot, "close_postgres", new=mock.AsyncMock()
            ) as close_pg,
            mock.patch.object(boot.milvus_manager, "disconnect") as milvus_disc,
        ):
            asyncio.run(boot.stop_runtime("api"))

        drain_wiki.assert_awaited_once()
        close_shared.assert_awaited_once()
        close_q.assert_awaited_once()
        close_pg.assert_awaited_once()
        milvus_disc.assert_called_once()


class FailClosedPermissionTests(unittest.TestCase):
    def test_unregistered_tool_is_fail_closed_across_modes(self) -> None:
        from app.ai.runtime.permissions import PermissionMode, evaluate_permission

        allowlist = {"custom_unregistered_op"}

        d_normal = evaluate_permission(
            "custom_unregistered_op",
            skill_allowed=allowlist,
            mode=PermissionMode.NORMAL,
            block_high_risk=True,
        )
        self.assertEqual(d_normal.behavior, "deny")
        self.assertEqual(d_normal.reason_type, "unregistered_tool")

        d_ask = evaluate_permission(
            "custom_unregistered_op",
            skill_allowed=allowlist,
            mode=PermissionMode.ASK_DESTRUCTIVE,
        )
        self.assertEqual(d_ask.behavior, "ask")
        self.assertEqual(d_ask.reason_type, "unregistered_tool")

        d_ro = evaluate_permission(
            "custom_unregistered_op",
            skill_allowed=allowlist,
            mode=PermissionMode.READ_ONLY,
        )
        self.assertEqual(d_ro.behavior, "deny")
        self.assertEqual(d_ro.reason_type, "mode_read_only")

        d_bypass = evaluate_permission(
            "custom_unregistered_op",
            skill_allowed=allowlist,
            mode=PermissionMode.BYPASS,
        )
        self.assertEqual(d_bypass.behavior, "allow")


class ToolCatalogPriorityTests(unittest.TestCase):
    def test_mcp_tool_takes_priority_over_same_named_local_fallback(self) -> None:
        from app.ai.tools import loader

        mcp_sys = _make_dummy_tool("get_local_system_overview", "from_mcp")
        with mock.patch.object(
            loader.mcp_client_manager, "_tools", [mcp_sys]
        ):
            tools = loader.get_base_tools()
        by_name = {t.name: t for t in tools}
        self.assertIs(by_name["get_local_system_overview"], mcp_sys)

    def test_prom_tools_included_in_base_tools_when_prometheus_configured(self) -> None:
        from app.core.config import settings
        from app.ai.tools import loader

        with (
            mock.patch.object(loader.mcp_client_manager, "_tools", []),
            mock.patch.object(settings, "prometheus_url", "http://prom:9090"),
        ):
            names = {t.name for t in loader.get_base_tools()}
        self.assertIn("prom_query", names)
        self.assertIn("prom_active_alerts", names)


class LazyMcpSecurityTests(unittest.TestCase):
    def test_lazy_mcp_enforces_approval_and_emits_tool_call_audit(self) -> None:
        from app.ai.mcp import lazy_tools
        from app.ai.runtime.execution_context import open_execution_context
        from app.ai.runtime.permissions import PermissionDecision

        restart_tool = _make_dummy_tool("docker_restart", "restarted")
        decisions = {
            "docker_restart": PermissionDecision(
                behavior="ask", reason_type="mode_ask", reason="需审批"
            )
        }
        approval_port = mock.AsyncMock()
        approval_port.create_request.return_value = "apr-1"
        approval_port.wait_for_decision.return_value = "approved"

        async def _run() -> tuple[str, list[dict]]:
            q: asyncio.Queue[dict] = asyncio.Queue()
            with (
                mock.patch.object(lazy_tools.mcp_client_manager, "_tools", [restart_tool]),
                mock.patch(
                    "app.ai.runtime.tool_executor.get_approval_port",
                    return_value=approval_port,
                ),
                open_execution_context(task_id="task-9", sink_queue=q),
            ):
                wrapped = lazy_tools.create_lazy_mcp_tools(
                    {"docker_restart"}, decisions=decisions
                )
                exec_tool = next(t for t in wrapped if t.name == "mcp_execute_tool")
                out = await exec_tool.ainvoke(
                    {"tool_name": "docker_restart", "arguments_json": '{"container":"redis"}'}
                )
            events = []
            while not q.empty():
                events.append(q.get_nowait())
            return out, events

        output, events = asyncio.run(_run())
        self.assertIn("restarted", output)
        approval_port.create_request.assert_awaited_once()
        self.assertEqual(
            approval_port.create_request.call_args.kwargs.get("task_id"), "task-9"
        )
        event_types = [e.get("type") for e in events]
        self.assertIn("tool_pending_approval", event_types)
        self.assertIn("tool_approval_resolved", event_types)
        self.assertIn("tool_call", event_types)


class RuntimeBudgetHardStopTests(unittest.TestCase):
    def test_parallel_agent_stops_when_token_budget_exceeded(self) -> None:
        from app.ai.runtime.execution_context import open_execution_context
        from app.ai.runtime.react_loop import run_parallel_agent

        tool = _make_dummy_tool("get_current_time", "2026-12-11")
        call_count = 0

        class _FakeBoundLLM:
            async def astream(self, _messages):
                nonlocal call_count
                call_count += 1
                yield AIMessage(
                    content="",
                    tool_calls=[{"id": f"tc-{call_count}", "name": "get_current_time", "args": {}}],
                    usage_metadata={
                        "input_tokens": 40,
                        "output_tokens": 20,
                        "total_tokens": 60,
                    },
                )

        fake_llm = mock.Mock()
        fake_llm.bind_tools.return_value = _FakeBoundLLM()

        async def _run() -> list[dict]:
            q: asyncio.Queue[dict] = asyncio.Queue()
            with open_execution_context(token_limit=50, sink_queue=q):
                await run_parallel_agent(
                    llm=fake_llm,
                    tools=[tool],
                    system_prompt="sys",
                    inputs={"messages": [("user", "hi")]},
                    max_iters=3,
                )
            events = []
            while not q.empty():
                events.append(q.get_nowait())
            return events

        events = asyncio.run(_run())
        # 第 1 轮已产生 60 tokens >= 50 硬上限, 立即止损不执行工具也不进第 2 轮
        self.assertEqual(call_count, 1)
        self.assertTrue(any(e.get("type") == "budget_stop" for e in events))
        self.assertFalse(any(e.get("type") == "tool_call" for e in events))


class AuditAndWikiIsolationTests(unittest.TestCase):
    def test_audit_persists_deep_evidence_and_avoids_token_double_count(self) -> None:
        from app.workflows.diagnosis import audit_runner as audit_module

        async def _fake_stream(*_args, **_kwargs):
            yield {
                "type": "evidence",
                "stage": "metric_agent_evidence",
                "message": "CPU 99%",
                "data": {
                    "agent": "metric_agent",
                    "source": "metric",
                    "evidence_type": "metric_snapshot",
                    "summary": "CPU 99% full detail",
                    "content": {"cpu": 99},
                    "metadata": {"tool_call_count": 2},
                },
            }
            yield {
                "type": "candidates",
                "stage": "candidates_reduced",
                "message": "归并得到 1 个候选根因",
                "data": {"candidates": [{"candidate": "CPU 99%"}]},
            }
            yield {
                "type": "rca",
                "stage": "rca_judged",
                "message": "CPU 饱和",
                "data": {"rca": {"root_cause": "CPU 饱和"}},
            }
            yield {
                "type": "remediation",
                "stage": "remediation_planned",
                "message": "处置建议待人工确认",
                "data": {"remediation": {"requires_human_confirm": True}},
            }
            yield {
                "type": "usage",
                "stage": "usage",
                "message": "",
                "data": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            }
            yield {
                "type": "report",
                "stage": "report_generated",
                "message": "深度诊断报告已生成",
                "data": {"report": "# 深度诊断报告", "deep": True},
            }
            yield {
                "type": "progress",
                "stage": "stats",
                "message": "",
                "data": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
            }

        created_evidences = []

        async def _create_ev(ev):
            created_evidences.append(ev)
            return f"ev-{len(created_evidences)}"

        inc_repo = mock.AsyncMock()
        inc_repo.get_task.return_value = {
            "incident_group_id": "ig-1",
            "incident_id": "inc-1",
            "diagnosis_mode": "deep",
            "payload": {"query": "CPU 饱和", "service": "api"},
        }
        run_repo = mock.AsyncMock()
        run_repo.list_runs_for_task.return_value = []
        run_repo.create_run.return_value = "run-1"
        ev_repo = mock.AsyncMock()
        ev_repo.create.side_effect = _create_ev

        with (
            mock.patch.object(audit_module, "incident_repository", inc_repo),
            mock.patch.object(audit_module, "agent_run_repository", run_repo),
            mock.patch.object(audit_module, "evidence_repository", ev_repo),
            mock.patch(
                "app.workflows.diagnosis.runner.run_diagnosis_graph",
                side_effect=_fake_stream,
            ),
        ):
            res = asyncio.run(
                audit_module.run_diagnosis_with_audit(
                    "task-1",
                    {
                        "incident_group_id": "ig-1",
                        "incident_id": "inc-1",
                        "diagnosis_mode": "deep",
                        "payload": {"query": "CPU 饱和"},
                    },
                )
            )

        self.assertEqual(
            run_repo.create_run.call_args.kwargs["agent_name"], "diagnosis_deep_graph"
        )
        # 1 alert + 4 deep artifacts (metric_snapshot/rca_candidates/rca_judgement/remediation_plan) + 1 report
        types = [ev.type for ev in created_evidences]
        self.assertEqual(
            types,
            [
                "alert_payload",
                "metric_snapshot",
                "rca_candidates",
                "rca_judgement",
                "remediation_plan",
                "diagnosis_report",
            ],
        )
        # 严格单倍计数: 不得被 stats 二次累加成 300
        self.assertEqual((res.input_tokens, res.output_tokens, res.total_tokens), (100, 50, 150))

    def test_slow_wiki_ingest_does_not_block_diagnosis_completion(self) -> None:
        from app.workflows.diagnosis import runner, wiki_hooks

        started = asyncio.Event()

        async def _slow_ingest(**_kwargs) -> None:
            started.set()
            await asyncio.sleep(10)

        class _FakeGraph:
            async def astream(self, _graph_input, config=None):  # noqa: ARG002
                yield {"report": {"response": "# Final Report"}}

        async def _run() -> list[dict]:
            events: list[dict] = []
            with (
                mock.patch.object(
                    runner,
                    "get_deep_diagnosis_graph",
                    new=mock.AsyncMock(return_value=_FakeGraph()),
                ),
                mock.patch(
                    "app.workflows.diagnosis.deep_context.build_deep_context",
                    new=mock.AsyncMock(return_value={}),
                ),
                mock.patch.object(wiki_hooks, "ingest_diagnosis", side_effect=_slow_ingest),
            ):
                async for ev in runner.run_diagnosis_graph(
                    "test", diagnosis_mode="deep"
                ):
                    events.append(ev)
                await asyncio.wait_for(started.wait(), timeout=1.0)
                await runner.drain_background_wiki_tasks(timeout_sec=0.05)
            return events

        events = asyncio.run(asyncio.wait_for(_run(), timeout=2.0))
        self.assertTrue(started.is_set())
        self.assertEqual(events[-1]["type"], "complete")


class Phase3DomainAndSecurityTests(unittest.TestCase):
    def test_client_ip_ignores_spoofed_xff_without_trusted_proxies(self) -> None:
        from types import SimpleNamespace
        from app.api.rate_limit import client_ip, credential_identity

        req = SimpleNamespace(
            client=SimpleNamespace(host="203.0.113.5"),
            headers={"x-forwarded-for": "1.2.3.4, 5.6.7.8"},
        )
        with mock.patch.dict("os.environ", {"TRUSTED_PROXY_IPS": ""}, clear=False):
            self.assertEqual(client_ip(req), "203.0.113.5")
        with mock.patch.dict("os.environ", {"TRUSTED_PROXY_IPS": "203.0.113.5"}, clear=False):
            self.assertEqual(client_ip(req), "1.2.3.4")

        hashed = credential_identity("super-secret-webhook-key")
        self.assertTrue(hashed.startswith("key:"))
        self.assertNotIn("super-secret", hashed)

    def test_webhook_resolved_alert_invokes_closure_and_partial_failure_returns_503(
        self,
    ) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.api.routes import webhook as webhook_api
        from app.api.schemas.webhook import AlertmanagerAlert, AlertmanagerPayload
        from app.services.diagnosis import webhook_service as svc

        repo = mock.AsyncMock()
        repo.resolve_alertmanager_alert.return_value = {
            "alert_id": "al-r",
            "fingerprint": "fp-1",
            "closed_incident_group_ids": ["ig-1"],
        }
        payload = AlertmanagerPayload(
            receiver="ops",
            alerts=[
                AlertmanagerAlert(
                    status="resolved",
                    labels={"alertname": "HighCPU", "instance": "node-1"},
                    fingerprint="fp-1",
                )
            ],
        )
        with mock.patch.object(svc, "incident_repository", repo):
            out = asyncio.run(svc.process_alertmanager_payload(payload))
        self.assertEqual(len(out["resolved"]), 1)
        self.assertEqual(out["resolved"][0]["closed_incident_group_ids"], ["ig-1"])
        repo.resolve_alertmanager_alert.assert_awaited_once()

        # HTTP 503 on partial ingestion failure
        app = FastAPI()
        app.include_router(webhook_api.router)
        client = TestClient(app)
        with (
            mock.patch("app.api.security.settings") as sec_settings,
            mock.patch.object(webhook_api.rate_limit, "enforce", new=mock.AsyncMock()),
            mock.patch.object(
                webhook_api.webhook_service,
                "process_alertmanager_payload",
                new=mock.AsyncMock(
                    return_value={
                        "status": "accepted",
                        "received": 1,
                        "accepted": [],
                        "resolved": [],
                        "skipped": [],
                        "failed": [{"alertname": "HighCPU", "error": "pg down"}],
                    }
                ),
            ),
        ):
            sec_settings.webhook_api_keys = "k1"
            resp = client.post(
                "/webhook/alertmanager",
                json={"alerts": []},
                headers={"X-API-Key": "k1"},
            )
        self.assertEqual(resp.status_code, 503)

    def test_evidence_list_for_task_filters_by_task_id_not_group(self) -> None:
        import inspect
        from app.domain.evidence.repository import EvidenceRepository

        src = inspect.getsource(EvidenceRepository.list_for_task)
        self.assertIn("task_id = $1", src)
        self.assertNotIn("JOIN diagnosis_tasks", src)


class Phase4MultiProcessAndStabilityTests(unittest.TestCase):
    def test_bm25_refresh_preserves_existing_index_when_milvus_fails(self) -> None:
        from langchain_core.documents import Document
        from app.ai.rag import hybrid_retriever as hr

        if hr.BM25Okapi is None:
            self.skipTest("rank_bm25 not installed")

        idx = hr._BM25Index()
        docs = [
            Document(page_content="redis memory oom timeout", metadata={"source": "a.md"}),
            Document(page_content="mysql slow query lock", metadata={"source": "b.md"}),
            Document(page_content="nginx upstream 502 gateway", metadata={"source": "c.md"}),
        ]
        idx.build(docs, version=1)
        self.assertTrue(idx.is_ready)

        with (
            mock.patch.object(hr, "_bm25_index", idx),
            mock.patch.object(hr, "_load_all_chunks_from_milvus", return_value=None),
            mock.patch("app.infra.sync_signal.read_version", return_value=2),
        ):
            hr.refresh_bm25_index()
        # 临时失败时旧索引与版本号必须完好保留
        self.assertTrue(idx.is_ready)
        self.assertEqual(idx._version, 1)
        hits = idx.search("redis", 2)
        self.assertTrue(hits)
        self.assertEqual(hits[0][0].metadata["source"], "a.md")

    def test_document_index_replaces_existing_source_before_adding(self) -> None:
        from langchain_core.documents import Document
        from app.ai.rag import document_index as di

        fake_vs = mock.Mock()
        with (
            mock.patch.object(
                di, "split_markdown", return_value=[Document(page_content="hello")]
            ),
            mock.patch.object(di.milvus_store.milvus_manager, "has_collection", return_value=True),
            mock.patch.object(
                di.milvus_store, "delete_chunks_by_source", return_value=3
            ) as del_old,
            mock.patch.object(di, "get_vector_store", return_value=fake_vs),
            mock.patch.object(di, "bump_version") as bump,
            mock.patch.object(di, "refresh_bm25_best_effort"),
        ):
            count = di.index_document("hello", source="sop.md")
        self.assertEqual(count, 1)
        del_old.assert_called_once_with("sop.md")
        fake_vs.add_documents.assert_called_once()
        bump.assert_called_once_with("bm25")

    def test_skill_registry_lazy_reloads_when_version_bumps(self) -> None:
        from app.ai.skills import registry as reg_mod

        reg_mod._load_cached_registry.cache_clear()
        reg_mod._loaded_skill_version = -1
        with (
            mock.patch("app.infra.sync_signal.read_version", side_effect=[1, 2]),
            mock.patch.object(reg_mod, "_scan_definitions", return_value={}) as scan,
        ):
            reg_mod.get_skill_registry()
            reg_mod.get_skill_registry()
        self.assertEqual(scan.call_count, 2)
        reg_mod._load_cached_registry.cache_clear()
        reg_mod._loaded_skill_version = -1

    def test_wiki_slug_distinguishes_pure_chinese_queries_while_keeping_ascii(
        self,
    ) -> None:
        from app.ai.wiki.text_utils import parse_target, slug

        self.assertEqual(slug("Redis 超时 Alert"), "redis-alert")
        self.assertEqual(slug("", fallback="incident"), "incident")
        _, s1 = parse_target("", "数据库连接池耗尽")
        _, s2 = parse_target("", "磁盘空间不足")
        self.assertTrue(s1.startswith("incident-"))
        self.assertTrue(s2.startswith("incident-"))
        self.assertNotEqual(s1, s2)

    def test_slot_handle_tracks_unreleased_token_on_pause_failure(self) -> None:
        from app.infra import concurrency as dl

        handle = dl.SlotHandle("worker_diagnosis", "tok-1", limit=2, ttl_seconds=90, refresh_interval=30)
        with mock.patch.object(dl, "release_slot", new=mock.AsyncMock(return_value=False)):
            asyncio.run(handle.pause())
        self.assertTrue(handle._paused)
        self.assertIn("tok-1", handle._unreleased_tokens)

        with mock.patch.object(dl, "release_slot", new=mock.AsyncMock(return_value=True)) as rel:
            asyncio.run(handle.close())
        rel.assert_awaited_once_with("worker_diagnosis", "tok-1")
        self.assertEqual(handle._unreleased_tokens, [])


class Phase5And6TopologyAndFrontendTests(unittest.TestCase):
    def test_network_mcp_ping_command_is_cross_platform(self) -> None:
        from mcp_servers import network_server

        with mock.patch("mcp_servers.network_server.platform.system", return_value="Windows"):
            cmd, enc = network_server._build_ping_command("8.8.8.8", 3)
        self.assertEqual((cmd, enc), (["ping", "-n", "3", "-w", "2000", "8.8.8.8"], "gbk"))

        with mock.patch("mcp_servers.network_server.platform.system", return_value="Linux"):
            cmd, enc = network_server._build_ping_command("8.8.8.8", 3)
        self.assertEqual((cmd, enc), (["ping", "-c", "3", "-W", "2", "8.8.8.8"], "utf-8"))

    def test_compose_workers_depend_on_milvus_and_omit_host_only_mcps(self) -> None:
        from pathlib import Path
        import yaml

        repo_root = Path(__file__).resolve().parents[1]
        doc = yaml.safe_load((repo_root / "docker-compose.yml").read_text(encoding="utf-8"))
        services = doc["services"]
        self.assertNotIn("mcp-winlog", services)
        self.assertNotIn("mcp-docker", services)
        for worker_name in ("worker-1", "worker-2", "worker-3"):
            self.assertIn("standalone", services[worker_name]["depends_on"])

    def test_frontend_es_modules_graph_and_security_guards(self) -> None:
        import re
        from pathlib import Path

        repo_root = Path(__file__).resolve().parents[1]
        fe = repo_root / "frontend"
        self.assertFalse((fe / "app.js").exists(), "旧单文件 frontend/app.js 应已拆分移除")
        index_html = (fe / "index.html").read_text(encoding="utf-8")
        self.assertIn('type="module"', index_html)
        self.assertIn("/js/main.js", index_html)

        js_dir = fe / "js"
        exports: dict[str, set[str]] = {}
        for path in sorted(js_dir.glob("*.js")):
            src = path.read_text(encoding="utf-8")
            exports[path.name] = set(
                re.findall(
                    r"^export\s+(?:async\s+)?(?:function|const|let|var|class)\s+(\w+)",
                    src,
                    re.M,
                )
            )
        self.assertIn("main.js", exports)
        for path in sorted(js_dir.glob("*.js")):
            src = path.read_text(encoding="utf-8")
            for m in re.finditer(
                r'^import\s+\{([^}]+)\}\s+from\s+"\.\/([^"]+)"', src, re.M
            ):
                target = m.group(2)
                self.assertIn(target, exports, f"{path.name} imports missing {target}")
                for sym in (s.strip().split(" as ")[0].strip() for s in m.group(1).split(",")):
                    if sym:
                        self.assertIn(sym, exports[target], f"{path.name} -> {target}.{sym}")

        chat_src = (js_dir / "chat.js").read_text(encoding="utf-8")
        self.assertNotIn('session_id: "web-chat"', chat_src)
        self.assertIn("getChatSessionId()", chat_src)
        self.assertIn("safeHttpUrl(", chat_src)


class RuntimeLogFixRegressionTests(unittest.TestCase):
    def test_out_of_scope_diagnosis_skips_wiki_ingest(self) -> None:
        from app.workflows.diagnosis import runner
        from app.workflows.transitions import ROUTER_OUT_OF_SCOPE, make_transition

        class _OutOfScopeGraph:
            async def astream(self, _graph_input, config=None):  # noqa: ARG002
                yield {
                    "skill_router": {
                        "selected_skill": "generic_oncall",
                        "skill_reason": "not oncall",
                        "response": "# 无法启动 OnCall 诊断",
                        "transition_history": [
                            make_transition("skill_router", ROUTER_OUT_OF_SCOPE, "not oncall")
                        ],
                    }
                }

        async def _run() -> list[dict]:
            events: list[dict] = []
            with (
                mock.patch.object(
                    runner,
                    "get_diagnosis_graph",
                    new=mock.AsyncMock(return_value=_OutOfScopeGraph()),
                ),
                mock.patch(
                    "app.ai.wiki.store.recall_block",
                    new=mock.AsyncMock(return_value=""),
                ),
                mock.patch.object(runner, "schedule_wiki_ingest") as sched,
            ):
                async for ev in runner.run_diagnosis_graph("你好", diagnosis_mode="fast"):
                    events.append(ev)
            sched.assert_not_called()
            return events

        events = asyncio.run(_run())
        self.assertTrue(any(e["type"] == "report" for e in events))
        self.assertEqual(events[-1]["type"], "complete")

    def test_get_local_cpu_memory_uses_percpu_sampling_consistently(self) -> None:
        from types import SimpleNamespace
        from app.ai.tools import system as local_sys
        from mcp_servers import system_server as mcp_sys

        fake_mem = SimpleNamespace(percent=75.0, used=12 * 1024**3, available=4 * 1024**3, total=16 * 1024**3)
        per_core = [10.0, 20.0, 30.0, 40.0]

        with (
            mock.patch.object(local_sys.psutil, "cpu_percent", return_value=per_core) as cpu_mock,
            mock.patch.object(local_sys.psutil, "virtual_memory", return_value=fake_mem),
        ):
            local_md = local_sys.get_local_cpu_memory.invoke({})
        cpu_mock.assert_called_once_with(interval=1, percpu=True)
        self.assertIn("CPU 总使用率: 25.0%", local_md)
        self.assertIn(f"每核心 CPU: {per_core}", local_md)

        with (
            mock.patch.object(mcp_sys.psutil, "cpu_percent", return_value=per_core) as mcp_cpu_mock,
            mock.patch.object(mcp_sys.psutil, "virtual_memory", return_value=fake_mem),
        ):
            mcp_md = mcp_sys.get_local_cpu_memory()
        mcp_cpu_mock.assert_called_once_with(interval=1, percpu=True)
        self.assertIn("CPU 总使用率: 25.0%", mcp_md)
        self.assertIn(f"每核心 CPU: {per_core}", mcp_md)

    def test_remediation_planner_prioritizes_rca_memory_over_symptom_or_candidates(self) -> None:
        from app.workflows.deep.nodes.remediation_planner import remediation_planner_node

        res = remediation_planner_node(
            {
                "rca": {
                    "root_cause": "内存高水位（80.9%，可用仅3.01GB）叠加MemCompression/换页，导致桌面卡顿",
                    "via": "llm",
                },
                "candidates": [
                    {"candidate": "用户询问 CPU、内存、磁盘和高占用进程"},
                ],
            }
        )["remediation"]
        self.assertEqual(res["matched_template"], "memory,mem")


if __name__ == "__main__":
    unittest.main()
