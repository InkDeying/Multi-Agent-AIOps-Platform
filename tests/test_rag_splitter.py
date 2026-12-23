"""文档上传和批量入库共用的标题字段契约。"""

import unittest
from unittest.mock import patch

from app.ai.rag.splitter import split_markdown
from app.core.config import settings


class RagSplitterTests(unittest.TestCase):
    def test_plain_text_uses_empty_headers_without_an_embedding_prefix(self) -> None:
        for source in ("notes.txt", "notes.md"):
            with self.subTest(source=source):
                (chunk,) = split_markdown("没有标题的正文", source)
                self.assertEqual(chunk.page_content, "没有标题的正文")
                for field in ("h1", "h2", "h3", "chapter"):
                    self.assertEqual(chunk.metadata[field], "")

    def test_every_section_has_all_fields_even_when_heading_levels_change(self) -> None:
        chunks = split_markdown(
            "前言\n\n## 检查\n\n记录\n\n# 主机\n\n说明\n\n### 内存\n\n指标\n\n## 磁盘\n\n容量",
            "mixed.md",
        )
        self.assertEqual(
            [(c.metadata["h1"], c.metadata["h2"], c.metadata["h3"]) for c in chunks],
            [
                ("", "", ""),
                ("", "检查", ""),
                ("主机", "", ""),
                ("主机", "", "内存"),
                ("主机", "磁盘", ""),
            ],
        )
        self.assertEqual(chunks[3].metadata["chapter"], "主机 / 内存")
        self.assertTrue(chunks[3].page_content.startswith("[主机 / 内存]\n"))

    def test_utf8_bom_does_not_hide_the_first_heading(self) -> None:
        with patch.object(settings, "rag_parent_max_chars", 500):
            chunks = split_markdown("\ufeff# 服务\n\n" + "运行情况。" * 220, "service.md")
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertEqual(chunk.metadata["h1"], "服务")
            self.assertTrue(chunk.page_content.startswith("[服务]\n"))
