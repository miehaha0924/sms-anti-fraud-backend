from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.services.importer.csv_parser import ParsedRow

DEFAULT_INTERVAL_SECONDS = 300
FALLBACK_ROWS_PER_BATCH = 30


@dataclass(slots=True)
class BatchSlice:
    batch_no: int
    window_start: datetime | None
    window_end: datetime | None
    rows: list[ParsedRow]


def _valid_rows(rows: list[ParsedRow]) -> list[ParsedRow]:
    return [row for row in rows if row.caller and not row.parse_error]


def _window_bounds(timestamp: datetime, interval_seconds: int) -> tuple[datetime, datetime]:
    epoch = int(timestamp.timestamp())
    start_epoch = epoch - (epoch % interval_seconds)
    start = datetime.fromtimestamp(start_epoch, tz=timestamp.tzinfo)
    end = start + timedelta(seconds=interval_seconds)
    return start.replace(tzinfo=None), end.replace(tzinfo=None)


def build_time_batches(
    rows: list[ParsedRow],
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
) -> list[BatchSlice]:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds 必须大于 0")

    valid = _valid_rows(rows)
    buckets: dict[tuple[int, int], list[ParsedRow]] = {}
    no_time_index = 0
    for row in valid:
        if row.receive_time:
            timestamp = int(row.receive_time.timestamp())
            key = (0, timestamp // interval_seconds)
        else:
            key = (1, no_time_index // FALLBACK_ROWS_PER_BATCH)
            no_time_index += 1
        buckets.setdefault(key, []).append(row)

    batches: list[BatchSlice] = []
    for batch_no, key in enumerate(sorted(buckets), start=1):
        batch_rows = buckets[key]
        window_start: datetime | None = None
        window_end: datetime | None = None
        if key[0] == 0:
            anchor = batch_rows[0].receive_time
            if anchor is not None:
                window_start, window_end = _window_bounds(anchor, interval_seconds)
        batches.append(
            BatchSlice(
                batch_no=batch_no,
                window_start=window_start,
                window_end=window_end,
                rows=batch_rows,
            )
        )
    return batches
