import pytest

from app.core.rule_expression import (
    RuleExpressionError,
    format_expression,
    is_valid_expression,
    match_expression,
    parse_expression,
    validate_expression,
    validate_groups,
)


def test_parse_expression_supports_and_or_groups_from_real_examples():
    groups = parse_expression("(出具|各类|便宜|真)&(点率|增値|税|稅|票|瞟|嘌|piao)")
    assert groups == (
        ("出具", "各类", "便宜", "真"),
        ("点率", "增値", "税", "稅", "票", "瞟", "嘌", "piao"),
    )


def test_parse_expression_supports_bare_literal_for_backward_compatibility():
    assert parse_expression("裸聊") == (("裸聊",),)
    assert parse_expression("  本金结清  ") == (("本金结清",),)


def test_parse_expression_supports_single_word_groups_mixed_with_or_groups():
    groups = parse_expression("(看房|抢定)&产权&(联系|房租)")
    assert groups == (("看房", "抢定"), ("产权",), ("联系", "房租"))


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "   ",
        "(A|B)&",
        "&(A|B)",
        "(A|B)&&(C|D)",
        "(A|B)(C|D)",
        "(A||B)",
        "(A|)",
        "()",
        "(A|B",
        "A|B",
        "((A|B)&(C|D)",
        "(A|B)&(C|D))",
    ],
)
def test_invalid_expressions_are_rejected(expression):
    with pytest.raises(RuleExpressionError):
        parse_expression(expression)
    assert is_valid_expression(expression) is False


def test_validate_expression_is_reusable_standalone_entrypoint():
    groups = validate_expression("(出具|各类)&(税|票)")
    assert len(groups) == 2
    assert is_valid_expression("(出具|各类)&(税|票)") is True


def test_validate_groups_checks_pre_split_word_lists_like_combo_rule():
    assert validate_groups([["本金"], ["结清"]]) == (("本金",), ("结清",))
    with pytest.raises(RuleExpressionError):
        validate_groups([["本金"], []])
    with pytest.raises(RuleExpressionError):
        validate_groups([["本金"], ["含&非法字符"]])


def test_match_expression_requires_all_groups_and_any_alternative():
    groups = parse_expression("(出具|各类|便宜|真)&(点率|增値|税|稅|票|瞟|嘌|piao)")
    assert match_expression(groups, "我司常年出具各类增値税发票") is True
    assert match_expression(groups, "我司常年代开增値税发票") is False  # 缺少第一组
    assert match_expression(groups, "我司出具各类合同") is False  # 缺少第二组
    assert match_expression(groups, "") is False


def test_match_expression_is_case_insensitive_and_whitespace_tolerant():
    groups = parse_expression("(PIAO|票)&查驗")
    assert match_expression(groups, "专用 piao 可 查驗") is True
    assert match_expression(groups, "专用 PIAO 可查验") is False  # "查验" 与 "查驗" 非同一个字


def test_format_expression_round_trips_parsed_groups():
    original = "(出具|各类)&税&(票|piao)"
    groups = parse_expression(original)
    assert format_expression(groups) == original
