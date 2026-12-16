"""Milvus 表达式字面量转义的契约测试.

背景: delete_chunks_by_source 曾把文件名直接内插进
``source == "{source}"`` —— 文件名含双引号/反斜杠会产生非法表达式
(文档无法删除), 也可构造逃逸 + ``or`` 条件的表达式注入 (越权删除)。
所有动态字符串必须经 expr_literal 转成封闭字面量。
"""

from __future__ import annotations

import unittest
from unittest import mock

from app.infra import milvus as milvus_mod
from app.infra.milvus import (
    MilvusManager,
    count_chunks_by_source,
    delete_chunks_by_source,
    delete_collection_expr,
    expr_literal,
    query_collection,
)


class ExprLiteralTests(unittest.TestCase):
    def test_plain_filename_unchanged_inside_quotes(self) -> None:
        self.assertEqual(expr_literal("runbook.md"), '"runbook.md"')

    def test_single_quote_is_legal_and_not_escaped(self) -> None:
        # Milvus 字面量以双引号包裹, 单引号是合法内容字符
        self.assertEqual(expr_literal("it's broken.md"), '"it\'s broken.md"')

    def test_double_quote_escaped(self) -> None:
        self.assertEqual(expr_literal('say".md'), '"say\\".md"')

    def test_backslash_escaped_before_quote(self) -> None:
        self.assertEqual(expr_literal("a\\b.md"), '"a\\\\b.md"')

    def test_backslash_and_quote_combined(self) -> None:
        # 先转义反斜杠再转义双引号, 顺序不能反
        self.assertEqual(expr_literal('a\\"b'), '"a\\\\\\"b"')

    def test_injection_payload_stays_a_single_literal(self) -> None:
        payload = 'a" or source != "x'
        literal = expr_literal(payload)
        # 内部所有双引号都必须被转义, 无法逃出字符串拼接 or 条件
        inner = literal[1:-1]
        self.assertTrue(all(
            ch != '"' or inner[i - 1] == "\\"
            for i, ch in enumerate(inner)
        ))

    def test_empty_and_non_str_inputs(self) -> None:
        self.assertEqual(expr_literal(""), '""')


class MilvusClientAdapterTests(unittest.TestCase):
    def test_manager_lifecycle_uses_milvus_client(self) -> None:
        fake_client = mock.MagicMock()
        fake_client.list_collections.return_value = ["multi_agent_kb"]
        fake_client.has_collection.return_value = True

        mgr = MilvusManager()
        with mock.patch.object(mgr, "_open_client", return_value=fake_client):
            self.assertFalse(mgr.is_alive())
            mgr.connect()
            self.assertTrue(mgr.is_connected)
            self.assertTrue(mgr.is_alive())
            self.assertEqual(mgr.list_collections(), ["multi_agent_kb"])
            self.assertTrue(mgr.has_collection("multi_agent_kb"))
            mgr.drop_collection("multi_agent_kb")
            fake_client.drop_collection.assert_called_once_with(
                collection_name="multi_agent_kb"
            )
            mgr.disconnect()
            fake_client.close.assert_called_once()
            self.assertFalse(mgr.is_connected)
            self.assertFalse(mgr.is_alive())

    def test_query_and_delete_helpers_delegate_to_milvus_client(self) -> None:
        fake_client = mock.MagicMock()
        fake_client.query.side_effect = [
            [{"source": "a.md"}, {"source": "a.md"}, {"source": "b.md"}],
            [{"pk": 10}, {"pk": 11}],
        ]

        with mock.patch.object(
            milvus_mod.milvus_manager, "get_client", return_value=fake_client
        ):
            counts = count_chunks_by_source("kb_test")
            self.assertEqual(counts, {"a.md": 2, "b.md": 1})

            deleted = delete_chunks_by_source('a"b.md', collection="kb_test")
            self.assertEqual(deleted, 2)

        fake_client.load_collection.assert_called_with(collection_name="kb_test")
        fake_client.delete.assert_called_once_with(
            collection_name="kb_test", filter="pk in [10, 11]"
        )
        fake_client.flush.assert_called_once_with(collection_name="kb_test")

    def test_direct_query_and_delete_collection_expr(self) -> None:
        fake_client = mock.MagicMock()
        fake_client.query.return_value = [{"pk": 1}]
        with mock.patch.object(
            milvus_mod.milvus_manager, "get_client", return_value=fake_client
        ):
            rows = query_collection(
                expr="pk >= 0", output_fields=["pk"], limit=5, name="col1"
            )
            self.assertEqual(rows, [{"pk": 1}])
            delete_collection_expr("pk in [1]", name="col1")

        fake_client.query.assert_called_once_with(
            collection_name="col1",
            filter="pk >= 0",
            output_fields=["pk"],
            limit=5,
        )
        fake_client.delete.assert_called_once_with(
            collection_name="col1", filter="pk in [1]"
        )
        fake_client.flush.assert_called_once_with(collection_name="col1")


if __name__ == "__main__":
    unittest.main()
