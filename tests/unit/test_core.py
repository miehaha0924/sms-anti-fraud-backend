from datetime import date, datetime

from app.core.entity_extractor import extract_entities
from app.core.hasher import content_hash, hamming_distance, simhash
from app.core.keyword_matcher import KeywordMatcher, KeywordSpec
from app.core.preprocessor import normalize_text
from app.core.rule_engine import RuleEngine
from app.schemas import ContentResult, EvidenceCard, RawSMS
from app.services.caller_aggregator import CallerAggregator
from app.services.factory import _blacklist_keys, build_pipeline, seed_specs
from config.settings import settings


def _engine() -> RuleEngine:
    return RuleEngine(settings.sms_rule, settings.caller_rule)


def test_preprocessor_removes_obfuscation_and_noise():
    assert normalize_text("本 金\u200b结 清😀") == "本金结清"
    assert normalize_text("ＡＢＣ １２３") == "abc 123"


def test_entity_extraction_handles_phone_and_url():
    result = extract_entities("联系13800138000，访问 https://fraud.example.com/a")
    assert result.phones == ["13800138000"]
    assert "fraud.example.com" in result.domains
    assert result.url_is_obfuscated is False


def test_url_analysis_detects_image_sample_and_other_obfuscations():
    image_sample = extract_entities("我给你发了名片：hTtP://1596520121")
    assert image_sample.url_or_domain == "hTtP://1596520121"
    assert image_sample.url_or_domain_host == "95.40.246.185"
    assert "http://95.40.246.185" in image_sample.url_or_domain_variants
    assert image_sample.url_is_obfuscated is True
    assert image_sample.url_obfuscation_type == "mixed_case_scheme,ipv4_decimal_integer"

    samples = {
        "http://0x7f000001/a": ("127.0.0.1", "ipv4_hex_integer"),
        "http://017700000001": ("127.0.0.1", "ipv4_octal_integer"),
        "hxxp[:]//evil[.]com/a": ("evil.com", "hxxp_scheme"),
        "http:\\\\2130706433": ("127.0.0.1", "backslash_separator"),
        "http://safe.com@evil.com": ("evil.com", "userinfo_host"),
        "http://%65vil.com": ("evil.com", "percent_encoded_host"),
        "ｈｔｔｐ：／／ｅｖｉｌ．ｃｏｍ": ("evil.com", "fullwidth_characters"),
        "http://127.1": ("127.0.0.1", "ipv4_short_form"),
        "http://0x7f.0.0.01": ("127.0.0.1", "ipv4_mixed_radix"),
    }
    for text, (host, disguise) in samples.items():
        result = extract_entities(text)
        assert result.url_or_domain_host == host
        assert disguise in (result.url_obfuscation_type or "")

    malformed = extract_entities("访问 http://[not-ipv6")
    assert malformed.url_is_obfuscated is True
    assert "malformed_url" in (malformed.url_obfuscation_type or "")


def test_url_or_domain_keeps_only_the_first_entity_field():
    result = extract_entities("先看 first.example.com，再看 https://second.example.com/a")
    assert result.url_or_domain == "first.example.com"
    assert result.url_or_domain_host == "first.example.com"


def test_url_blacklist_keeps_exact_path_while_domain_blacklist_uses_host():
    assert _blacklist_keys("url", "hTtP://2130706433/a") == {("url", "http://127.0.0.1/a")}
    assert _blacklist_keys("domain", "2130706433") == {("domain", "127.0.0.1")}


def test_hash_and_simhash_are_deterministic():
    assert content_hash("同一内容") == content_hash("同一内容")
    assert hamming_distance(simhash("本金结清方案"), simhash("本金结清方案")) == 0


def test_keyword_combo_is_high_confidence_but_notice_is_not():
    keywords, combos = seed_specs()
    matcher = KeywordMatcher(keywords, combos)
    risky = matcher.match("逾期欠款可减免结清")
    notice = matcher.match("您的验证码为123456，请勿泄露")
    assert risky.category == "骚扰催收" and risky.score >= 3
    assert notice.category == "正常信息" and notice.score == 0


