from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import date

from app.services.workers import DayEndWorker


async def run(args: argparse.Namespace):
    worker = DayEndWorker(poll_interval=args.poll_interval)
    if args.forever:
        await worker.run_forever()
        return None
    return asdict(await worker.run_once(args.task_date))


def main() -> None:
    parser = argparse.ArgumentParser(description="扫描已关闭且近线完成的日期并执行日终分析")
    parser.add_argument("--task-date", "--date", dest="task_date", type=date.fromisoformat, help="只扫描指定自然日")
    parser.add_argument("--poll-interval", type=float, default=30)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run-once", action="store_true", help="执行一次扫描")
    group.add_argument("--forever", action="store_true", help="常驻轮询")
    parser.add_argument("--mode", default=None, help="兼容旧参数；日终分析读取已落库结果")
    args = parser.parse_args()
    print(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
