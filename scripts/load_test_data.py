from __future__ import annotations

import argparse
import asyncio
from datetime import date
from pathlib import Path

from app.database import SessionLocal
from app.services.importer.batch_builder import DEFAULT_INTERVAL_SECONDS
from app.services.importer.csv_importer import import_csv_file
from app.services.importer.db_clear import clear_business_data


ROOT = Path(__file__).parents[1]
TEST_FILES: tuple[tuple[str, date], ...] = (
    ("data/数据提供.csv", date(2026, 6, 1)),
    ("data/需求数据.csv", date(2026, 6, 2)),
    ("data/短信（含链接）.csv", date(2026, 6, 3)),
)


async def run(skip_clear: bool, interval: int) -> None:
    async with SessionLocal() as session:
        if not skip_clear:
            cleared = await clear_business_data(session)
            print({"cleared": cleared})

    summaries = []
    async with SessionLocal() as session:
        for relative_path, task_date in TEST_FILES:
            path = ROOT / relative_path
            summary = await import_csv_file(session, path, task_date, interval_seconds=interval)
            summaries.append(
                {
                    "filename": summary.filename,
                    "task_date": str(summary.task_date),
                    "reused": summary.reused,
                    "valid_rows": summary.valid_rows,
                    "batch_count": summary.batch_count,
                }
            )
    print({"imported": summaries})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="一次性脚本：清空业务表并将三份真实 CSV 按 5 分钟批次写入导入缓冲表"
    )
    parser.add_argument("--skip-clear", action="store_true", help="跳过清库，仅追加导入（受 file_sha256 去重约束）")
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_INTERVAL_SECONDS,
        help="批次时间窗口（秒），默认 300（5 分钟）",
    )
    args = parser.parse_args()
    asyncio.run(run(args.skip_clear, args.interval))


if __name__ == "__main__":
    main()
