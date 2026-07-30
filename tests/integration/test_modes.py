from datetime import date, datetime, timedelta

from app.schemas import RawSMS
from app.services.factory import build_pipeline


class FakeLLM:
    """Tracks call count; returns deterministic JSON dicts matching LLMClient.complete()."""

    def __init__(self):
        self.call_count = 0

    async def complete(self, prompt: str, *, max_tokens: int | None = None, attempts: int = 3, **kwargs) -> dict:
        self.call_count += 1
        if "号码画像" in prompt or "当日行为" in prompt:
            return {"label": "spam_sender", "category": "骚扰催收", "confidence": 0.9, "reason": "fake"}
        if "返利" in prompt:
            return {"label": "spam", "category": "利益诱导", "confidence": 0.9, "reason": "fake"}
        return {"label": "normal", "category": "正常信息", "confidence": 0.9, "reason": "fake"}


def sample_rows():
    start = datetime(2026, 6, 10, 9)
    return [
        RawSMS("13800000001", None, "普通见面提醒", start),
        RawSMS("13800000001", None, "普通见面提醒", start + timedelta(minutes=1)),
        RawSMS("13800000002", None, "兼职返利，先垫付后高额返利", start + timedelta(minutes=2)),
    ]


async def test_three_modes_use_llm_at_documented_split_points():
    task_date = date(2026, 6, 10)
    counts = {}
    for mode in ("rule_only", "caller_llm", "full_llm"):
        fake = FakeLLM()
        pipeline = await build_pipeline(mode, llm_client=fake)
        await pipeline.process_batch(sample_rows(), task_date)
        await pipeline.finish_task(task_date)
        counts[mode] = fake.call_count

    assert counts["rule_only"] == 0
    # caller_llm: 0 sms + 2 callers = 2
    assert counts["caller_llm"] == 2
    # full_llm: 2 unique sms + 2 callers = 4
    assert counts["full_llm"] == 4


async def test_cache_reuses_duplicate_judgment():
    pipeline = await build_pipeline("rule_only")
    await pipeline.process_batch(sample_rows(), date(2026, 6, 10))
    assert pipeline.stats()["hits"] == 1
