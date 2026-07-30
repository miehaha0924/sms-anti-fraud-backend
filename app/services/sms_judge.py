from __future__ import annotations

import re

from openai import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError

from app.core.llm_client import LLMClient
from app.services.judging import SMSRuleEvaluator
from app.schemas import ContentResult, EvidenceCard
from config.settings import Settings, sanitize_category, sanitize_sms_label


class SMSRuleJudge:
    def __init__(self, rule_engine: SMSRuleEvaluator):
        self.rule_engine = rule_engine
        self.llm_client = None

    async def judge(self, evidence: EvidenceCard, *, task_date=None, batch_id: int | None = None) -> ContentResult:
        rule = self.rule_engine.judge_sms(evidence)
        return ContentResult(rule.label, rule.category, rule.confidence, rule.reason, "rule")


class SMSLLMJudge:
    def __init__(self, llm_client: LLMClient, config: Settings):
        self.rule_engine = None
        self.llm_client = llm_client
        self._prompt_tpl = config.prompts.sms_judge
        self._fallback_tpl = config.prompts.sms_judge_fallback
        self._llm_cfg = config.llm

    # ── prompt 构建 ──────────────────────────────────

    def _format_contents(self, contents: list[str]) -> str:
        top_n = self._llm_cfg.sms_similar_top_n
        limit = self._llm_cfg.sms_content_limit
        lines = []
        for index, content in enumerate(contents[:top_n], 1):
            masked = re.sub(r"https?://\S+", "[URL]", content, flags=re.IGNORECASE)[:limit]
            lines.append(f"  {index}. {masked}")
        return "\n".join(lines) or "  （无相似短信）"

    def _build_prompt(self, evidence: EvidenceCard) -> str:
        content_for_llm = re.sub(r"https?://\S+", "[URL]", evidence.content or "", flags=re.I)
        return self._prompt_tpl.format(
            content=content_for_llm[:self._llm_cfg.sms_content_limit],
            caller=evidence.caller,
            phone_list=evidence.phone_list or "无",
            domain_list=[domain.replace(".", "[.]") for domain in evidence.domain_list] or "无",
            url_or_domain=evidence.url_or_domain or "无",
            url_or_domain_variants=evidence.url_or_domain_variants or "无",
            url_is_obfuscated=evidence.url_is_obfuscated,
            url_obfuscation_type=evidence.url_obfuscation_type or "无",
            caller_blacklist=evidence.caller_in_blacklist,
            phone_blacklist=evidence.phone_in_blacklist,
            domain_blacklist=evidence.domain_in_blacklist,
            url_blacklist=evidence.url_in_blacklist,
            same_content_count=evidence.same_content_count,
            similar_content_count=evidence.similar_content_count,
            similar_contents=self._format_contents(evidence.similar_contents),
        )

    def _build_fallback_prompt(self, evidence: EvidenceCard) -> str:
        content_for_llm = re.sub(r"https?://\S+", "[URL]", evidence.content or "", flags=re.I)
        return self._fallback_tpl.format(
            content=content_for_llm[:self._llm_cfg.sms_content_limit],
            similar_contents=self._format_contents(evidence.similar_contents),
        )

    # ── LLM 结果 ────────────────────────────────────

    @staticmethod
    def _from_llm(llm_data: dict, method: str) -> ContentResult:
        label = sanitize_sms_label(llm_data.get("label", "uncertain"))
        category = sanitize_category(str(llm_data.get("category", "正常信息")))
        confidence = float(llm_data.get("confidence", 0.5))

        return ContentResult(
            sms_label=label,
            sms_category=category,
            sms_confidence=confidence,
            sms_reason=str(llm_data.get("reason", "模型未给出理由")),
            sms_method=method,
        )

    async def judge(self, evidence: EvidenceCard, *, task_date=None, batch_id: int | None = None) -> ContentResult:
        method = "llm"
        try:
            data = await self.llm_client.complete(
                self._build_prompt(evidence),
                max_tokens=self._llm_cfg.sms_max_tokens,
                attempts=self._llm_cfg.sms_attempts,
                scope="sms_judge",
                caller=evidence.caller,
                content_hash=None,
                task_date=task_date,
                batch_id=batch_id,
            )
        except (APIConnectionError, APITimeoutError, RateLimitError, APIStatusError, ValueError):
            method = "llm_fallback"
            data = await self.llm_client.complete(
                self._build_fallback_prompt(evidence),
                max_tokens=self._llm_cfg.sms_max_tokens,
                attempts=self._llm_cfg.fallback_attempts,
                scope="sms_judge_fallback",
                caller=evidence.caller,
                content_hash=None,
                task_date=task_date,
                batch_id=batch_id,
            )

        return self._from_llm(data, method)


class SMSJudgeService:
    """Backward-compatible facade; new code should inject a concrete judge."""

    def __init__(self, rule_engine: SMSRuleEvaluator, llm_client: LLMClient | None, config: Settings):
        self.scene_mode = config.scene_mode
        if self.scene_mode == "full_llm":
            if llm_client is None:
                raise RuntimeError("full_llm 模式缺少 LLM client")
            self._delegate = SMSLLMJudge(llm_client, config)
        else:
            self._delegate = SMSRuleJudge(rule_engine)
        self.rule_engine = self._delegate.rule_engine
        self.llm_client = self._delegate.llm_client

    def _build_prompt(self, evidence: EvidenceCard) -> str:
        if not isinstance(self._delegate, SMSLLMJudge):
            raise RuntimeError("短信规则研判不构建 LLM prompt")
        return self._delegate._build_prompt(evidence)

    def _build_fallback_prompt(self, evidence: EvidenceCard) -> str:
        if not isinstance(self._delegate, SMSLLMJudge):
            raise RuntimeError("短信规则研判不构建 LLM fallback prompt")
        return self._delegate._build_fallback_prompt(evidence)

    async def judge(self, evidence: EvidenceCard, *, task_date=None, batch_id: int | None = None) -> ContentResult:
        return await self._delegate.judge(evidence, task_date=task_date, batch_id=batch_id)
