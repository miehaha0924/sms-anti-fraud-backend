from datetime import date

import pytest

from scripts.real_full_e2e import assert_date_result, normalize_openai_base_url, validate_clean_plan


def test_normalize_openai_base_url_accepts_chat_completions_endpoint():
    assert (
        normalize_openai_base_url("https://api.longcat.chat/openai/v1/chat/completions")
        == "https://api.longcat.chat/openai/v1"
    )
    assert normalize_openai_base_url("https://api.longcat.chat/openai/v1/") == "https://api.longcat.chat/openai/v1"


def test_validate_clean_plan_rejects_partial_or_existing_results():
    clean = {
        "task_date": str(date(2026, 6, 1)),
        "batch_status": {"pending": 1},
        "sms_records": 0,
        "caller_results": 0,
        "day_end_diffs": 0,
    }
    validate_clean_plan([clean])

    dirty = {**clean, "sms_records": 1}
    with pytest.raises(RuntimeError, match="不是全新 pending 状态"):
        validate_clean_plan([dirty])


def test_assert_date_result_requires_completed_day_end_status():
    result = {
        "task_date": "2026-06-01",
        "mode": "rule_only",
        "counts": {
            "failed_batches": 0,
            "pending_batches": 0,
            "sms_records": 1,
            "raw_processed": 1,
            "caller_results": 1,
            "distinct_processed_callers": 1,
            "day_end_status": "done",
        },
        "day_end": {"diffs": 0},
        "api": {"callers": 1, "diffs": 0},
    }
    assert_date_result(result)

    result["counts"]["day_end_status"] = "pending"
    with pytest.raises(RuntimeError, match="日终状态不是 done"):
        assert_date_result(result)
