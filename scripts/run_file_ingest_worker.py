from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from pathlib import Path

from app.services.importer.batch_builder import DEFAULT_INTERVAL_SECONDS
from app.services.workers import FileIngestWorker


async def run(args: argparse.Namespace):
    worker = FileIngestWorker(
        args.inbox,
        processing_dir=args.processing_dir,
        failed_dir=args.failed_dir,
        stable_seconds=args.stable_seconds,
        poll_interval=args.poll_interval,
        interval_seconds=args.interval,
    )
    if args.forever:
        await worker.run_forever()
        return None
    if args.run_until_drained:
        return [asdict(item) for item in await worker.run_until_drained()]
    result = await worker.run_once()
    return asdict(result) if result else None


def main() -> None:
    parser = argparse.ArgumentParser(description="扫描输入目录并将稳定 CSV 导入 PostgreSQL 缓冲表")
    parser.add_argument("--inbox", required=True, type=Path, help="SFTP 落地或测试输入目录")
    parser.add_argument("--processing-dir", type=Path, help="处理中目录，默认 inbox\\processing")
    parser.add_argument("--failed-dir", type=Path, help="失败归档目录，默认 inbox\\failed")
    parser.add_argument("--poll-interval", type=float, default=5)
    parser.add_argument("--stable-seconds", type=float, default=5)
    parser.add_argument("--interval", type=int, default=DEFAULT_INTERVAL_SECONDS, help="导入批次时间窗口秒数")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run-once", action="store_true", help="只处理一个稳定 CSV")
    group.add_argument("--run-until-drained", action="store_true", help="处理到目录中没有稳定 CSV")
    group.add_argument("--forever", action="store_true", help="常驻轮询")
    parser.add_argument("--delete-failed-after-recorded", action="store_true", help="保留参数位；当前实现失败文件归档不删除")
    args = parser.parse_args()
    print(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
