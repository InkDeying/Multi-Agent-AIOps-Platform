"""Repository for the Evidence Store."""

from __future__ import annotations

from typing import Any

from app.infra.db_helpers import acquire, json_dump, new_id, rows_to_dicts
from app.domain.evidence.models import EvidenceCreate

_JSON_KEYS = ("content", "metadata")


class EvidenceRepository:
    async def create(self, evidence: EvidenceCreate) -> str:
        evidence_id = new_id("ev")
        source = getattr(evidence.source, "value", evidence.source)
        # 优先取显式 task_id, 兼容仅在 metadata["task_id"] 传入的调用方
        task_id = evidence.task_id or (
            str(evidence.metadata["task_id"])
            if isinstance(evidence.metadata, dict) and evidence.metadata.get("task_id")
            else None
        )
        async with acquire() as conn:
            await conn.execute(
                """
                INSERT INTO evidence (
                    id, incident_group_id, incident_id, task_id, source, type,
                    summary, content, score, occurred_at, metadata
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9, $10, $11::jsonb)
                """,
                evidence_id,
                evidence.incident_group_id,
                evidence.incident_id,
                task_id,
                str(source),
                evidence.type,
                evidence.summary,
                json_dump(evidence.content),
                evidence.score,
                evidence.occurred_at,
                json_dump(evidence.metadata),
            )
        return evidence_id

    async def list_for_incident_group(
        self,
        incident_group_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        async with acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM evidence
                WHERE incident_group_id = $1
                ORDER BY created_at DESC
                LIMIT $2
                """,
                incident_group_id,
                limit,
            )
        return rows_to_dicts(rows, _JSON_KEYS)

    async def list_for_task(
        self, task_id: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        """严格按任务过滤证据 (兼容旧行 metadata->>'task_id'), 不再串入同组其它任务证据."""
        limit = max(1, min(limit, 500))
        async with acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT *
                FROM evidence
                WHERE task_id = $1
                   OR (task_id IS NULL AND metadata->>'task_id' = $1)
                ORDER BY created_at DESC
                LIMIT $2
                """,
                task_id,
                limit,
            )
        return rows_to_dicts(rows, _JSON_KEYS)


evidence_repository = EvidenceRepository()
