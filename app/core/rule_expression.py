"""关键词规则的多词表达式格式：解析、格式校验与匹配执行。

格式约定（AND-OR 两层结构）::

    expression := segment ("&" segment)*
    segment    := "(" word ("|" word)* ")" | word
    word       := 不包含 & | ( ) 的非空文本（首尾空白会被去除）

示例：
    "(出具|各类|便宜|真)&(点率|増値|税|稅|票|瞟|嘌|piao)"
    -> (("出具", "各类", "便宜", "真"), ("点率", "増値", "税", "稅", "票", "瞟", "嘌", "piao"))

单个词（不含 & / |）视为退化的单分组单词表达式，因此历史上直接存字面关键词的规则
无需改写即可通过校验，实现"关键字规则全部扩展为多词规则字段"而不破坏既有数据。

格式校验被拆成独立函数 `validate_expression` / `validate_groups`，供规则加载
（KeywordMatcher）、候选规则模拟（RuleSimulator）、日终 LLM 候选规则生成
（RuleCandidateGenerator）等多处复用，避免校验逻辑散落各处。
"""

from __future__ import annotations

from typing import Sequence

_FORBIDDEN_CHARS = frozenset("&|()")
MAX_EXPRESSION_LENGTH = 500
MAX_GROUPS = 6
MAX_ALTERNATIVES_PER_GROUP = 32
MAX_WORD_LENGTH = 32

ExpressionGroups = tuple[tuple[str, ...], ...]


class RuleExpressionError(ValueError):
    """关键词规则表达式格式不合法。"""


def _validate_word(word: str, *, context: str) -> None:
    if not word:
        raise RuleExpressionError(f"分组内存在空词: {context!r}")
    if len(word) > MAX_WORD_LENGTH:
        raise RuleExpressionError(f"词语长度超过上限 {MAX_WORD_LENGTH}: {word!r}")
    if any(ch in _FORBIDDEN_CHARS for ch in word):
        raise RuleExpressionError(f"词语中包含非法字符 '&|()': {word!r}")


def _validate_groups(groups: ExpressionGroups) -> None:
    if not groups:
        raise RuleExpressionError("表达式不能为空分组列表")
    if len(groups) > MAX_GROUPS:
        raise RuleExpressionError(f"AND 分组数超过上限 {MAX_GROUPS}: 实际 {len(groups)}")
    for group in groups:
        if not group:
            raise RuleExpressionError("分组不能为空")
        if len(group) > MAX_ALTERNATIVES_PER_GROUP:
            raise RuleExpressionError(f"分组内 OR 词数超过上限 {MAX_ALTERNATIVES_PER_GROUP}: 实际 {len(group)}")
        for word in group:
            _validate_word(word, context="|".join(group))


def parse_expression(expression: str | None) -> ExpressionGroups:
    """将表达式字符串解析为 AND 分组的 OR 词组元组。

    校验失败时抛出 `RuleExpressionError`，不会返回部分结果。
    """
    if expression is None:
        raise RuleExpressionError("表达式不能为空")
    text = expression.strip()
    if not text:
        raise RuleExpressionError("表达式不能为空")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise RuleExpressionError(f"表达式长度超过上限 {MAX_EXPRESSION_LENGTH}: 实际 {len(text)}")

    raw_segments = text.split("&")
    groups: list[tuple[str, ...]] = []
    for raw_segment in raw_segments:
        segment = raw_segment.strip()
        if not segment:
            raise RuleExpressionError(f"表达式存在空分组: {expression!r}")

        has_open = segment.startswith("(")
        has_close = segment.endswith(")")
        if has_open or has_close:
            if not (has_open and has_close):
                raise RuleExpressionError(f"括号不匹配: {segment!r}")
            inner = segment[1:-1]
            if "(" in inner or ")" in inner:
                raise RuleExpressionError(f"不支持嵌套或多余括号: {segment!r}")
            words = tuple(word.strip() for word in inner.split("|"))
        else:
            if "|" in segment:
                raise RuleExpressionError(f"OR 词组必须用括号包裹: {segment!r}")
            words = (segment,)

        groups.append(words)

    result = tuple(groups)
    _validate_groups(result)
    return result


def validate_expression(expression: str | None) -> ExpressionGroups:
    """独立的格式校验入口：合法则返回解析后的分组，非法则抛出 RuleExpressionError。

    加载关键词规则、模拟候选规则、日终 LLM 生成候选规则时都应调用本函数，
    而不是各自实现一套解析/校验逻辑。
    """
    return parse_expression(expression)


def validate_groups(groups: Sequence[Sequence[str]]) -> ExpressionGroups:
    """校验已拆分好的分组结构（如组合规则的词表），复用与表达式字符串相同的规则。"""
    normalized = tuple(tuple(group) for group in groups)
    _validate_groups(normalized)
    return normalized


def is_valid_expression(expression: str | None) -> bool:
    try:
        parse_expression(expression)
    except RuleExpressionError:
        return False
    return True


def match_expression(groups: ExpressionGroups, content: str | None) -> bool:
    """AND-OR 执行：每个分组内任一词命中即可，所有分组都需命中才算整条表达式命中。"""
    if not content or not groups:
        return False
    compact = "".join(content.lower().split())
    return all(any(word.lower() in compact for word in group) for group in groups)


def format_expression(groups: Sequence[Sequence[str]]) -> str:
    """将分组结构还原为标准表达式字符串，主要用于展示/日志/候选规则修复提示。"""
    segments = []
    for group in groups:
        if len(group) == 1:
            segments.append(group[0])
        else:
            segments.append("(" + "|".join(group) + ")")
    return "&".join(segments)
