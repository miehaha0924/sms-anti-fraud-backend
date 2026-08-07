"""All ORM entities for the fraud SMS detection platform."""
from __future__ import annotations
from datetime import date, datetime
from sqlalchemy import BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON
from app.models.base import Base

json_type = JSON
bigint_type = BigInteger


class SMSRecord(Base):
    __tablename__ = "sms_record"
    __table_args__ = (
        UniqueConstraint("raw_record_id"),
        Index("idx_sms_task_date", "task_date"),
        Index("idx_sms_caller", "task_date", "caller"),
        Index("idx_sms_batch", "batch_id"),
        Index("idx_sms_hash", "content_hash"),
        Index("idx_sms_url_host", "task_date", "url_or_domain_host"),
        Index("idx_sms_callee_city", "task_date", "callee_city"),
    )
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    raw_record_id: Mapped[int | None] = mapped_column(bigint_type, ForeignKey("raw_sms_record.id"))
    batch_id: Mapped[int | None] = mapped_column(bigint_type, ForeignKey("import_batch.id"))
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    caller: Mapped[str] = mapped_column(String(32), nullable=False)
    callee: Mapped[str | None] = mapped_column(String(32))
    content: Mapped[str | None] = mapped_column(Text)
    receive_time: Mapped[datetime | None] = mapped_column(DateTime)
    content_hash: Mapped[str | None] = mapped_column(String(32))
    sms_label: Mapped[str | None] = mapped_column(String(12))
    sms_category: Mapped[str | None] = mapped_column(String(16))
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    sms_method: Mapped[str | None] = mapped_column(String(16))
    sms_reason_code: Mapped[str | None] = mapped_column(String(48))
    url_or_domain: Mapped[str | None] = mapped_column(Text)
    url_or_domain_host: Mapped[str | None] = mapped_column(String(253))
    url_or_domain_variants: Mapped[list] = mapped_column(json_type, default=list, nullable=False)
    url_is_obfuscated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    url_obfuscation_type: Mapped[str | None] = mapped_column(String(128))
    url_in_blacklist: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    callee_province: Mapped[str | None] = mapped_column(String(32))
    callee_city: Mapped[str | None] = mapped_column(String(32))
    callee_carrier: Mapped[str | None] = mapped_column(String(32))
    callee_number_type: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CallerResult(Base):
    __tablename__ = "caller_result"
    __table_args__ = (
        UniqueConstraint("task_date", "caller", "is_intermediate"),
        Index("idx_cr_date", "task_date"),
        Index("idx_cr_label", "task_date", "label"),
        Index("idx_cr_intermediate", "task_date", "is_intermediate"),
    )
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    caller: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(16), nullable=False)
    risk_level: Mapped[str | None] = mapped_column(String(8))
    category: Mapped[str | None] = mapped_column(String(16))
    confidence: Mapped[float | None] = mapped_column(Float)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    profile: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    evidence: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    is_intermediate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    judged_sms_total: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CallerExternalEvidence(Base):
    __tablename__ = "caller_external_evidence"
    __table_args__ = (
        UniqueConstraint("task_date", "caller", "is_intermediate", name="uq_external_evidence_date_caller_intermediate"),
        Index("idx_external_evidence_date", "task_date", "is_intermediate"),
        Index("idx_external_evidence_risk", "task_date", "risk_level"),
    )
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    caller: Mapped[str] = mapped_column(String(32), nullable=False)
    is_intermediate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    judged_sms_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(8), nullable=False)
    category: Mapped[str | None] = mapped_column(String(16))
    confidence: Mapped[float | None] = mapped_column(Float)
    method: Mapped[str | None] = mapped_column(String(16))
    evidence: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class DailyTask(Base):
    __tablename__ = "daily_task"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="running", nullable=False)
    scene_mode: Mapped[str] = mapped_column(String(12), nullable=False)
    input_status: Mapped[str] = mapped_column(String(16), default="open", nullable=False)
    nearline_status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    day_end_status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    last_receive_time: Mapped[datetime | None] = mapped_column(DateTime)
    close_after_batch_no: Mapped[int | None] = mapped_column(Integer)
    input_close_reason: Mapped[str | None] = mapped_column(String(24))
    input_closed_at: Mapped[datetime | None] = mapped_column(DateTime)
    nearline_locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    stop_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    day_end_locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    nearline_error: Mapped[str | None] = mapped_column(Text)
    day_end_error: Mapped[str | None] = mapped_column(Text)
    day_end_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    day_end_finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    day_end_elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    total_sms: Mapped[int] = mapped_column(Integer, default=0)
    total_callers: Mapped[int] = mapped_column(Integer, default=0)
    spam_callers: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class Blacklist(Base):
    __tablename__ = "blacklist"
    __table_args__ = (UniqueConstraint("item_type", "item_value"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_type: Mapped[str] = mapped_column(String(8), nullable=False)
    item_value: Mapped[str] = mapped_column(String(512), nullable=False)
    source: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class KeywordRule(Base):
    __tablename__ = "keyword_rule"
    __table_args__ = (UniqueConstraint("category", "keyword"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    keyword: Mapped[str] = mapped_column(String(512), nullable=False)
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    is_regex: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ComboRule(Base):
    __tablename__ = "combo_rule"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    keywords: Mapped[list] = mapped_column(json_type, nullable=False)
    bonus_weight: Mapped[float] = mapped_column(Float, default=1.5)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class DayEndDiff(Base):
    __tablename__ = "day_end_diff"
    __table_args__ = (Index("idx_day_end_diff_date", "task_date"), Index("idx_day_end_diff_type", "task_date", "diff_type"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    caller: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_label: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_category: Mapped[str | None] = mapped_column(String(16))
    rule_reason: Mapped[str | None] = mapped_column(Text)
    llm_label: Mapped[str] = mapped_column(String(16), nullable=False)
    llm_category: Mapped[str | None] = mapped_column(String(16))
    llm_confidence: Mapped[float | None] = mapped_column(Float)
    llm_reason: Mapped[str | None] = mapped_column(Text)
    diff_type: Mapped[str] = mapped_column(String(24), nullable=False)
    miss_reason: Mapped[str | None] = mapped_column(String(32))
    evidence_snapshot: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class CandidateRule(Base):
    __tablename__ = "candidate_rule"
    __table_args__ = (Index("idx_candidate_rule_date", "task_date"), Index("idx_candidate_rule_status", "task_date", "validation_status"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    rule_type: Mapped[str] = mapped_column(String(16), nullable=False)
    rule_payload: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    generated_by: Mapped[str] = mapped_column(String(16), nullable=False)
    source_diff_ids: Mapped[list] = mapped_column(json_type, default=list, nullable=False)
    validation_status: Mapped[str] = mapped_column(String(16), default="draft", nullable=False)
    simulation_result: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class FraudCluster(Base):
    __tablename__ = "fraud_cluster"
    __table_args__ = (Index("idx_fraud_cluster_date", "task_date"), Index("idx_fraud_cluster_key", "task_date", "cluster_key_value"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    cluster_key_type: Mapped[str] = mapped_column(String(32), nullable=False)
    cluster_key_value: Mapped[str] = mapped_column(String(256), nullable=False)
    caller_count: Mapped[int] = mapped_column(Integer, default=0)
    sms_count: Mapped[int] = mapped_column(Integer, default=0)
    representative_contents: Mapped[list] = mapped_column(json_type, default=list, nullable=False)
    related_entities: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    risk_reason: Mapped[str | None] = mapped_column(Text)
    judgment: Mapped[dict] = mapped_column(json_type, default=dict, nullable=False)
    action: Mapped[str] = mapped_column(String(24), default="display_only", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class BlacklistTraceback(Base):
    __tablename__ = "blacklist_traceback"
    __table_args__ = (Index("idx_blacklist_traceback_date", "task_date"), Index("idx_blacklist_traceback_hit", "hit_type", "hit_value"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    blacklist_id: Mapped[int] = mapped_column(Integer, ForeignKey("blacklist.id"), nullable=False)
    task_date: Mapped[date] = mapped_column(Date, nullable=False)
    hit_type: Mapped[str] = mapped_column(String(16), nullable=False)
    hit_value: Mapped[str] = mapped_column(String(256), nullable=False)
    matched_sms_count: Mapped[int] = mapped_column(Integer, default=0)
    matched_caller_count: Mapped[int] = mapped_column(Integer, default=0)
    sample_sms_ids: Mapped[list] = mapped_column(json_type, default=list, nullable=False)
    action: Mapped[str] = mapped_column(String(24), default="trace_only", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class LLMCallLog(Base):
    __tablename__ = "llm_call_log"
    __table_args__ = (Index("idx_llm_call_log_date", "task_date"), Index("idx_llm_call_log_batch", "batch_id"), Index("idx_llm_call_log_scope", "scope", "status"),)
    id: Mapped[int] = mapped_column(bigint_type, primary_key=True, autoincrement=True)
    task_date: Mapped[date | None] = mapped_column(Date)
    batch_id: Mapped[int | None] = mapped_column(bigint_type)
    scope: Mapped[str] = mapped_column(String(24), nullable=False)
    caller: Mapped[str | None] = mapped_column(String(32))
    content_hash: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_chars: Mapped[int | None] = mapped_column(Integer)
    response_chars: Mapped[int | None] = mapped_column(Integer)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    method: Mapped[str | None] = mapped_column(String(24))
    error: Mapped[str | None] = mapped_column(Text)
    prompt_excerpt: Mapped[str | None] = mapped_column(Text)
    response_excerpt: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class User(Base):
    __tablename__ = "user"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(16), default="viewer", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class PhoneMaskRule(Base):
    __tablename__ = "phone_mask_rule"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    mask_type: Mapped[str] = mapped_column(String(16), default="middle", nullable=False)
    reveal_prefix: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    mask_length: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    reveal_suffix: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class WorkerModeConfig(Base):
    __tablename__ = "worker_mode_config"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    mode: Mapped[str] = mapped_column(String(32), default="rule_only", nullable=False)
    auto_run: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    description: Mapped[str | None] = mapped_column(String(256))
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())
