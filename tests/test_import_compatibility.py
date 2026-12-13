from __future__ import annotations

import importlib
import unittest


class ImportCompatibilityTests(unittest.TestCase):
    def test_current_entry_modules_import(self) -> None:
        for name in (
            "app.bootstrap",
            "app.main",
            "app.worker",
            "app.core.config",
            "app.core.ports",
            "app.core.severity",
            "app.infra.postgres",
            "app.infra.redis",
            "app.infra.queue",
            "app.infra.concurrency",
            "app.infra.rate_limiter",
            "app.infra.websearch",
            "app.domain.incidents.repository",
            "app.domain.evidence.repository",
            "app.domain.audit.repository",
            "app.domain.approvals.repository",
            "app.domain.chat_memory.store",
            "app.ai.llm.factory",
            "app.ai.runtime.policy",
            "app.ai.runtime.execution_context",
            "app.ai.runtime.tool_filter",
            "app.ai.runtime.tool_executor",
            "app.ai.runtime.react_loop",
            "app.ai.tools.loader",
            "app.ai.rag.query_transform",
            "app.ai.wiki.paths",
            "app.workflows",
            "app.workflows.fast",
            "app.workflows.fast.prompts",
            "app.workflows.fast.replan_policy",
            "app.workflows.fast.nodes.executor",
            "app.workflows.deep",
            "app.workflows.deep.prompts",
            "app.workflows.deep.nodes.evidence_reducer",
            "app.workflows.diagnosis.runner",
            "app.workflows.diagnosis.event_mapper",
            "app.workflows.diagnosis.wiki_hooks",
            "app.workflows.diagnosis.audit_runner",
            "app.services.diagnosis.intake_service",
            "app.services.diagnosis.stream_service",
            "app.services.chat.chat_service",
            "app.services.chat.prompts",
            "app.services.ops.queue_service",
            "app.services.ops.health_service",
            "app.api.middleware",
            "app.api.routes.diagnosis",
            "app.api.routes.health",
            "app.api.routes.queue",
        ):
            with self.subTest(name=name):
                self.assertIsNotNone(importlib.import_module(name))


if __name__ == "__main__":
    unittest.main()
