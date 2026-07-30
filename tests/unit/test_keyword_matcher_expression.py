import logging

from app.core.keyword_matcher import ComboSpec, KeywordMatcher, KeywordSpec


def test_multi_word_expression_rule_matches_and_scores_like_a_normal_keyword():
    matcher = KeywordMatcher(
        [KeywordSpec("非法服务与违禁品", "(出具|各类|便宜|真)&(点率|增値|税|稅|票|瞟|嘌|piao)", weight=3.5)],
        [],
    )
    hit = matcher.match("我司常年出具各类增値税发票，量大从优")
    miss = matcher.match("我司常年代办各类证件")

    assert hit.category == "非法服务与违禁品"
    assert hit.score == 3.5
    assert hit.hits == {"非法服务与违禁品": ["(出具|各类|便宜|真)&(点率|增値|税|稅|票|瞟|嘌|piao)"]}
    assert miss.category is None
    assert miss.score == 0.0


def test_bare_literal_keyword_rule_still_behaves_exactly_like_before():
    matcher = KeywordMatcher([KeywordSpec("骚扰催收", "本金结清", weight=2.5)], [])
    assert matcher.match("请尽快处理本金结清事宜").category == "骚扰催收"
    assert matcher.match("与本无关的内容").score == 0.0


def test_invalid_expression_rule_is_skipped_at_load_time_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="app.core.keyword_matcher"):
        matcher = KeywordMatcher(
            [
                KeywordSpec("骚扰催收", "(本金|欠款", weight=2.0),  # 括号未闭合，非法
                KeywordSpec("骚扰催收", "结清", weight=2.0),  # 合法
            ],
            [],
        )

    assert any("跳过非法关键词表达式" in message for message in caplog.messages)
    result = matcher.match("本金结清")
    assert result.category == "骚扰催收"
    assert result.score == 2.0  # 只有"结清"命中，非法规则未参与匹配
    assert result.hits == {"骚扰催收": ["结清"]}


def test_invalid_regex_rule_is_skipped_at_load_time_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="app.core.keyword_matcher"):
        matcher = KeywordMatcher(
            [KeywordSpec("骚扰催收", "(未闭合[", weight=2.0, is_regex=True)],
            [],
        )
    assert any("跳过非法正则关键词规则" in message for message in caplog.messages)
    assert matcher.match("任何内容").category is None


def test_empty_combo_keywords_are_skipped_at_load_time_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="app.core.keyword_matcher"):
        matcher = KeywordMatcher([], [ComboSpec("骚扰催收", (), bonus_weight=2.0)])
    assert any("跳过非法组合规则" in message for message in caplog.messages)
    assert matcher.match("本金结清").category is None


def test_combo_rule_still_requires_all_words_present():
    matcher = KeywordMatcher([], [ComboSpec("骚扰催收", ("本金", "结清"), bonus_weight=2.0)])
    assert matcher.match("本金分期方案").score == 0.0
    assert matcher.match("本金结清方案").score == 2.0
