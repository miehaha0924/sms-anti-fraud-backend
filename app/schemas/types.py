from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(slots=True)
class RawSMS:
    caller: str
    callee: str | None
    content: str | None
    receive_time: datetime | None
    raw_record_id: int | None = None
    batch_id: int | None = None


@dataclass(slots=True)
class EvidenceCard:
    caller: str
    callee: str | None
    content: str | None
    content_normalized: str | None
    phone_list: list[str] = field(default_factory=list)
    url_list: list[str] = field(default_factory=list)
    domain_list: list[str] = field(default_factory=list)
    url_or_domain: str | None = None
    url_or_domain_normalized: str | None = None
    url_or_domain_host: str | None = None
    url_or_domain_variants: list[str] = field(default_factory=list)
    url_is_obfuscated: bool = False
    url_obfuscation_type: str | None = None
    url_in_blacklist: bool = False
    url_or_domain_shared_count: int = 0
    has_phone: bool = False
    has_url: bool = False
    caller_in_blacklist: bool = False
    phone_in_blacklist: bool = False
    domain_in_blacklist: bool = False
    callee_in_blacklist: bool = False
    callee_is_new: bool | None = None
    same_content_count: int = 0
    similar_content_count: int = 0
    similar_contents: list[str] = field(default_factory=list)
    keyword_hits: dict[str, list[str]] = field(default_factory=dict)
    keyword_score: float = 0.0
    keyword_category: str | None = None
    # 归属地证据：无被叫、号段表不可用或消融关闭时全部保持默认值，不参与任何研判
    callee_province: str | None = None
    callee_city: str | None = None
    callee_carrier: str | None = None
    callee_number_type: str | None = None
    callee_is_mvno: bool = False
    caller_province: str | None = None
    caller_city: str | None = None
    caller_carrier: str | None = None
    caller_number_type: str | None = None
    caller_is_mvno: bool = False
    geo_same_city: bool | None = None
    geo_same_province: bool | None = None


@dataclass(slots=True)
class ContentResult:
    sms_label: str
    sms_category: str
    sms_confidence: float
    sms_reason: str
    sms_method: str


@dataclass(slots=True)
class CallerJudgment:
    label: str
    category: str
    confidence: float
    reason: str
    method: str
    risk_level: str | None = None
