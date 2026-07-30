from __future__ import annotations

from app.core.llm_client import LLMCallRecord, LLMClient
from app.models import LLMCallLog


def records_to_rows(records: list[LLMCallRecord]) -> list[LLMCallLog]:
    return [
        LLMCallLog(
            task_date=record.task_date,
            batch_id=record.batch_id,
            scope=record.scope,
            caller=record.caller,
            content_hash=record.content_hash,
            model=record.model,
            prompt_chars=record.prompt_chars,
            response_chars=record.response_chars,
            prompt_tokens=record.prompt_tokens,
            completion_tokens=record.completion_tokens,
            total_tokens=record.total_tokens,
            elapsed_ms=record.elapsed_ms,
            attempt=record.attempt,
            status=record.status,
            method=record.method,
            error=record.error,
            prompt_excerpt=record.prompt_excerpt,
            response_excerpt=record.response_excerpt,
        )
        for record in records
    ]


async def persist_llm_call_logs(session, llm_client: LLMClient) -> int:
    """把 LLMClient 缓存的调用记录落库，返回落库条数。"""
    records = llm_client.drain_call_records()
    if not records:
        return 0
    rows = records_to_rows(records)
    session.add_all(rows)
    await session.commit()
    return len(rows)
