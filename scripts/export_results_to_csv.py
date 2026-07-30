from __future__ import annotations

import argparse
import asyncio
import csv
import json
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import text

from app.database import SessionLocal


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = ROOT / "output"

RESULT_TABLES = (
    "sms_record",
    "caller_result",
    "daily_task",
    "day_end_diff",
    "candidate_rule",
    "fraud_cluster",
    "blacklist_traceback",
)


def serialize_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, datetime) else value.isoformat()
    return str(value)


async def export_table(
    session,
    table_name: str,
    output_dir: Path,
    task_date: date | None,
) -> dict[str, int | str]:
    sql = f"SELECT * FROM {table_name}"
    params: dict[str, object] = {}
    if task_date is not None:
        sql += " WHERE task_date = :task_date"
        params["task_date"] = task_date
    sql += " ORDER BY id"

    result = await session.execute(text(sql), params)
    rows = result.mappings().all()
    output_path = output_dir / f"{table_name}.csv"

    if not rows:
        output_path.write_text("", encoding="utf-8-sig")
        return {"table": table_name, "path": str(output_path), "rows": 0}

    fieldnames = list(rows[0].keys())
    with output_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: serialize_cell(row[key]) for key in fieldnames})

    return {"table": table_name, "path": str(output_path), "rows": len(rows)}


async def run(output_dir: Path, task_date: date | None) -> list[dict[str, int | str]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    summaries: list[dict[str, int | str]] = []
    async with SessionLocal() as session:
        for table_name in RESULT_TABLES:
            summaries.append(await export_table(session, table_name, output_dir, task_date))
    return summaries


def main() -> None:
    parser = argparse.ArgumentParser(description="将 PostgreSQL 中的研判及日终结果导出为 CSV")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="导出目录，默认项目根目录下的 output/",
    )
    parser.add_argument("--date", type=date.fromisoformat, help="仅导出指定自然日 YYYY-MM-DD")
    args = parser.parse_args()

    summaries = asyncio.run(run(args.output_dir.resolve(), args.date))
    for item in summaries:
        print(f"{item['table']}: {item['rows']} 行 -> {item['path']}")


if __name__ == "__main__":
    main()
