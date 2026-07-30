from __future__ import annotations

from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.geo_resolver import GeoResolver
from app.core.keyword_matcher import ComboSpec, KeywordMatcher, KeywordSpec
from app.core.llm_client import LLMClient
from app.core.rule_engine import FIXED_RULE_NAMES, RuleEngine
from app.core.url_analyzer import analyze_url_or_domain
from app.models import Blacklist, ComboRule, KeywordRule
from app.services.caller_aggregator import CallerAggregator
from app.services.caller_judge import CallerLLMJudge, CallerRuleJudge
from app.services.content_cache import ContentCache
from app.services.evidence_builder import EvidenceCardBuilder, EvidenceOptions
from app.services.judging import CallerJudge, CallerRuleEvaluator, SMSJudge, SMSRuleEvaluator
from app.services.pipeline import Pipeline
from app.services.sms_judge import SMSLLMJudge, SMSRuleJudge
from config.settings import Settings, settings


VALID_MODES = {"rule_only", "caller_llm", "full_llm"}


def _blacklist_keys(item_type: str, item_value: str) -> set[tuple[str, str]]:
    if item_type == "url":
        analyzed = analyze_url_or_domain(item_value, is_url=True)
        return {("url", analyzed.normalized)}
    if item_type == "domain":
        analyzed = analyze_url_or_domain(item_value, is_url=False)
        return {("domain", analyzed.host or analyzed.normalized)}
    return {(item_type, item_value)}


def seed_specs() -> tuple[list[KeywordSpec], list[ComboSpec]]:
    path = Path(__file__).parents[2] / "config" / "seed" / "keywords_seed.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    keywords = [KeywordSpec(**item) for item in data["keywords"]]
    combos = [ComboSpec(item["category"], tuple(item["keywords"]), item["bonus_weight"]) for item in data["combos"]]
    return keywords, combos


async def build_pipeline(
    scene_mode: str,
    session: AsyncSession | None = None,
    llm_client: LLMClient | None = None,
    config: Settings = settings,
    *,
    evidence_options: EvidenceOptions | None = None,
    sms_judge: SMSJudge | None = None,
    caller_judge: CallerJudge | None = None,
    sms_rule_engine: SMSRuleEvaluator | None = None,
    caller_rule_engine: CallerRuleEvaluator | None = None,
    enabled_fixed_rules: frozenset[str] | None = None,
    keyword_rule_ids: frozenset[int] | None = None,
    combo_rule_ids: frozenset[int] | None = None,
) -> Pipeline:
    if scene_mode not in VALID_MODES:
        raise ValueError(f"无效模式: {scene_mode}")

    effective_config = Settings(
        database_url=config.database_url,
        scene_mode=scene_mode,
        sms_rule=config.sms_rule,
        caller_rule=config.caller_rule,
        llm=config.llm,
        prompts=config.prompts,
        intermediate_caller_judge_threshold=config.intermediate_caller_judge_threshold,
        final_caller_high_risk_threshold=config.final_caller_high_risk_threshold,
    )

    if enabled_fixed_rules is not None:
        unknown_fixed_rules = enabled_fixed_rules - FIXED_RULE_NAMES
        if unknown_fixed_rules:
            raise ValueError(f"未知固定规则: {sorted(unknown_fixed_rules)}")

    blacklist: set[tuple[str, str]] = set()
    if session is None:
        if keyword_rule_ids is not None or combo_rule_ids is not None:
            raise ValueError("按 ID 选择关键词规则需要数据库 session")
        keywords, combos = seed_specs()
    else:
        keyword_rows = (await session.scalars(select(KeywordRule).where(KeywordRule.enabled))).all()
        combo_rows = (await session.scalars(select(ComboRule).where(ComboRule.enabled))).all()
        blacklist_rows = (await session.scalars(select(Blacklist))).all()
        if keyword_rule_ids is not None:
            available_ids = {row.id for row in keyword_rows}
            missing_ids = keyword_rule_ids - available_ids
            if missing_ids:
                raise ValueError(f"关键词规则不存在或未启用: {sorted(missing_ids)}")
            keyword_rows = [row for row in keyword_rows if row.id in keyword_rule_ids]
        if combo_rule_ids is not None:
            available_combo_ids = {row.id for row in combo_rows}
            missing_combo_ids = combo_rule_ids - available_combo_ids
            if missing_combo_ids:
                raise ValueError(f"组合规则不存在或未启用: {sorted(missing_combo_ids)}")
            combo_rows = [row for row in combo_rows if row.id in combo_rule_ids]
        seed_keywords, seed_combos = seed_specs()
        if keyword_rule_ids is not None or keyword_rows:
            keywords = [KeywordSpec(row.category, row.keyword, row.weight, row.is_regex) for row in keyword_rows]
        else:
            keywords = seed_keywords
        if combo_rule_ids is not None or keyword_rows:
            combos = [ComboSpec(row.category, tuple(row.keywords), row.bonus_weight) for row in combo_rows]
        else:
            combos = seed_combos
        blacklist = {
            key
            for row in blacklist_rows
            for key in _blacklist_keys(row.item_type, row.item_value)
        }

    needs_llm = (
        (scene_mode == "full_llm" and sms_judge is None)
        or (scene_mode in {"caller_llm", "full_llm"} and caller_judge is None)
    )
    client = llm_client if needs_llm else None
    if needs_llm and client is None:
        client = LLMClient(effective_config.llm)

    engine = RuleEngine(
        effective_config.sms_rule,
        effective_config.caller_rule,
        enabled_fixed_rules=enabled_fixed_rules,
    )
    sms_rule_engine = sms_rule_engine or engine
    caller_rule_engine = caller_rule_engine or engine
    if sms_judge is None:
        sms_judge = (
            SMSLLMJudge(client, effective_config)
            if scene_mode == "full_llm"
            else SMSRuleJudge(sms_rule_engine)
        )
    if caller_judge is None:
        caller_judge = (
            CallerLLMJudge(client, effective_config)
            if scene_mode in {"caller_llm", "full_llm"}
            else CallerRuleJudge(caller_rule_engine)
        )

    content_cache = ContentCache()
    caller_aggregator = CallerAggregator()
    geo_resolver = GeoResolver() if (evidence_options is None or evidence_options.geo) else None
    evidence_builder = EvidenceCardBuilder(
        KeywordMatcher(keywords, combos),
        blacklist,
        content_cache,
        caller_aggregator,
        evidence_options,
        geo_resolver=geo_resolver,
    )

    return Pipeline(
        evidence_builder=evidence_builder,
        sms_judge=sms_judge,
        caller_judge=caller_judge,
        content_cache=content_cache,
        caller_aggregator=caller_aggregator,
        session=session,
        scene_mode=scene_mode,
        intermediate_threshold=effective_config.intermediate_caller_judge_threshold,
        final_high_risk_threshold=effective_config.final_caller_high_risk_threshold,
    )
