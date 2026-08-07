from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, RateLimitError

from config.settings import LLMConfig


_JSON_OBJECT = re.compile(r"\{.*\}", re.S)

_EXCERPT_LIMIT = 800


def parse_llm_json(text: str) -> dict[str, Any]:
    match = _JSON_OBJECT.search(text)
    if not match:
        raise ValueError(f"模型未返回 JSON: {text[:120]}")
    return json.loads(match.group(0))


def _excerpt(value: str | None) -> str | None:
    if value is None:
        return None
    return value if len(value) <= _EXCERPT_LIMIT else value[:_EXCERPT_LIMIT] + "...[truncated]"


@dataclass(slots=True)
class LLMCallRecord:
    """单次 LLM 调用的可落库记录。"""

    scope: str
    prompt_chars: int
    response_chars: int | None
    prompt_tokens: int | None
    completion_tokens: int | None
    total_tokens: int | None
    elapsed_ms: int
    attempt: int
    status: str
    method: str | None
    model: str
    caller: str | None
    content_hash: str | None
    error: str | None
    prompt_excerpt: str | None
    response_excerpt: str | None
    task_date: Any = None
    batch_id: int | None = None


@dataclass(slots=True)
class LLMCallStats:
    total: int = 0
    success: int = 0
    failed: int = 0
    total_elapsed_ms: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    by_scope: dict[str, dict[str, int]] = field(default_factory=dict)

    def record(self, rec: LLMCallRecord) -> None:
        self.total += 1
        self.total_elapsed_ms += rec.elapsed_ms
        self.total_prompt_tokens += rec.prompt_tokens or 0
        self.total_completion_tokens += rec.completion_tokens or 0
        self.total_tokens += rec.total_tokens or 0
        bucket = self.by_scope.setdefault(rec.scope, {"success": 0, "failed": 0, "calls": 0, "elapsed_ms": 0})
        bucket["calls"] += 1
        bucket["elapsed_ms"] += rec.elapsed_ms
        if rec.status == "success":
            self.success += 1
            bucket["success"] += 1
        else:
            self.failed += 1
            bucket["failed"] += 1

    def as_dict(self) -> dict:
        return {
            "total": self.total,
            "success": self.success,
            "failed": self.failed,
            "total_elapsed_ms": self.total_elapsed_ms,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_completion_tokens": self.total_completion_tokens,
            "total_tokens": self.total_tokens,
            "by_scope": {scope: dict(values) for scope, values in self.by_scope.items()},
        }


class LLMClient:
    """纯 LLM 请求层：接收完整 prompt，返回解析后的 JSON dict。"""

    def __init__(self, config: LLMConfig):
        self.config = config
        self.client = AsyncOpenAI(
            base_url=config.api_base,
            api_key=config.api_key or "sk-dummy",
            timeout=config.timeout,
            max_retries=config.max_retries,
        )
        self._semaphore = asyncio.Semaphore(config.concurrency)
        self.call_count = 0
        self._records: list[LLMCallRecord] = []
        self._stats = LLMCallStats()

    @property
    def stats(self) -> LLMCallStats:
        return self._stats

    def drain_call_records(self) -> list[LLMCallRecord]:
        records, self._records = self._records, []
        return records

    def _record(
        self,
        *,
        scope: str,
        prompt: str,
        response_text: str | None,
        usage: Any,
        started: float,
        attempt: int,
        status: str,
        method: str | None,
        caller: str | None,
        content_hash: str | None,
        task_date: Any,
        batch_id: int | None,
        error: str | None,
    ) -> None:
        prompt_tokens = None
        completion_tokens = None
        total_tokens = None
        if usage is not None:
            prompt_tokens = getattr(usage, "prompt_tokens", None)
            completion_tokens = getattr(usage, "completion_tokens", None)
            total_tokens = getattr(usage, "total_tokens", None)
            if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
                total_tokens = prompt_tokens + completion_tokens
        record = LLMCallRecord(
            scope=scope,
            prompt_chars=len(prompt or ""),
            response_chars=len(response_text) if response_text is not None else None,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            attempt=attempt,
            status=status,
            method=method,
            model=self.config.model,
            caller=caller,
            content_hash=content_hash,
            error=error,
            prompt_excerpt=_excerpt(prompt),
            response_excerpt=_excerpt(response_text),
            task_date=task_date,
            batch_id=batch_id,
        )
        self._records.append(record)
        self._stats.record(record)

    async def complete(
        self,
        prompt: str,
        *,
        max_tokens: int | None = None,
        attempts: int = 3,
        scope: str = "sms_judge",
        caller: str | None = None,
        content_hash: str | None = None,
        task_date: Any = None,
        batch_id: int | None = None,
    ) -> dict[str, Any]:
        self.call_count += 1
        tokens = max_tokens or self.config.sms_max_tokens
        for attempt in range(attempts):
            started = time.perf_counter()
            try:
                async with self._semaphore:
                    response = await self.client.chat.completions.create(
                        model=self.config.model,
                        messages=[
                            {"role": "system", "content": self.config.system_prompt},
                            {"role": "user", "content": prompt},
                        ],
                        temperature=self.config.temperature,
                        max_tokens=tokens,
                    )
                content = response.choices[0].message.content or ""
                usage = getattr(response, "usage", None)
                self._record(
                    scope=scope,
                    prompt=prompt,
                    response_text=content,
                    usage=usage,
                    started=started,
                    attempt=attempt + 1,
                    status="success",
                    method=scope,
                    caller=caller,
                    content_hash=content_hash,
                    task_date=task_date,
                    batch_id=batch_id,
                    error=None,
                )
                return parse_llm_json(content)
            except (APIConnectionError, APITimeoutError, RateLimitError, ValueError) as exc:
                self._record(
                    scope=scope,
                    prompt=prompt,
                    response_text=None,
                    usage=None,
                    started=started,
                    attempt=attempt + 1,
                    status="failed",
                    method=scope,
                    caller=caller,
                    content_hash=content_hash,
                    task_date=task_date,
                    batch_id=batch_id,
                    error=f"{type(exc).__name__}: {exc}"[:1000],
                )
                if attempt == attempts - 1:
                    raise
                await asyncio.sleep(2 ** attempt)
            except APIStatusError as error:
                self._record(
                    scope=scope,
                    prompt=prompt,
                    response_text=None,
                    usage=None,
                    started=started,
                    attempt=attempt + 1,
                    status="failed",
                    method=scope,
                    caller=caller,
                    content_hash=content_hash,
                    task_date=task_date,
                    batch_id=batch_id,
                    error=f"{type(error).__name__}: {error}"[:1000],
                )
                if error.status_code < 500 or attempt == attempts - 1:
                    raise
                await asyncio.sleep(2 ** attempt)
        raise RuntimeError("LLM 调用重试耗尽")