def test_keyword_matcher_aliases_legacy_categories_without_double_counting():
    matcher = KeywordMatcher(
        [
            KeywordSpec("诈骗", "返利", 1.0),
            KeywordSpec("利益诱导", "返利", 2.0),
        ],
        [],
    )
    matched = matcher.match("返利")

    assert matched.category == "利益诱导"
    assert matched.score == 2.0
    assert matched.hits == {"利益诱导": ["返利"]}


def test_rule_engine_avoids_url_only_false_positive():
    keywords, combos = seed_specs()
    matched = KeywordMatcher(keywords, combos).match("物流已送达 https://example.com/a")
    evidence = EvidenceCard(caller="10690000", callee=None, content="物流已送达 https://example.com/a", content_normalized="物流已送达 https://example.com/a", url_list=["https://example.com/a"], domain_list=["example.com"], has_url=True, keyword_hits=matched.hits, keyword_score=matched.score, keyword_category=matched.category)
    result = _engine().judge_sms(evidence)
    assert result.label == "normal"
    assert result.category == "正常信息"


def test_rule_engine_uses_url_obfuscation_and_exact_url_blacklist_as_evidence():
    plain = EvidenceCard(
        caller="10690000",
        callee=None,
        content="访问 http://127.0.0.1",
        content_normalized="访问 http://127.0.0.1",
        url_list=["http://127.0.0.1"],
        domain_list=["127.0.0.1"],
        has_url=True,
    )
    obfuscated = EvidenceCard(
        caller="10690000",
        callee=None,
        content="访问 hTtP://2130706433",
        content_normalized="访问 http://2130706433",
        url_list=["hTtP://2130706433"],
        domain_list=["127.0.0.1"],
        has_url=True,
        url_is_obfuscated=True,
        url_obfuscation_type="mixed_case_scheme,ipv4_decimal_integer",
    )
    blacklisted = EvidenceCard(
        caller="10690000",
        callee=None,
        content="访问 http://evil.example/a",
        content_normalized="访问 http://evil.example/a",
        url_list=["http://evil.example/a"],
        domain_list=["evil.example"],
        has_url=True,
        url_in_blacklist=True,
    )

    assert _engine().judge_sms(obfuscated).score > _engine().judge_sms(plain).score
    assert "URL伪装" in _engine().judge_sms(obfuscated).reason
    assert _engine().judge_sms(blacklisted).label == "spam"


async def test_pipeline_tracks_canonical_url_sharing_across_callers():
    pipeline = await build_pipeline("rule_only")
    rows = [
        RawSMS("13800000001", None, "入口 http://2130706433/a", datetime(2026, 7, 6, 13, 40)),
        RawSMS("13800000002", None, "入口 http://0x7f000001/b", datetime(2026, 7, 6, 13, 41)),
    ]
    await pipeline.process_batch(rows, date(2026, 7, 6))
    results = await pipeline.judge_callers(date(2026, 7, 6), pipeline.aggregator.all_callers())

    assert all(row.profile["max_url_or_domain_sms_count"] == 2 for row in results)
    assert all(row.profile["max_url_or_domain_caller_count"] == 2 for row in results)
    assert all(row.evidence["url_or_domain_sharing"][0]["host"] == "127.0.0.1" for row in results)


async def test_url_obfuscation_signature_does_not_reuse_plain_url_cache():
    pipeline = await build_pipeline("rule_only")
    task_date = date(2026, 7, 6)
    await pipeline.process_batch(
        [RawSMS("13800000001", None, "入口 http://example.com", datetime(2026, 7, 6, 13, 40))],
        task_date,
    )
    await pipeline.process_batch(
        [RawSMS("13800000001", None, "入口 hTtP://example.com", datetime(2026, 7, 6, 13, 41))],
        task_date,
    )

    assert pipeline.stats()["unique_contents"] == 2


