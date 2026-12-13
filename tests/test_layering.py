"""分层收口的守护测试.

背景:
- api/skills.py 曾越过 Service 直连 Harness 并在路由文件里定义全部响应模型;
- rag_service.py 曾复制一份 Qwen 模型名单并硬编码 enable_thinking (Provider
  参数拼装), 与 harness/core/llm.py 的名单各自漂移。

本文件用源码断言防止这两类回流, 并覆盖 harness 侧 thinking 适配的行为。
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from unittest import mock

from app.ai.llm import factory as llm_module
from app.ai.llm.factory import get_chat_llm, supports_thinking

REPO_ROOT = Path(__file__).parent.parent
APP_ROOT = REPO_ROOT / "app"
SKILLS_API_SOURCE = (APP_ROOT / "api" / "routes" / "skills.py").read_text(encoding="utf-8")
RAG_SERVICE_SOURCE = (APP_ROOT / "services" / "chat" / "chat_service.py").read_text(
    encoding="utf-8"
)


def _iter_imported_modules(py_file: Path) -> set[str]:
    """解析单个 Python 文件的全部 import 目标模块名 (含函数内延迟导入与相对导入)."""
    rel = py_file.relative_to(REPO_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        module_parts = parts[:-1]
        base_parts = module_parts
    else:
        module_parts = parts
        base_parts = parts[:-1]

    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = base_parts[: len(base_parts) - node.level + 1]
                target = ".".join(up + ([node.module] if node.module else []))
                if target:
                    found.add(target)
                for alias in node.names:
                    if alias.name != "*":
                        found.add(f"{target}.{alias.name}" if target else alias.name)
            elif node.module:
                found.add(node.module)
                for alias in node.names:
                    if alias.name != "*":
                        found.add(f"{node.module}.{alias.name}")
    return found


def _matches_prefix(target: str, prefix: str) -> bool:
    return target == prefix or target.startswith(prefix + ".")


class LayeringGuardTests(unittest.TestCase):
    """全仓单向分层规则 (docs/ARCHITECTURE.md §10) 的 AST 守护测试."""

    # (目录相对 app/ 的路径, 禁止依赖的模块前缀集合, 例外文件相对路径)
    FORBIDDEN_IMPORT_RULES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
        (
            "core",
            ("app.", "fastapi"),
            (),
        ),
        (
            "infra",
            (
                "app.api",
                "app.services",
                "app.workflows",
                "app.ai",
                "app.domain",
                "fastapi",
            ),
            (),
        ),
        (
            "domain",
            (
                "app.api",
                "app.services",
                "app.workflows",
                "app.ai",
                "fastapi",
            ),
            (),
        ),
        (
            "ai",
            (
                "app.api",
                "app.services",
                "app.workflows",
                "app.domain",
                "fastapi",
            ),
            (),
        ),
        (
            "workflows/fast",
            (
                "app.api",
                "app.services",
                "app.workflows.diagnosis",
                "app.infra",
                "app.domain",
                "app.ai.wiki",
            ),
            (),
        ),
        (
            "workflows/deep",
            (
                "app.api",
                "app.services",
                "app.workflows.diagnosis",
                "app.infra",
                "app.domain.incidents",
                "app.domain.evidence.repository",
                "app.domain.audit",
                "app.domain.approvals",
                "app.domain.chat_memory",
                "app.ai.wiki",
            ),
            (),
        ),
        (
            "workflows/diagnosis",
            (
                "app.api",
                "app.services",
                "app.infra.queue",
                "app.domain.chat_memory",
            ),
            (),
        ),
        (
            "services",
            (
                "app.api",
                "fastapi",
            ),
            (),
        ),
        (
            "api/routes",
            (
                "app.infra",
                "app.domain",
                "app.ai",
                "app.workflows",
            ),
            # 零越层例外: 连 health / queue 路由也统一通过 app.services.ops 访问底层
            (),
        ),
    )

    def test_full_repo_unidirectional_layering(self) -> None:
        violations: list[str] = []
        for subdir, forbidden_prefixes, allowed_files in self.FORBIDDEN_IMPORT_RULES:
            allowed_set = set(allowed_files)
            for py_file in sorted((APP_ROOT / subdir).rglob("*.py")):
                rel = py_file.relative_to(REPO_ROOT).as_posix()
                if rel in allowed_set:
                    continue
                for target in sorted(_iter_imported_modules(py_file)):
                    # app.core 内部允许互导 app.core.*
                    if subdir == "core" and _matches_prefix(target, "app.core"):
                        continue
                    for prefix in forbidden_prefixes:
                        if prefix.endswith("."):
                            hit = target.startswith(prefix)
                        else:
                            hit = _matches_prefix(target, prefix)
                        if hit:
                            violations.append(f"{rel} -> {target} (forbidden: {prefix})")
        self.assertEqual(
            violations,
            [],
            "发现跨层反向/越层导入:\n  " + "\n  ".join(violations),
        )

    def test_skills_api_goes_through_service_not_ai(self) -> None:
        self.assertNotIn(
            "app.ai",
            SKILLS_API_SOURCE,
            "api/routes/skills.py 不得直连 ai 层, 应走 app/services/ops/skill_service.py",
        )
        self.assertIn("skill_service", SKILLS_API_SOURCE)

    def test_rag_service_has_no_provider_thinking_params(self) -> None:
        self.assertNotIn(
            "enable_thinking",
            RAG_SERVICE_SOURCE,
            "enable_thinking 是 Provider 参数, 只允许出现在 app/ai/llm/factory.py",
        )
        self.assertNotIn("_supports_thinking", RAG_SERVICE_SOURCE)

    def test_limiters_use_shared_redis_not_redis_streams(self) -> None:
        """限流与并发槽不得反向借用队列连接, 统一走 app.infra.redis."""
        for rel in ("app/infra/concurrency.py", "app/infra/rate_limiter.py"):
            imports = _iter_imported_modules(REPO_ROOT / rel)
            self.assertFalse(
                any(_matches_prefix(t, "app.infra.queue") for t in imports),
                f"{rel} 不得依赖 app.infra.queue",
            )

    def test_removed_legacy_packages_not_referenced(self) -> None:
        """已重构移除的旧顶层包与兼容壳不得在仓内残留任何导入."""
        forbidden_prefixes = (
            "app.agents",
            "app.common",
            "app.config",
            "app.db",
            "app.diagnosis_worker",
            "app.evidence",
            "app.exceptions",
            "app.harness",
            "app.incidents",
            "app.logging",
            "app.middleware",
            "app.orchestration",
            "app.queue",
            "app.schemas",
            "app.web_search",
            "app.workers",
        )
        for root_dir in (
            APP_ROOT,
            REPO_ROOT / "mcp_servers",
            REPO_ROOT / "scripts",
            REPO_ROOT / "benchmark",
            REPO_ROOT / "tests",
        ):
            for py_file in sorted(root_dir.rglob("*.py")):
                imports = _iter_imported_modules(py_file)
                for forbidden in forbidden_prefixes:
                    self.assertFalse(
                        any(_matches_prefix(t, forbidden) for t in imports),
                        f"{py_file.relative_to(REPO_ROOT)} 残留引用了已移除模块 {forbidden}",
                    )

    def test_deep_specialists_and_fast_executor_enforce_unified_permissions(self) -> None:
        """deep 专业 Agent 不得传 decisions=None; fast Executor 不得绕回 create_agent."""
        specialist_path = APP_ROOT / "workflows" / "deep" / "specialists" / "runner.py"
        specialist_tree = ast.parse(specialist_path.read_text(encoding="utf-8"))
        for node in ast.walk(specialist_tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if (
                        kw.arg == "decisions"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is None
                    ):
                        self.fail("specialists/runner.py 不得向 tool_runner 传 decisions=None")
        self.assertIn(
            "evaluate_tools_for_allowlist",
            specialist_path.read_text(encoding="utf-8"),
        )

        executor_imports = _iter_imported_modules(
            APP_ROOT / "workflows" / "fast" / "nodes" / "executor.py"
        )
        self.assertFalse(
            any("create_agent" in mod for mod in executor_imports),
            "fast/nodes/executor.py 不得导入绕过审批的 langchain create_agent",
        )


class SupportsThinkingTests(unittest.TestCase):
    def test_model_list_is_the_merged_single_source(self) -> None:
        # 合并了 rag_service 旧名单 (5 项) 与 llm 旧名单 (3 项)
        for model in ("qwen3-max", "qwen-plus-latest", "qwen-max-latest", "qwq-32b", "qvq-72b"):
            self.assertTrue(supports_thinking(model), model)

    def test_non_thinking_models_rejected(self) -> None:
        for model in ("", "deepseek-v4-pro", "llama3", "qwen2.5-7b", None):
            with self.subTest(model=model):
                # None/空串安全返回 False 而不是抛错
                self.assertFalse(supports_thinking(model or ""))


class GetChatLlmThinkingTests(unittest.TestCase):
    """验证 thinking 参数只在 DashScope 分支落到 extra_body (mock 构造, 无网络)."""

    def _chat_openai_kwargs(self, **call_kwargs):
        with mock.patch.object(llm_module, "ChatOpenAI") as ctor, \
                mock.patch.object(
                    llm_module, "_should_use_local_llm", return_value=False
                ):
            get_chat_llm(**call_kwargs)
        return ctor.call_args.kwargs

    def test_thinking_true_enables_for_supported_streaming_model(self) -> None:
        kwargs = self._chat_openai_kwargs(
            model="qwen3-max", streaming=True, thinking=True
        )
        self.assertEqual(kwargs["extra_body"], {"enable_thinking": True})

    def test_thinking_false_non_streaming_disables_for_supported_model(self) -> None:
        kwargs = self._chat_openai_kwargs(model="qwen3-max", streaming=False)
        self.assertEqual(kwargs["extra_body"], {"enable_thinking": False})

    def test_streaming_default_injects_nothing_for_supported_model(self) -> None:
        kwargs = self._chat_openai_kwargs(model="qwen3-max", streaming=True)
        self.assertNotIn("extra_body", kwargs)

    def test_thinking_ignored_for_unsupported_model(self) -> None:
        kwargs = self._chat_openai_kwargs(
            model="qwen2.5-7b", streaming=True, thinking=True
        )
        self.assertNotIn("extra_body", kwargs)

    def test_thinking_ignored_for_deepseek_provider(self) -> None:
        kwargs = self._chat_openai_kwargs(
            model="deepseek-v4-pro", streaming=True, thinking=True
        )
        # DeepSeek 分支剥离 enable_thinking, 默认关思考 (thinking 参数不作用于它)
        self.assertNotIn("enable_thinking", str(kwargs.get("extra_body")))


if __name__ == "__main__":
    unittest.main()
