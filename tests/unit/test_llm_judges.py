from dataclasses import replace

from app.core.hasher import SIMHASH_DISTANCE_THRESHOLD, content_hash, hamming_distance
from app.schemas import EvidenceCard
from app.services.caller_judge import CallerJudgeService
from app.services.content_cache import ContentCache
from app.services.sms_judge import SMSJudgeService
from config.settings import settings


class FailingRuleEngine:
    def judge_sms(self, evidence):
        raise AssertionError("full_llm 单条研判不应调用规则引擎")

    def judge_caller(self, profile):
        raise AssertionError("LLM 号码研判不应调用规则引擎")


class CapturingLLM:
    def __init__(self, response):
        self.response = response
        self.prompts = []

    async def complete(self, prompt, *, max_tokens=None, attempts=3, **kwargs):
        self.prompts.append(prompt)
        return self.response


async def test_full_llm_sms_judgment_is_independent_from_rules_and_keywords():
    llm = CapturingLLM({"label": "normal", "category": "正常信息", "confidence": 0.8, "reason": "语义正常"})
    config = replace(settings, scene_mode="full_llm")
    service = SMSJudgeService(FailingRuleEngine(), llm, config)
    evidence = EvidenceCard(
        caller="10690000",
        callee=None,
        content="您的快递已到，请及时取件 https://example.com/a",
        content_normalized="您的快递已到,请及时取件",
        domain_list=["example.com"],
        keyword_hits={"利益诱导": ["返利"]},
        keyword_score=9,
        similar_content_count=1,
        similar_contents=["您的快递已到，请于今晚前取件。 https://example.com/b"],
    )

    result = await service.judge(evidence)

    assert result.sms_label == "normal"
    assert "您的快递已到，请于今晚前取件。" in llm.prompts[0]
    assert "example.com" not in llm.prompts[0]
    assert "example[.]com" in llm.prompts[0]
    assert "example.com" not in service._build_fallback_prompt(evidence)
    assert "规则引擎" not in llm.prompts[0]
    assert "关键词" not in llm.prompts[0]


async def test_llm_caller_judgment_is_independent_from_rule_results():
    llm = CapturingLLM({"label": "normal_sender", "category": "正常信息", "confidence": 0.8, "reason": "正常通知"})
    config = replace(settings, scene_mode="caller_llm")
    service = CallerJudgeService(FailingRuleEngine(), llm, config)
    profile = {
        "sms_total": 100,
        "unique_content": 2,
        "dup_ratio": 0.98,
        "top_content_ratio": 0.8,
        "spam_count": 100,
        "spam_ratio": 1,
        "category_dist": {"利益诱导": 100},
    }

    result = await service.judge(
        "10690000",
        profile,
        [{"content": "快递到达通知 https://example.com/a", "count": 80, "variant_count": 12}],
    )

    assert result.label == "normal_sender"
    assert "MD5变体12种" in llm.prompts[0]
    assert "[URL]" in llm.prompts[0]
    assert "example.com" not in llm.prompts[0]
    assert "规则引擎" not in llm.prompts[0]
    assert "单条判定" not in llm.prompts[0]
    assert '"利益诱导": 100' not in llm.prompts[0]


def test_content_cache_returns_similar_original_text():
    cache = ContentCache()
    first = "尊敬的客户，请尽快处理逾期账单"
    second = "尊敬的客户，请尽快处理逾期账单。"
    first_key = content_hash(first)
    second_key = content_hash(second)
    cache.register_content(first_key, first, first)
    cache.register_content(second_key, second, second)
    cache.increment(first_key)
    cache.increment(second_key)
    cache.increment(second_key)

    assert cache.find_similar_contents(first_key) == [second]
    assert cache.similar_content_count(first_key) == 2


def test_content_cache_bucketing_covers_relaxed_simhash_threshold():
    cache = ContentCache()
    base = 0
    near = (1 << 0) | (1 << 1) | (1 << 16) | (1 << 32) | (1 << 48)
    cache._contents = {"base": "base text", "near": "near text"}
    cache._simhashes = {"base": base, "near": near}
    cache._count = {"near": 3}
    for key, fingerprint in cache._simhashes.items():
        for band in range(8):
            bucket = (band, (fingerprint >> (band * 8)) & 0xFF)
            cache._simhash_buckets.setdefault(bucket, set()).add(key)

    assert hamming_distance(base, near) == SIMHASH_DISTANCE_THRESHOLD
    assert all(((base >> (band * 16)) & 0xFFFF) != ((near >> (band * 16)) & 0xFFFF) for band in range(4))
    assert cache.find_similar_evidence("base") == [("near", "near text", 3)]