def test_obvious_porn_keyword_is_direct_spam():
    keywords, combos = seed_specs()
    matched = KeywordMatcher(keywords, combos).match("同城裸聊私密视频资源")
    evidence = EvidenceCard(
        caller="13800000000",
        callee=None,
        content="同城裸聊私密视频资源",
        content_normalized="同城裸聊私密视频资源",
        keyword_hits=matched.hits,
        keyword_score=matched.score,
        keyword_category=matched.category,
    )
    result = _engine().judge_sms(evidence)

    assert result.label == "spam"
    assert result.category == "色情低俗"


def test_rule_engine_understands_anti_fraud_context():
    evidence = EvidenceCard(caller="95511", callee=None, content="请警惕诈骗：刷单返现都是骗子", content_normalized="请警惕诈骗：刷单返现都是骗子", keyword_hits={"诱导加好友/引流": ["刷单"]}, keyword_score=3.0, keyword_category="诱导加好友/引流")
    assert _engine().judge_sms(evidence).label == "normal"


def test_notification_sender_is_not_penalized_for_bulk_delivery():
    profile = {"sms_total": 100, "unique_content": 1, "dup_ratio": 0.99, "spam_ratio": 0, "dominant_category": "正常信息", "blacklist_hits": 0, "sms_count_5m_max": 50}
    assert _engine().judge_caller(profile).label == "normal_sender"


def test_sms_hard_rule_uses_similar_occurrence_count_with_risk_keyword():
    evidence = EvidenceCard(
        caller="13800000000",
        callee=None,
        content="本金分期处理",
        content_normalized="本金分期处理",
        same_content_count=1,
        similar_content_count=49,
        keyword_hits={"骚扰催收": ["本金分期"]},
        keyword_score=2.0,
        keyword_category="骚扰催收",
    )

    result = _engine().judge_sms(evidence)

    assert result.label == "spam"
    assert "相似内容出现50次" in result.reason


def test_caller_hard_rule_uses_callee_spread_only_when_callee_is_known():
    profile = {
        "sms_total": 20,
        "unique_content": 20,
        "similar_content_clusters": 20,
        "dup_ratio": 0,
        "similar_dup_ratio": 0,
        "spam_ratio": 0,
        "dominant_category": "广告营销",
        "blacklist_hits": 0,
        "risk_keyword_sms_ratio": 0.1,
        "sms_count_5m_max": 0,
        "callee_count": None,
        "unique_callee_ratio": None,
    }
    without_callee = _engine().judge_caller(profile)
    with_callee = _engine().judge_caller({**profile, "callee_count": 20, "unique_callee_ratio": 1.0})

    assert without_callee.label == "normal_sender"
    assert with_callee.label == "spam_sender"
    assert "20个不同被叫" in with_callee.reason


def test_caller_aggregator_builds_simhash_clusters_from_md5_variants():
    aggregator = CallerAggregator()
    result = ContentResult("spam", "骚扰催收", 0.9, "test", "rule")
    for key, text in (("first", "尊敬客户请处理逾期账单"), ("second", "尊敬客户请处理逾期账单。")):
        evidence = EvidenceCard(
            caller="13800000000",
            callee="13900000000",
            content=text,
            content_normalized=text,
            keyword_hits={"骚扰催收": ["逾期"]},
        )
        aggregator.update("13800000000", key, evidence, result, None, evidence.callee)

    profile = aggregator.get_profile("13800000000")
    top_cluster = aggregator.get_evidence("13800000000")["top_similar_contents"][0]

    assert profile["unique_content"] == 2
    assert profile["similar_content_clusters"] == 1
    assert profile["similar_dup_ratio"] == 0.5
    assert top_cluster["count"] == 2
    assert top_cluster["variant_count"] == 2
