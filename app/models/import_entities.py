from __future__ import annotations
from datetime import date, datetime
from sqlalchemy import BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON
from app.models.base import Base

json_type = JSON
bigint_type = BigInteger


class ImportFile(Base):
    __tablename__ = "import_file"
    __table_args__ = (UniqueConstraint("file_sha256"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    encoding: Mapped[str] = mapped_column(String(24), nullable=False)
    delimiter: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    valid_rows: Mapped[int] = mapped_column(Integer, default=0)
    invalid_rows: Mapped[int] = mapped_column(Integer, default=0)
    error_summary: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    imported_at: Mapped[datetime | None] = mapped_column(DateTime)


class ImportBatch(Base):
    __tablename__ = "import_batch"
    __table_args__ = (Index("idx_import_batch_pending", "task_date", "status", "daily_batch_no"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(bigint_type, ForeignKey("import_file.id"), nullable=False)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    batch_no: Mapped[int] = mapped_column(Integer, nullable=False)
    daily_batch_no: Mapped[int] = mapped_column(Integer, nullable=False)
    window_start: Mapped[datetime | None] = mapped_column(DateTime)
    window_end: Mapped[datetime | None] = mapped_column(DateTime)
    min_receive_time: Mapped[datetime | None] = mapped_column(DateTime)
    max_receive_time: Mapped[datetime | None] = mapped_column(DateTime)
    has_close_signal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    processing_elapsed_ms: Mapped[int | None] = mapped_column(Integer)


class RawSMSRecord(Base):
    __tablename__ = "raw_sms_record"
    __table_args__ = (
        Index("idx_raw_sms_batch", "batch_id", "status"),
        Index("idx_raw_sms_file", "file_id"),
    )
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    file_id: Mapped[int] = mapped_column(bigint_type, ForeignKey("import_file.id"), nullable=False)
    batch_id: Mapped[int] = mapped_column(bigint_type, ForeignKey("import_batch.id"), nullable=False)
    row_no: Mapped[int] = mapped_column(Integer, nullable=False)
    caller: Mapped[str] = mapped_column(String(32), nullable=False)
    callee: Mapped[str | None] = mapped_column(String(32))
    content: Mapped[str | None] = mapped_column(Text)
    receive_time: Mapped[datetime | None] = mapped_column(DateTime)
    raw_payload: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    parse_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
