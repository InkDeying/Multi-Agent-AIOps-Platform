"""诊断完成后的受控后台 LLM Wiki 沉淀任务池.

把 Wiki 文件锁竞争与 LLM 摘要与核心诊断主链路彻底解耦, 避免报告已产出却拖成超时或
触发 Worker 重试；进程关闭时由 ``app.bootstrap.stop_runtime`` 调用 ``drain_background_wiki_tasks``
优雅排空。
"""

from __future__ import annotations

import asyncio

from loguru import logger

from app.ai.wiki.store import ingest_diagnosis

_background_wiki_tasks: set[asyncio.Task[None]] = set()
_WIKI_INGEST_TIMEOUT_SEC = 30.0


def schedule_wiki_ingest(
    *,
    query: str,
    report_text: str,
    signature: str,
    session_id: str,
    mode: str,
) -> asyncio.Task[None]:
    """把一次诊断报告提交到受控后台任务沉淀进 LLM Wiki."""

    async def _run() -> None:
        try:
            await asyncio.wait_for(
                ingest_diagnosis(
                    query=query,
                    report_text=report_text,
                    signature=signature,
                    session_id=session_id,
                    mode=mode,
                ),
                timeout=_WIKI_INGEST_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.warning(
                f"[DiagnosisRunner] wiki ingest 超时 ({_WIKI_INGEST_TIMEOUT_SEC}s), "
                f"已放弃 session={session_id}"
            )
        except asyncio.CancelledError:
            logger.debug(f"[DiagnosisRunner] wiki ingest 已取消 session={session_id}")
            raise
        except Exception as exc:
            logger.warning(
                f"[DiagnosisRunner] wiki ingest 异常 (忽略) session={session_id}: "
                f"{type(exc).__name__}: {exc}"
            )

    task = asyncio.create_task(_run())
    _background_wiki_tasks.add(task)
    task.add_done_callback(_background_wiki_tasks.discard)
    return task


async def drain_background_wiki_tasks(timeout_sec: float = 5.0) -> None:
    """进程优雅关闭时等待在途 Wiki 沉淀任务完成 (超时则取消)."""
    pending = [t for t in _background_wiki_tasks if not t.done()]
    if not pending:
        return
    _done, still_pending = await asyncio.wait(pending, timeout=timeout_sec)
    for task in still_pending:
        task.cancel()
    if still_pending:
        await asyncio.gather(*still_pending, return_exceptions=True)
