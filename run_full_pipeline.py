"""End-to-end pipeline test: CSV import → nearline processing → day-end analysis → query results."""
import asyncio
import csv
import json
import sys
from datetime import date
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker

# ── Config ──
DB_URL = "mysql+asyncmy://sms_detect:sms_detect_dev@localhost:3306/sms_detect"
API_BASE = "http://localhost:8002"
CSV_PATH = Path(__file__).parent.parent / "test_fraud_data.csv"
TASK_DATE = date(2026, 7, 15)
MODE = "caller_llm"


async def create_task():
    print(f"[1] Creating task for {TASK_DATE} (mode={MODE})...")
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{API_BASE}/api/tasks/{TASK_DATE}", params={"mode": MODE})
        r.raise_for_status()
        print(f"    Task created: {r.json()}")


async def import_csv_via_api():
    """Read CSV and ingest via the /api/ingest endpoint."""
    print(f"[2] Reading CSV: {CSV_PATH}")
    rows = []
    with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            caller = (row.get("caller") or "").strip()
            if not caller:
                continue
            rows.append({
                "caller": caller,
                "callee": (row.get("callee") or "").strip() or None,
                "content": (row.get("content") or "").strip() or None,
                "receive_time": (row.get("receive_time") or "").strip() or None,
            })
    print(f"    Read {len(rows)} SMS rows")

    # Ingest in batches of 50
    print(f"[3] Ingesting via /api/ingest (mode={MODE})...")
    async with httpx.AsyncClient(timeout=60) as client:
        for i in range(0, len(rows), 50):
            batch = rows[i:i+50]
            r = await client.post(
                f"{API_BASE}/api/ingest/{TASK_DATE}",
                params={"mode": MODE},
                json=batch,
            )
            if r.status_code == 404:
                print(f"    ERROR: Task not found. Create task first!")
                return False
            r.raise_for_status()
            data = r.json()
            print(f"    Batch {i//50+1}: accepted={data.get('accepted', 0)}")
    return True


async def run_nearline_processing():
    """Directly run the nearline worker via Python to process all batches."""
    print(f"[4] Running nearline processing...")
    from app.database import engine, SessionLocal
    from app.models import DailyTask
    from app.services.workers.nearline_worker import NearlineWorker

    worker = NearlineWorker(mode=MODE)
    session = SessionLocal()
    try:
        result = await worker.run_once(TASK_DATE)
        print(f"    Nearline result: {result}")

        async with engine.begin() as conn:
            r = await conn.execute(
                select(DailyTask).where(DailyTask.task_date == TASK_DATE)
            )
            task = r.scalar_one_or_none()
            if task:
                print(f"    Task status: input={task.input_status}, nearline={task.nearline_status}")
    finally:
        await session.close()


async def run_day_end_analysis():
    """Directly run the day-end worker via Python."""
    print(f"[5] Running day-end analysis...")
    from app.database import engine, SessionLocal
    from app.models import DailyTask
    from app.services.workers.day_end_worker import DayEndWorker

    worker = DayEndWorker()
    session = SessionLocal()
    try:
        result = await worker.run_once(TASK_DATE)
        print(f"    Day-end result: {result}")

        async with engine.begin() as conn:
            r = await conn.execute(
                select(DailyTask).where(DailyTask.task_date == TASK_DATE)
            )
            task = r.scalar_one()
            print(f"    Task status: day_end={task.day_end_status}")
    finally:
        await session.close()


async def query_results():
    """Query and display results."""
    print(f"\n{'='*60}")
    print(f"[6] Querying results for {TASK_DATE}")
    print(f"{'='*60}")

    async with httpx.AsyncClient(timeout=30) as client:
        # Task info
        r = await client.get(f"{API_BASE}/api/tasks/{TASK_DATE}")
        task = r.json()
        print(f"\n--- Task Info ---")
        print(json.dumps(task, indent=2, default=str))

        # Caller judgments
        r = await client.get(f"{API_BASE}/api/callers", params={"task_date": TASK_DATE})
        callers = r.json()
        spam_callers = [c for c in callers if c.get("label") == "spam"]
        print(f"\n--- Caller Judgments ---")
        print(f"Total callers: {len(callers)}")
        print(f"Spam callers: {len(spam_callers)}")

        if spam_callers:
            print(f"\n--- Spam Callers (涉诈号码) ---")
            for c in spam_callers[:20]:
                print(f"  {c['caller']:15s} label={c['label']:6s} category={c.get('category',''):12s} conf={c.get('confidence',''):6s} method={c.get('method','')}")

        # Fraud clusters
        r = await client.get(f"{API_BASE}/api/day-end/clusters", params={"task_date": TASK_DATE})
        clusters = r.json()
        if clusters:
            print(f"\n--- Fraud Clusters ({len(clusters)} clusters) ---")
            for cl in clusters[:10]:
                print(f"  ID={cl.get('cluster_id')} label={cl.get('label')} category={cl.get('category')} phones={cl.get('phone_count')} sms={cl.get('sms_count')}")

        # Diffs
        r = await client.get(f"{API_BASE}/api/day-end/diffs", params={"task_date": TASK_DATE})
        diffs = r.json()
        if diffs:
            print(f"\n--- Rule vs LLM Diffs ({len(diffs)} records) ---")
            for d in diffs[:5]:
                print(f"  {d['caller']:15s} rule={d['rule_label']:6s} llm={d['llm_label']:6s} diff={d['diff_type']}")

        # Blacklist traceback
        r = await client.get(f"{API_BASE}/api/day-end/blacklist-traceback", params={"task_date": TASK_DATE})
        bt = r.json()
        if bt:
            print(f"\n--- Blacklist Traceback ({len(bt)} records) ---")
            for b in bt[:5]:
                print(f"  {b.get('caller',''):15s} source={b.get('blacklist_source',''):20s} sms={b.get('sms_count')}")

        # Candidate rules
        r = await client.get(f"{API_BASE}/api/day-end/candidate-rules", params={"task_date": TASK_DATE})
        cr = r.json()
        if cr:
            print(f"\n--- Candidate Rules ({len(cr)} rules) ---")
            for c in cr[:5]:
                print(f"  ID={c.get('candidate_id')} pattern={c.get('pattern','')[:50]} support={c.get('support')} conf={c.get('confidence')}")

    print(f"\n{'='*60}")
    print("Pipeline execution complete!")
    print(f"{'='*60}")


async def main():
    try:
        await create_task()
        await import_csv_via_api()
        await run_nearline_processing()
        await run_day_end_analysis()
        await query_results()
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
