from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select

from app.core.llm_client import LLMClient
from app.database import SessionLocal
from app.main import app
from app.models import CallerResult, CandidateRule, DailyTask, DayEndDiff, FraudCluster, ImportBatch, ImportFile, RawSMSRecord, SMSRecord
from app.services.batch_consumer import BatchConsumer
from app.services.day_end import run_day_end_analysis
from app.services.factory import VALID_MODES, build_pipeline
from config.settings import LLMConfig, settings


DEFAULT_LLM_API_BASE = "http://120.245.159.46:10003/v1"
DEFAULT_LLM_MODEL = "google/gemma-4-26B-A4B-it"


def normalize_openai_base_url(value: str) -> str:
    text = value.strip().rstrip("/")
    suffix = "/chat/completions"
    if text.endswith(suffix):
        return text[: -len(suffix)]
    return text


def disable_proxy_for_llm(api_base: str = DEFAULT_LLM_API_BASE) -> None:
    host = normalize_openai_base_url(api_base).split("://", 1)[-1].split("/", 1)[0]
    os.environ["NO_PROXY"] = host
    os.environ["no_proxy"] = host
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(key, None)


def build_llm_config(args: argparse.Namespace) -> LLMConfig:
    api_key = os.getenv(args.api_key_env, "")

    return LLMConfig(
        api_base=normalize_openai_base_url(args.api_base),
        api_key=api_key,
        model=args.model,
        timeout=args.timeout,
        concurrency=args.concurrency,
        max_retries=args.max_retries,
        temperature=args.temperature,
        sms_max_tokens=args.sms_max_tokens,
        caller_max_tokens=args.caller_max_tokens,
        sms_attempts=args.sms_attempts,
        caller_attempts=args.caller_attempts,
        fallback_attempts=args.fallback_attempts,
        sms_similar_top_n=settings.llm.sms_similar_top_n,
        sms_content_limit=settings.llm.sms_content_limit,
        caller_top_n=settings.llm.caller_top_n,
        caller_content_limit=settings.llm.caller_content_limit,
        system_prompt=settings.llm.system_prompt,
    )


async def discover_task_dates(explicit_dates: list[date] | None) -> list[date]:
    if explicit_dates:
        return sorted(set(explicit_dates))
    async with SessionLocal() as session:
        return list(
            (
                await session.scalars(
                    select(ImportBatch.task_date).group_by(ImportBatch.task_date).order_by(ImportBatch.task_date)
                )
            ).all()
        )


async def date_plan(task_date: date) -> dict[str, Any]:
    async with SessionLocal() as session:
        batch_status_rows = (
            await session.execute(
                select(ImportBatch.status, func.count())
                .where(ImportBatch.task_date == task_date)
                .group_by(ImportBatch.status)
                .order_by(ImportBatch.status)
            )
        ).all()
        batch_status = {status: count for status, count in batch_status_rows}
        raw_count = await session.scalar(
            select(func.count())
            .select_from(RawSMSRecord)
            .join(ImportBatch, ImportBatch.id == RawSMSRecord.batch_id)
            .where(ImportBatch.task_date == task_date)
        )
        distinct_callers = await session.scalar(
            select(func.count(func.distinct(RawSMSRecord.caller)))
            .join(ImportBatch, ImportBatch.id == RawSMSRecord.batch_id)
            .where(ImportBatch.task_date == task_date)
        )
        valid_rows = await session.scalar(select(func.coalesce(func.sum(ImportFile.valid_rows), 0)).where(ImportFile.task_date == task_date))
        sms_count = await session.scalar(select(func.count()).select_from(SMSRecord).where(SMSRecord.task_date == task_date))
        caller_count = await session.scalar(
            select(func.count()).select_from(CallerResult).where(CallerResult.task_date == task_date)
        )
        diff_count = await session.scalar(select(func.count()).select_from(DayEndDiff).where(DayEndDiff.task_date == task_date))
        return {
            "task_date": str(task_date),
            "valid_rows": valid_rows or 0,
            "raw_rows": raw_count or 0,
            "distinct_callers": distinct_callers or 0,
            "batch_status": batch_status,
            "sms_records": sms_count or 0,
            "caller_results": caller_count or 0,
            "day_end_diffs": diff_count or 0,
        }


def validate_clean_plan(plans: list[dict[str, Any]]) -> None:
    problems = []
    for item in plans:
        status = item["batch_status"]
        done_or_processing = sum(status.get(value, 0) for value in ("done", "processing", "failed"))
        if item["sms_records"] or item["caller_results"] or item["day_end_diffs"] or done_or_processing:
            problems.append(item)
    if problems:
        summary = ", ".join(
            f"{item['task_date']}(batch={item['batch_status']}, sms={item['sms_records']}, callers={item['caller_results']}, diffs={item['day_end_diffs']})"
            for item in problems
        )
        raise RuntimeError(f"目标日期不是全新 pending 状态，无法保证全量端到端结果有效: {summary}")


