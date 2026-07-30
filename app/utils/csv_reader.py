from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from app.schemas import RawSMS


COLUMN_ALIASES = {
    "caller": ["主叫号码", "主叫", "源号码", "发送方号码", "caller", "calling_number"],
    "callee": ["被叫号码", "被叫", "接收方号码", "callee", "called_number"],
    "content": ["短信内容", "内容", "content", "sms_content", "message"],
    "receive_time": ["时间", "处理时间", "发送时间", "receive_time", "time", "datetime"],
}


def detect_columns(header: list[str]) -> dict[str, str]:
    return {standard: alias for standard, aliases in COLUMN_ALIASES.items() for alias in aliases if alias in header}


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.strip())


def read_csv(path: str | Path) -> list[RawSMS]:
    source = Path(path)
    sample = source.read_text(encoding="utf-8-sig")[:8192]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    with source.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, delimiter=delimiter)
        columns = detect_columns(reader.fieldnames or [])
        if "caller" not in columns:
            raise ValueError("CSV 缺少主叫号码列")
        rows = []
        for row in reader:
            caller = (row.get(columns["caller"]) or "").strip()
            if not caller:
                continue
            rows.append(
                RawSMS(
                    caller=caller,
                    callee=(row.get(columns.get("callee", "")) or "").strip() or None,
                    content=(row.get(columns.get("content", "")) or "").strip() or None,
                    receive_time=_time(row.get(columns.get("receive_time", ""))),
                )
            )
    return rows


def interval_batches(rows: list[RawSMS], interval_seconds: int = 300) -> list[list[RawSMS]]:
    if interval_seconds <= 0:
        raise ValueError("interval_seconds 必须大于 0")
    batches: dict[tuple, list[RawSMS]] = {}
    no_time = 0
    for row in rows:
        if row.receive_time:
            timestamp = int(row.receive_time.timestamp())
            key = (0, timestamp // interval_seconds)
        else:
            key = (1, no_time // 30)
            no_time += 1
        batches.setdefault(key, []).append(row)
    return [batches[key] for key in sorted(batches)]
