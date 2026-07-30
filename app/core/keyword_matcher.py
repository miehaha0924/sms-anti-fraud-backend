from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from app.core.rule_expression import (
    ExpressionGroups,
    RuleExpressionError,
    match_expression,
    validate_expression,
    validate_groups,
)

logger = logging.getLogger(__name__)

NORMAL_CATEGORIES = {"正常信息", "通知", "正常"}
CATEGORY_ALIASES = {
    "催收": "骚扰催收",
    "营销": "广告营销",
    "骚扰": "诱导加好友/引流",
    "诈骗": "利益诱导",
    "通知": "正常信息",
    "正常": "正常信息",
}


def _normalize_category(category: str) -> str:
    return CATEGORY_ALIASES.get(category, category)


@dataclass(frozen=True, slots=True)
class KeywordSpec:
    """关键词规则。`keyword` 既可以是单个字面词（历史数据），也可以是多词表达式，
    例如 "(出具|各类|便宜|真)&(点率|増値|税|稅|票|瞟|嘌|piao)"。`is_regex=True` 时
    `keyword` 视为独立的正则表达式，不走表达式语法解析。"""

    category: str
    keyword: str
    weight: float = 1.0
    is_regex: bool = False


@dataclass(frozen=True, slots=True)
class ComboSpec:
    category: str
    keywords: tuple[str, ...]
    bonus_weight: float = 1.5


@dataclass(slots=True)
class KeywordMatch:
    hits: dict[str, list[str]]
    score: float
    category: str | None


@dataclass(frozen=True, slots=True)
class _CompiledKeyword:
    category: str
    label: str
    weight: float
    is_regex: bool
    pattern: re.Pattern | None = None
    groups: ExpressionGroups | None = None


@dataclass(frozen=True, slots=True)
class _CompiledCombo:
    category: str
    words: tuple[str, ...]
    bonus_weight: float
    groups: ExpressionGroups


class KeywordMatcher:
    def __init__(self, keywords: list[KeywordSpec], combos: list[ComboSpec]):
        keyword_map: dict[tuple[str, str, bool], KeywordSpec] = {}
        for rule in keywords:
            category = _normalize_category(rule.category)
            key = (category, rule.keyword, rule.is_regex)
            current = keyword_map.get(key)
            if current is None or rule.weight > current.weight:
                keyword_map[key] = KeywordSpec(category, rule.keyword, rule.weight, rule.is_regex)

        combo_map: dict[tuple[str, tuple[str, ...]], ComboSpec] = {}
        for combo in combos:
            category = _normalize_category(combo.category)
            key = (category, combo.keywords)
            current = combo_map.get(key)
            if current is None or combo.bonus_weight > current.bonus_weight:
                combo_map[key] = ComboSpec(category, combo.keywords, combo.bonus_weight)

        self.keywords = list(keyword_map.values())
        self.combos = list(combo_map.values())
        self._compiled_keywords = self._compile_keywords(self.keywords)
        self._compiled_combos = self._compile_combos(self.combos)

    @staticmethod
    def _compile_keywords(keywords: list[KeywordSpec]) -> list[_CompiledKeyword]:
        compiled: list[_CompiledKeyword] = []
        for rule in keywords:
            if rule.is_regex:
                try:
                    pattern = re.compile(rule.keyword)
                except re.error as exc:
                    logger.warning(
                        "加载时校验失败，跳过非法正则关键词规则 category=%s keyword=%r: %s",
                        rule.category, rule.keyword, exc,
                    )
                    continue
                compiled.append(_CompiledKeyword(rule.category, rule.keyword, rule.weight, True, pattern=pattern))
            else:
                try:
                    groups = validate_expression(rule.keyword)
                except RuleExpressionError as exc:
                    logger.warning(
                        "加载时校验失败，跳过非法关键词表达式 category=%s keyword=%r: %s",
                        rule.category, rule.keyword, exc,
                    )
                    continue
                compiled.append(_CompiledKeyword(rule.category, rule.keyword, rule.weight, False, groups=groups))
        return compiled

    @staticmethod
    def _compile_combos(combos: list[ComboSpec]) -> list[_CompiledCombo]:
        compiled: list[_CompiledCombo] = []
        for combo in combos:
            groups = tuple((word,) for word in combo.keywords)
            try:
                validate_groups(groups)
            except RuleExpressionError as exc:
                logger.warning(
                    "加载时校验失败，跳过非法组合规则 category=%s keywords=%r: %s",
                    combo.category, combo.keywords, exc,
                )
                continue
            compiled.append(_CompiledCombo(combo.category, combo.keywords, combo.bonus_weight, groups))
        return compiled

    def match(self, content: str | None) -> KeywordMatch:
        if not content:
            return KeywordMatch({}, 0.0, None)
        hits: dict[str, list[str]] = {}
        category_scores: dict[str, float] = {}
        for rule in self._compiled_keywords:
            found = bool(rule.pattern.search(content)) if rule.is_regex else match_expression(rule.groups, content)
            if found:
                hits.setdefault(rule.category, []).append(rule.label)
                category_scores[rule.category] = category_scores.get(rule.category, 0.0) + rule.weight
        for combo in self._compiled_combos:
            if match_expression(combo.groups, content):
                category_scores[combo.category] = category_scores.get(combo.category, 0.0) + combo.bonus_weight
                hits.setdefault(combo.category, []).extend(
                    word for word in combo.words if word not in hits.get(combo.category, [])
                )
        positive = {key: value for key, value in category_scores.items() if key not in NORMAL_CATEGORIES and value > 0}
        category = max(positive, key=positive.get) if positive else ("正常信息" if set(hits).issubset(NORMAL_CATEGORIES) and hits else None)
        return KeywordMatch(hits, sum(positive.values()), category)