def assert_date_result(result: dict[str, Any]) -> None:
    counts = result["counts"]
    if counts["failed_batches"]:
        raise RuntimeError(f"{result['task_date']} 存在 failed batch: {counts['failed_batches']}")
    if counts["pending_batches"]:
        raise RuntimeError(f"{result['task_date']} 仍存在 pending batch: {counts['pending_batches']}")
    if counts["sms_records"] != counts["raw_processed"]:
        raise RuntimeError(
            f"{result['task_date']} sms_record({counts['sms_records']}) != raw_processed({counts['raw_processed']})"
        )
    if counts["caller_results"] != counts["distinct_processed_callers"]:
        raise RuntimeError(
            f"{result['task_date']} caller_result({counts['caller_results']}) != distinct_processed_callers({counts['distinct_processed_callers']})"
        )
    if result["api"]["callers"] == 0:
        raise RuntimeError(f"{result['task_date']} API 冒烟结果为空: {result['api']}")
    if result["mode"] != "rule_only" and result["api"]["diffs"] == 0:
        raise RuntimeError(f"{result['task_date']} 未生成规则基准差异结果: {result['api']}")
    if result["mode"] == "rule_only" and result["day_end"]["diffs"] != 0:
        raise RuntimeError(f"{result['task_date']} rule_only 不应生成差异结果: {result['day_end']}")
    if counts["day_end_status"] != "done":
        raise RuntimeError(f"{result['task_date']} 日终状态不是 done: {counts['day_end_status']}")


async def api_smoke(task_date: date) -> dict[str, Any]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        callers = (await client.get(f"/api/callers?task_date={task_date.isoformat()}&limit=1")).json()
        batches = (await client.get(f"/api/import/batches?task_date={task_date.isoformat()}&limit=1")).json()
        diffs = (await client.get(f"/api/day-end/diffs?task_date={task_date.isoformat()}&limit=1")).json()
        candidates = (await client.get(f"/api/day-end/candidate-rules?task_date={task_date.isoformat()}&limit=1")).json()
        clusters = (await client.get(f"/api/day-end/clusters?task_date={task_date.isoformat()}&limit=1")).json()
        tracebacks = (await client.get(f"/api/day-end/blacklist-traceback?task_date={task_date.isoformat()}&limit=1")).json()
    return {
        "callers": len(callers),
        "batches": len(batches),
        "diffs": len(diffs),
        "candidate_rules": len(candidates),
        "clusters": len(clusters),
        "blacklist_tracebacks": len(tracebacks),
    }


