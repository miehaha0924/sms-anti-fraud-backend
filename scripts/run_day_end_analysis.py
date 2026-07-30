from __future__ import annotations

import argparse
import asyncio
from datetime import date

from dataclasses import asdict

from app.services.workers import DayEndWorker


async def run(task_date: date | None, forever: bool, poll_interval: float) -> dict | None:
    worker = DayEndWorker(poll_interval=poll_interval)
    if forever:
        await worker.run_forever()
        return None
    return asdict(await worker.run_once(task_date))


def main() -> None:
    parser = argparse.ArgumentParser(description="执行日终差异分析、候选规则模拟、逻辑窝点和黑名单回溯")
    parser.add_argument("--date", "--task-date", dest="task_date", type=date.fromisoformat, help="自然日 YYYY-MM-DD")
    parser.add_argument("--mode", default=None, help="兼容旧命令参数；日终分析直接读取已落库结果")
    parser.add_argument("--poll-interval", type=float, default=30)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--run-once", action="store_true")
    group.add_argument("--forever", action="store_true")
    args = parser.parse_args()
    print(asyncio.run(run(args.task_date, args.forever, args.poll_interval)))


if __name__ == "__main__":
    main()
