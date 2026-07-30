"""Import all CSV files from data/ directory into the database."""
import asyncio
import pathlib
from sqlalchemy import select

from app.models import ImportFile
from app.database import SessionLocal
from app.services.importer.csv_importer import import_csv_file


async def import_all() -> None:
    data_dir = pathlib.Path(__file__).parents[1] / "data"
    csv_files = sorted(data_dir.glob("*.csv"))
    print(f"Found {len(csv_files)} CSV files in {data_dir}")

    for csv_path in csv_files:
        async with SessionLocal() as session:
            existing = await session.scalar(
                select(ImportFile).where(ImportFile.filename == csv_path.name)
            )
            if existing:
                print(f"  SKIP (already imported): {csv_path.name}")
                continue
            summary = await import_csv_file(session, csv_path)
            print(f"  OK: {csv_path.name} -> {summary.valid_rows} valid, {summary.invalid_rows} invalid, {summary.batch_count} batches")


if __name__ == "__main__":
    asyncio.run(import_all())
