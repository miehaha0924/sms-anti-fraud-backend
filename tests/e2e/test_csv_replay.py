from datetime import date
from pathlib import Path

import pytest

from app.services.factory import build_pipeline
from app.utils.csv_reader import interval_batches, read_csv


ROOT = Path(__file__).parents[2]


def _read_day(day_prefix: str):
    rows = []
    for path in sorted((ROOT / "data").glob(f"{day_prefix}_part*.csv")):
        rows.extend(read_csv(path))
    if not rows:
        raise FileNotFoundError(f"data/{day_prefix}_part*.csv")
    return rows


@pytest.mark.parametrize(
    ("day_prefix", "expected_rows", "has_callee"),
    [("20260601", 5525, True), ("20260602", 7583, True), ("20260603", 348, True)],
)
async def test_real_csv_is_replayed_in_time_batches(day_prefix, expected_rows, has_callee):
    rows = _read_day(day_prefix)
    batches = interval_batches(rows, 300)
    pipeline = await build_pipeline("rule_only")
    task_date = rows[0].receive_time.date() if rows[0].receive_time else date(2026, 6, 1)
    for batch in batches:
        await pipeline.process_batch(batch, task_date)
    results = await pipeline.finish_task(task_date)
    assert pipeline.stats()["processed"] == expected_rows
    assert len(batches) > 1
    assert len(results) == len({row.caller for row in rows})
    assert any(row.profile["callee_count"] is not None for row in results) is has_callee


async def test_day1_cache_hit_ratio_matches_source_characteristics():
    rows = _read_day("20260601")
    pipeline = await build_pipeline("rule_only")
    for batch in interval_batches(rows):
        await pipeline.process_batch(batch, date(2026, 6, 1))
    assert pipeline.stats()["hit_ratio"] > 0.65
