from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.utils.csv_reader import COLUMN_ALIASES


ENCODINGS = ("utf-8-sig", "utf-8", "gb18030")
DELIMITERS = (",", ";", "\t", "|")


@dataclass(slots=True)
class ParsedRow:
    row_no: int
    caller: str | None
    callee: str | None
    content: str | None
    receive_time: datetime | None
    raw_payload: dict[str, str]
    parse_error: str | None = None


@dataclass(slots=True)
class ParseResult:
    encoding: str
    delimiter: str
    header: list[str]
    rows: list[ParsedRow]
    missing_caller_rows: list[int]


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_header(header: list[str]) -> list[str]:
    return [item.strip() for item in header]


def _detect_columns(header: list[str]) -> dict[str, str]:
    normalized = {item.strip(): item for item in header}
    mapping: dict[str, str] = {}
    for standard, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            for key, original in normalized.items():
                if key.lower() == alias.lower():
                    mapping[standard] = original
                    break
            if standard in mapping:
                break
    return mapping


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _read_with_encoding(path: Path, encoding: str, delimiter: str) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding=encoding, newline="") as file:
        reader = csv.DictReader(file, delimiter=delimiter)
        header = _normalize_header(reader.fieldnames or [])
        if not header:
            raise ValueError("CSV 缺少表头")
        rows = [{key: (value or "") for key, value in row.items()} for row in reader]
        return header, rows


def _sniff_delimiter(sample: str) -> str | None:
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(DELIMITERS))
        return dialect.delimiter
    except csv.Error:
        return None


def _detect_format(path: Path) -> tuple[str, str, list[str], list[dict[str, str]]]:
    last_error: Exception | None = None
    for encoding in ENCODINGS:
        try:
            raw = path.read_text(encoding=encoding)
        except UnicodeDecodeError as exc:
            last_error = exc
            continue
        sample = raw[:8192]
        delimiter = _sniff_delimiter(sample)
        candidates = [delimiter] if delimiter else []
        for item in DELIMITERS:
            if item not in candidates:
                candidates.append(item)
        for candidate in candidates:
            try:
                header, rows = _read_with_encoding(path, encoding, candidate)
                if "caller" not in _detect_columns(header):
                    continue
                return encoding, candidate, header, rows
            except Exception as exc:  # noqa: BLE001 - try next delimiter
                last_error = exc
                continue
    if last_error:
        raise ValueError(f"无法解析 CSV: {last_error}") from last_error
    raise ValueError("CSV 缺少主叫号码列")


def parse_csv(path: str | Path) -> ParseResult:
    source = Path(path)
    encoding, delimiter, header, raw_rows = _detect_format(source)
    columns = _detect_columns(header)
    if "caller" not in columns:
        raise ValueError("CSV 缺少主叫号码列")

    parsed: list[ParsedRow] = []
    missing_caller_rows: list[int] = []
    for index, row in enumerate(raw_rows, start=2):
        payload = {key: row.get(key, "") for key in header}
        caller = (row.get(columns["caller"]) or "").strip()
        callee = (row.get(columns.get("callee", "")) or "").strip() or None
        content = (row.get(columns.get("content", "")) or "").strip() or None
        receive_time = _parse_time(row.get(columns.get("receive_time", "")))
        if not caller:
            missing_caller_rows.append(index)
            parsed.append(
                ParsedRow(
                    row_no=index,
                    caller=None,
                    callee=callee,
                    content=content,
                    receive_time=receive_time,
                    raw_payload=payload,
                    parse_error="missing_caller",
                )
            )
            continue
        parsed.append(
            ParsedRow(
                row_no=index,
                caller=caller,
                callee=callee,
                content=content,
                receive_time=receive_time,
                raw_payload=payload,
            )
        )
    return ParseResult(
        encoding=encoding,
        delimiter=delimiter,
        header=header,
        rows=parsed,
        missing_caller_rows=missing_caller_rows,
    )
