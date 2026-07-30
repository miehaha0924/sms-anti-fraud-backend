from __future__ import annotations

import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.entity_extractor import extract_entities
from app.core.keyword_matcher import ComboSpec, KeywordMatcher, KeywordSpec
from app.core.preprocessor import normalize_text
from app.core.rule_engine import RuleEngine
from app.core.rule_expression import RuleExpressionError, validate_expression
from app.models import CandidateRule, ComboRule, KeywordRule, SMSRecord
from app.schemas import EvidenceCard
from app.services.factory import seed_specs
from config.settings import VALID_CATEGORIES, settings


class RuleSimulator:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.rule_engine = RuleEngine(settings.sms_rule, settings.caller_rule)

    async def _base_specs(self) -> tuple[list[KeywordSpec], list[ComboSpec]]:
        keyword_rows = (await self.session.scalars(select(KeywordRule).where(KeywordRule.enabled))).all()
        combo_rows = (await self.session.scalars(select(ComboRule).where(ComboRule.enabled))).all()
        if not keyword_rows:
            return seed_specs()
        keywords = [KeywordSpec(row.category, row.keyword, row.weight, row.is_regex) for row in keyword_rows]
        combos = [ComboSpec(row.category, tuple(row.keywords), row.bonus_weight) for row in combo_rows]
        return keywords, combos

    @staticmethod
    def _candidate_spec(candidate: CandidateRule) -> KeywordSpec:
        if candidate.rule_type != "keyword":
            raise ValueError("仅支持 keyword 候选规则模拟")
        payload = candidate.rule_payload or {}
        category = str(payload.get("category") or "")
        keyword = str(payload.get("keyword") or "")
        is_regex = bool(payload.get("is_regex", False))
        weight = float(payload.get("weight", 1.0))
        if not category or category not in VALID_CATEGORIES:
            raise ValueError("候选规则缺少合法 category")
        if not keyword:
            raise ValueError("候选规则缺少 keyword")
        if is_regex:
            re.compile(keyword)
        else:
            try:
                validate_expression(keyword)
            except RuleExpressionError as exc:
                raise ValueError(f"候选规则表达式格式不合法: {exc}") from exc
        return KeywordSpec(category, keyword, weight, is_regex)

    @staticmethod
    def _evidence(record: SMSRecord, matcher: KeywordMatcher) -> EvidenceCard:
        normalized = normalize_text(record.content)
        entities = extract_entities(record.content)
        matched = matcher.match(normalized)
        return EvidenceCard(
            caller=record.caller,
            callee=record.callee,
            content=record.content,
            content_normalized=normalized,
            phone_list=entities.phones,
            url_list=entities.urls,
            domain_list=entities.domains,
            url_or_domain=entities.url_or_domain,
            url_or_domain_normalized=entities.url_or_domain_normalized,
            url_or_domain_host=entities.url_or_domain_host,
            url_or_domain_variants=entities.url_or_domain_variants,
            url_is_obfuscated=entities.url_is_obfuscated,
            url_obfuscation_type=entities.url_obfuscation_type,
            has_phone=bool(entities.phones),
            has_url=bool(entities.urls),
            keyword_hits=matched.hits,
            keyword_score=matched.score,
            keyword_category=matched.category,
            same_content_count=1,
        )

    async def simulate(self, task_date: date, candidates: list[CandidateRule]) -> list[CandidateRule]:
        records = (
            await self.session.scalars(
                select(SMSRecord).where(SMSRecord.task_date == task_date).order_by(SMSRecord.id)
            )
        ).all()
        base_keywords, combos = await self._base_specs()
        total = len(records)

        for candidate in candidates:
            try:
                candidate_spec = self._candidate_spec(candidate)
            except Exception as exc:
                candidate.validation_status = "rejected"
                candidate.simulation_result = {"accepted": False, "error": str(exc)}
                continue

            matcher = KeywordMatcher([*base_keywords, candidate_spec], combos)
            converted = 0
            normal_changed = 0
            sample_sms_ids: list[int] = []
            for record in records:
                evidence = self._evidence(record, matcher)
                result = self.rule_engine.judge_sms(evidence)
                if record.sms_label != "spam" and result.label == "spam":
                    converted += 1
                    if record.sms_label == "normal":
                        normal_changed += 1
                    if len(sample_sms_ids) < 20:
                        sample_sms_ids.append(record.id)

            normal_changed_limit = max(1, int(total * 0.005)) if total else 0
            accepted = converted > 0 and normal_changed <= normal_changed_limit
            candidate.validation_status = "simulated" if accepted else "rejected"
            candidate.simulation_result = {
                "rule_miss_converted": converted,
                "normal_changed": normal_changed,
                "normal_changed_limit": normal_changed_limit,
                "accepted": accepted,
                "sample_sms_ids": sample_sms_ids,
                "total_sms": total,
            }
        return candidates
