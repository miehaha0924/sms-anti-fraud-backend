from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rule_engine import RuleEngine
from app.models import CallerResult, DayEndDiff
from config.settings import settings


class DiffAnalyzer:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.rule_engine = RuleEngine(settings.sms_rule, settings.caller_rule)

    @staticmethod
    def _diff_type(rule_label: str, llm_label: str, rule_category: str | None, llm_category: str | None) -> str:
        rule_spam = rule_label == "spam_sender"
        llm_spam = llm_label == "spam_sender"
        if not rule_spam and llm_spam:
            return "rule_miss"
        if rule_spam and not llm_spam:
            return "rule_overkill"
        if rule_spam and llm_spam and rule_category != llm_category:
            return "category_diff"
        return "consistent"

    @staticmethod
    def _miss_reason(profile: dict, evidence: dict) -> str | None:
        keyword_summary = evidence.get("keyword_summary") or {}
        entity_summary = evidence.get("entity_summary") or {}
        if not keyword_summary:
            return "keyword_missing"
        if profile.get("risk_keyword_sms_ratio", 0) > 0:
            return "threshold_low_score"
        if (entity_summary.get("urls") or entity_summary.get("phones_in_content")) and not entity_summary.get("blacklist_hits"):
            return "entity_not_listed"
        if profile.get("similar_dup_ratio", 0) >= 0.5:
            return "template_variant"
        if profile.get("callee_count") is None or profile.get("sms_count_5m_max") is None:
            return "parser_missing_field"
        return "behavior_weak_signal"

    async def analyze(self, task_date: date) -> list[DayEndDiff]:
        rows = (
            await self.session.scalars(
                select(CallerResult)
                .where(CallerResult.task_date == task_date, CallerResult.is_intermediate.is_(False))
                .order_by(CallerResult.caller)
            )
        ).all()
        diffs = []
        for row in rows:
            profile = row.profile or {}
            evidence = row.evidence or {}
            rule_result = self.rule_engine.judge_caller(profile)
            diff_type = self._diff_type(rule_result.label, row.label, rule_result.category, row.category)
            miss_reason = self._miss_reason(profile, evidence) if diff_type == "rule_miss" else None
            diffs.append(
                DayEndDiff(
                    task_date=task_date,
                    caller=row.caller,
                    rule_label=rule_result.label,
                    rule_category=rule_result.category,
                    rule_reason=rule_result.reason,
                    llm_label=row.label,
                    llm_category=row.category,
                    llm_confidence=row.confidence,
                    llm_reason=row.reason,
                    diff_type=diff_type,
                    miss_reason=miss_reason,
                    evidence_snapshot={
                        "profile": profile,
                        "evidence": evidence,
                        "method": row.method,
                    },
                )
            )
        self.session.add_all(diffs)
        return diffs
