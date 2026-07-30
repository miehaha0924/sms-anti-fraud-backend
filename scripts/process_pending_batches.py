from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import date

from app.services.factory import VALID_MODES
from app.services.workers import NearlineWorker


async def run(task_date: date | None, mode: str, loop: bool, run_until_done: bool, forever: bool, poll_interval: float) -> dict | None:
    worker = NearlineWorker(mode, poll_interval=poll_interval)
    if forever:
        await worker.run_forever()
        return None
    if run_until_done:
        if task_date is None:
            raise ValueError("--run-until-done 需要指定 --task-date")
        return asdict(await worker.run_until_done(task_date))
    if loop:
        if task_date is None:
            raise ValueError("--loop 需要指定 --task-date，避免跨日期混用同一内存画像")
        return asdict(await worker.run_until_drained(task_date))
    return asdict(await worker.run_once(task_date))


def main() -> None:
    parser = argparse.ArgumentParser(description="从 PostgreSQL 消费 pending import_batch 并执行近线研判")
    parser.add_argument("--task-date", type=date.fromisoformat, help="只处理指定自然日 YYYY-MM-DD")
    parser.add_argument("--mode", choices=sorted(VALID_MODES), default="rule_only")
    parser.add_argument("--poll-interval", type=float, default=3)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="只处理一个 pending batch")
    group.add_argument("--loop", action="store_true", help="循环处理到没有 pending batch")
    group.add_argument("--run-until-done", action="store_true", help="处理到关日边界完成并完成号码级收尾")
    group.add_argument("--forever", action="store_true", help="常驻轮询 pending batch")
    args = parser.parse_args()

    loop = args.loop
    if not args.once and not args.loop and not args.run_until_done and not args.forever:
        loop = False
    if loop and args.task_date is None:
        parser.error("--loop 需要指定 --task-date，避免跨日期混用同一个内存画像")
    print(asyncio.run(run(args.task_date, args.mode, loop, args.run_until_done, args.forever, args.poll_interval)))


if __name__ == "__main__":
    main()
