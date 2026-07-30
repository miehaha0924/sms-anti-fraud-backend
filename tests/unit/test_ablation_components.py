from datetime import date, datetime

from app.core.entity_extractor import extract_entities
from app.core.hasher import content_hash
from app.core.keyword_matcher import KeywordMatcher
from app.core.preprocessor import normalize_text
from app.schemas import CallerJudgment, ContentResult, RawSMS
from app.services.caller_aggregator import CallerAggregator
from app.services.caller_judge import CallerLLMJudge, CallerRuleJudge
from app.services.content_cache import ContentCache
from app.services.evidence_builder import EvidenceCardBuilder, EvidenceOptions
from app.services.factory import build_pipeline, seed_specs
from app.services.sms_judge import SMSLLMJudge, SMSRuleJudge


class FakeLLM:
    async def complete(self, prompt, **kwargs):
        return {"label": "normal", "category": "正常信息", "confidence": 0.9, "reason": "fake"}


class CapturingSMSJudge:
    def __init__(self):
        self.evidence = []

    async def judge(self, evidence, **kwargs):
        self.evidence.append(evidence)
        return ContentResult("normal", "正常信息", 0.9, "captured", "test")


class FixedCallerJudge:
    async def judge(self, caller, profile, top_contents, **kwargs):
        return CallerJudgment("normal_sender", "正常信息", 0.9, "fixed", "test")


class FixedSMSRules:
    def judge_sms(self, evidence):
        return type("Result", (), {"label": "normal", "category": "正常信息", "confidence": 0.9, "reason": "fixed"})()


class FixedCallerRules:
    def judge_caller(self, profile):
        return type("Result", (), {"label": "normal_sender", "category": "正常信息", "confidence": 0.9, "reason": "fixed"})()


def test_evidence_groups_can_be_disabled_independently():
    keywords, combos = seed_specs()
    cache = ContentCache()
    aggregator = CallerAggregator()
    options = EvidenceOptions(
        entities=False,
        keywords=False,
        blacklist=False,
        callee_history=False,
        repetition=False,
        url_sharing=False,
    )
    builder = EvidenceCardBuilder(
        KeywordMatcher(keywords, combos),
        {("phone", "13800000001"), ("domain", "example.com")},
        cache,
        aggregator,
        options,
    )
    row = RawSMS(
        "13800000001",
        "13900000001",
        "高额返利请访问 hTtP://example.com/a",
        datetime(2026, 7, 11, 10),
    )
    normalized = normalize_text(row.content)
    key = content_hash(normalized)
    cache.register_content(key, normalized, row.content)
    cache.increment(key)

    evidence = builder.build(row, normalized, key, extract_entities(row.content))

    assert evidence.content == row.content
    assert evidence.phone_list == []
    assert evidence.domain_list == []
    assert evidence.url_is_obfuscated is False
    assert evidence.keyword_hits == {}
    assert evidence.keyword_score == 0
    assert evidence.caller_in_blacklist is False
    assert evidence.domain_in_blacklist is False
    assert evidence.callee_is_new is None
    assert evidence.same_content_count == 0
    assert evidence.similar_contents == []


async def test_factory_exposes_rule_and_llm_judges_as_separate_components():
    rule_only = await build_pipeline("rule_only")
    caller_llm = await build_pipeline("caller_llm", llm_client=FakeLLM())
    full_llm = await build_pipeline("full_llm", llm_client=FakeLLM())

    assert isinstance(rule_only.sms_judge, SMSRuleJudge)
    assert isinstance(rule_only.caller_judge, CallerRuleJudge)
    assert isinstance(caller_llm.sms_judge, SMSRuleJudge)
    assert isinstance(caller_llm.caller_judge, CallerLLMJudge)
    assert isinstance(full_llm.sms_judge, SMSLLMJudge)
    assert isinstance(full_llm.caller_judge, CallerLLMJudge)


async def test_sms_and_caller_rule_evaluators_can_be_injected_separately():
    sms_rules = FixedSMSRules()
    caller_rules = FixedCallerRules()
    pipeline = await build_pipeline(
        "rule_only",
        sms_rule_engine=sms_rules,
        caller_rule_engine=caller_rules,
    )

    assert pipeline.sms_judge.rule_engine is sms_rules
    assert pipeline.caller_judge.rule_engine is caller_rules


async def test_pipeline_accepts_ablation_options_and_custom_judges():
    sms_judge = CapturingSMSJudge()
    pipeline = await build_pipeline(
        "rule_only",
        evidence_options=EvidenceOptions(keywords=False, repetition=False),
        sms_judge=sms_judge,
        caller_judge=FixedCallerJudge(),
    )

    await pipeline.process_batch(
        [RawSMS("13800000001", None, "兼职返利，先垫付后返利", datetime(2026, 7, 11, 10))],
        date(2026, 7, 11),
    )
    callers = await pipeline.finish_task(date(2026, 7, 11))

    assert sms_judge.evidence[0].keyword_hits == {}
    assert sms_judge.evidence[0].same_content_count == 0
    assert callers[0].method == "test"
