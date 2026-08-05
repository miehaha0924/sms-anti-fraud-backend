from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import date

from app.services.factory import VALID_MODES
from app.services.workers import NearlineWorker


async def run(args: argparse.Namespace):
    worker = NearlineWorker(args.mode, poll_interval=args.poll_interval)
    if args.forever:
        await worker.run_forever()
        return None
    if args.run_until_done:
        if args.task_date is None:
            raise ValueError("--run-until-done 需要指定 --task-date")
        return asdict(await worker.run_until_done(args.task_date))
    if args.loop:
        if args.task_date is None:
            raise ValueError("--loop 需要指定 --task-date，避免跨日期混用同一内存画像")
        return asdict(await worker.run_until_drained(args.task_date))
    return asdict(await worker.run_once(args.task_date))


def main() -> None:
    parser = argparse.ArgumentParser(description="消费 pending import_batch 并执行近线研判")
    parser.add_argument("--task-date", type=date.fromisoformat, help="只处理指定自然日 YYYY-MM-DD")
    parser.add_argument("--mode", choices=sorted(VALID_MODES), default=None,
                        help="Worker模式，留空则从数据库实时读取（推荐）")
    parser.add_argument("--poll-interval", type=float, default=3)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--once", action="store_true", help="只处理一个 pending batch")
    group.add_argument("--loop", action="store_true", help="处理到指定日期没有 pending batch")
    group.add_argument("--run-until-done", action="store_true", help="处理到关日边界完成并完成号码级收尾")
    group.add_argument("--forever", action="store_true", help="常驻轮询")
    args = parser.parse_args()
    print(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
