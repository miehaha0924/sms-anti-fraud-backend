from __future__ import annotations

from typing import Protocol

from app.schemas import CallerJudgment, ContentResult, EvidenceCard


class RuleResultLike(Protocol):
    label: str
    category: str
    confidence: float
    reason: str


class SMSRuleEvaluator(Protocol):
    def judge_sms(self, evidence: EvidenceCard) -> RuleResultLike: ...


class CallerRuleEvaluator(Protocol):
    def judge_caller(self, profile: dict) -> RuleResultLike: ...


class SMSJudge(Protocol):
    async def judge(
        self,
        evidence: EvidenceCard,
        *,
        task_date=None,
        batch_id: int | None = None,
    ) -> ContentResult: ...


class CallerJudge(Protocol):
    async def judge(
        self,
        caller: str,
        profile: dict,
        top_contents: list[dict],
        *,
        task_date=None,
        batch_id: int | None = None,
        scope: str = "caller_judge",
    ) -> CallerJudgment: ...