async def run_one_date(task_date: date, config, args: argparse.Namespace) -> dict[str, Any]:
    started_at = datetime.now()
    async with SessionLocal() as session:
        pipeline = await build_pipeline(args.mode, session, config=config)
        consumer = BatchConsumer(session, pipeline)
        processed_batches = 0
        processed_rows = 0
        while True:
            result = await consumer.process_one_batch(task_date)
            if result is None:
                break
            processed_batches += 1
            processed_rows += result.row_count
            if args.progress_every and processed_batches % args.progress_every == 0:
                print(
                    json.dumps(
                        {
                            "event": "batch_progress",
                            "task_date": str(task_date),
                            "processed_batches": processed_batches,
                            "processed_rows": processed_rows,
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )

        caller_rows = await pipeline.finish_task(task_date)
        day_end_started_at = datetime.now()
        day_end = await run_day_end_analysis(session, task_date, llm_client=LLMClient(config.llm))
        day_end_finished_at = datetime.now()
        task = await session.scalar(select(DailyTask).where(DailyTask.task_date == task_date))
        if task is None:
            raise RuntimeError(f"{task_date} 缺少 daily_task")
        task.day_end_status = "done"
        task.day_end_error = None
        task.day_end_started_at = day_end_started_at
        task.day_end_finished_at = day_end_finished_at
        task.day_end_elapsed_ms = int((day_end_finished_at - day_end_started_at).total_seconds() * 1000)
        await session.commit()

        counts = {
            "raw_processed": await session.scalar(
                select(func.count())
                .select_from(RawSMSRecord)
                .join(ImportBatch, ImportBatch.id == RawSMSRecord.batch_id)
                .where(ImportBatch.task_date == task_date, RawSMSRecord.status == "processed")
            ),
            "distinct_processed_callers": await session.scalar(
                select(func.count(func.distinct(RawSMSRecord.caller)))
                .join(ImportBatch, ImportBatch.id == RawSMSRecord.batch_id)
                .where(ImportBatch.task_date == task_date, RawSMSRecord.status == "processed")
            ),
            "sms_records": await session.scalar(select(func.count()).select_from(SMSRecord).where(SMSRecord.task_date == task_date)),
            "caller_results": await session.scalar(
                select(func.count())
                .select_from(CallerResult)
                .where(CallerResult.task_date == task_date, CallerResult.is_intermediate.is_(False))
            ),
            "done_batches": await session.scalar(
                select(func.count()).select_from(ImportBatch).where(ImportBatch.task_date == task_date, ImportBatch.status == "done")
            ),
            "pending_batches": await session.scalar(
                select(func.count()).select_from(ImportBatch).where(ImportBatch.task_date == task_date, ImportBatch.status == "pending")
            ),
            "failed_batches": await session.scalar(
                select(func.count()).select_from(ImportBatch).where(ImportBatch.task_date == task_date, ImportBatch.status == "failed")
            ),
            "candidate_rules": await session.scalar(
                select(func.count()).select_from(CandidateRule).where(CandidateRule.task_date == task_date)
            ),
            "fraud_clusters": await session.scalar(
                select(func.count()).select_from(FraudCluster).where(FraudCluster.task_date == task_date)
            ),
            "day_end_status": task.day_end_status,
        }
        llm_call_count = None
        if pipeline.caller_judge.llm_client is not None:
            llm_call_count = pipeline.caller_judge.llm_client.call_count

    api = await api_smoke(task_date)
    finished_at = datetime.now()
    result = {
        "task_date": str(task_date),
        "mode": args.mode,
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "elapsed_seconds": round((finished_at - started_at).total_seconds(), 3),
        "processed_batches": processed_batches,
        "processed_rows": processed_rows,
        "caller_rows_returned": len(caller_rows),
        "pipeline_stats": pipeline.stats(),
        "llm_call_count": llm_call_count,
        "day_end": day_end,
        "counts": counts,
        "api": api,
    }
    assert_date_result(result)
    return result


async def run(args: argparse.Namespace) -> dict[str, Any]:
    if args.disable_proxy:
        disable_proxy_for_llm(args.api_base)
    task_dates = await discover_task_dates(args.date)
    if not task_dates:
        raise RuntimeError("数据库中没有 import_batch 日期，无法执行全量端到端测试")

    plans = [await date_plan(item) for item in task_dates]
    if args.plan_only:
        return {"plan_only": True, "dates": plans}

    validate_clean_plan(plans)
    if args.mode != "rule_only" and not args.yes:
        raise RuntimeError("真实 LLM 全量测试会产生大量调用；确认后请追加 --yes 执行")

    config = replace(settings, llm=build_llm_config(args))
    results = []
    for item in task_dates:
        print(json.dumps({"event": "date_start", "task_date": str(item), "mode": args.mode}, ensure_ascii=False), flush=True)
        result = await run_one_date(item, config, args)
        print(json.dumps({"event": "date_done", **result}, ensure_ascii=False, default=str), flush=True)
        results.append(result)

    return {
        "plan": plans,
        "results": results,
        "summary": {
            "dates": len(results),
            "processed_rows": sum(item["processed_rows"] for item in results),
            "processed_batches": sum(item["processed_batches"] for item in results),
            "llm_call_count": sum(item["llm_call_count"] or 0 for item in results),
            "sms_records": sum(item["counts"]["sms_records"] for item in results),
            "caller_results": sum(item["counts"]["caller_results"] for item in results),
            "candidate_rules": sum(item["counts"]["candidate_rules"] for item in results),
            "fraud_clusters": sum(item["counts"]["fraud_clusters"] for item in results),
        },
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="使用真实 PostgreSQL 数据和真实 LLM 执行全量端到端测试")
    parser.add_argument("--date", action="append", type=date.fromisoformat, help="只跑指定日期；可重复传入")
    parser.add_argument("--mode", choices=sorted(VALID_MODES), default="full_llm")
    parser.add_argument("--plan-only", action="store_true", help="只输出全量计划，不消费 batch、不调用 LLM")
    parser.add_argument("--yes", action="store_true", help="确认执行真实 LLM 全量调用")
    parser.add_argument("--api-base", default=os.getenv("LLM_API_BASE", DEFAULT_LLM_API_BASE))
    parser.add_argument("--api-key-env", default="LLM_API_KEY", help="读取 API key 的环境变量名")
    parser.add_argument("--model", default=os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL))
    parser.add_argument("--timeout", type=float, default=float(os.getenv("LLM_TIMEOUT", "180")))
    parser.add_argument("--concurrency", type=int, default=int(os.getenv("LLM_CONCURRENCY", "2")))
    parser.add_argument("--max-retries", type=int, default=int(os.getenv("LLM_MAX_RETRIES", "0")))
    parser.add_argument("--temperature", type=float, default=float(os.getenv("LLM_TEMPERATURE", "0")))
    parser.add_argument("--sms-max-tokens", type=int, default=int(os.getenv("LLM_SMS_MAX_TOKENS", "4096")))
    parser.add_argument("--caller-max-tokens", type=int, default=int(os.getenv("LLM_CALLER_MAX_TOKENS", "4096")))
    parser.add_argument("--sms-attempts", type=int, default=int(os.getenv("LLM_SMS_ATTEMPTS", "1")))
    parser.add_argument("--caller-attempts", type=int, default=int(os.getenv("LLM_CALLER_ATTEMPTS", "1")))
    parser.add_argument("--fallback-attempts", type=int, default=int(os.getenv("LLM_FALLBACK_ATTEMPTS", "1")))
    parser.add_argument("--disable-proxy", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--progress-every", type=int, default=10)
    parser.add_argument("--output", type=Path, help="可选：保存最终 JSON 报告")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    try:
        result = asyncio.run(run(args))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from exc

    text = json.dumps(result, ensure_ascii=False, default=str, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
