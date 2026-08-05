from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml
from dotenv import load_dotenv


load_dotenv()

_CONFIG_DIR = Path(__file__).parent


def _load_yaml(name: str) -> dict:
    path = _CONFIG_DIR / name
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _load_prompt(name: str) -> str:
    path = _CONFIG_DIR / "prompts" / name
    return path.read_text(encoding="utf-8").strip()


# ── 枚举约束 & 校验 ─────────────────────────────────

_rule_cfg = _load_yaml("rule_config.yaml")
_enums = _rule_cfg.get("enums", {})
_DEFAULT_CATEGORIES = [
    "色情低俗",
    "赌博博彩",
    "非法服务与违禁品",
    "广告营销",
    "诱导加好友/引流",
    "仿冒身份",
    "利益诱导",
    "情感交友诱导",
    "威胁恐吓",
    "骚扰催收",
    "辱骂攻击",
    "正常信息",
]
_CATEGORY_ALIASES = {
    "催收": "骚扰催收",
    "营销": "广告营销",
    "骚扰": "诱导加好友/引流",
    "诈骗": "利益诱导",
    "通知": "正常信息",
    "正常": "正常信息",
}

VALID_SMS_LABELS: frozenset[str] = frozenset(_enums.get("sms_labels", ["spam", "normal", "uncertain"]))
VALID_CALLER_LABELS: frozenset[str] = frozenset(_enums.get("caller_labels", ["spam_sender", "normal_sender", "uncertain"]))
VALID_CALLER_RISK_LEVELS: frozenset[str] = frozenset(
    _enums.get("caller_risk_levels", ["low", "medium", "high"])
)
VALID_CATEGORIES: frozenset[str] = frozenset(_enums.get("categories", _DEFAULT_CATEGORIES))


def sanitize_sms_label(raw: str) -> str:
    return raw if raw in VALID_SMS_LABELS else "uncertain"


def sanitize_caller_label(raw: str) -> str:
    return raw if raw in VALID_CALLER_LABELS else "uncertain"


def caller_risk_from_label(label: str) -> str:
    return {
        "normal_sender": "low",
        "uncertain": "medium",
        "spam_sender": "high",
    }.get(sanitize_caller_label(label), "medium")


def caller_label_from_risk(risk_level: str) -> str:
    return {
        "low": "normal_sender",
        "medium": "uncertain",
        "high": "spam_sender",
    }.get(risk_level, "uncertain")


def sanitize_caller_risk_level(raw: str) -> str:
    return raw if raw in VALID_CALLER_RISK_LEVELS else "medium"


def sanitize_category(raw: str) -> str:
    category = _CATEGORY_ALIASES.get(raw, raw)
    return category if category in VALID_CATEGORIES else "正常信息"


# ── 规则配置 ─────────────────────────────────────────

@dataclass(frozen=True)
class SMSRuleConfig:
    domain_blacklist_score: float = 3.0
    url_blacklist_score: float = 3.0
    phone_blacklist_score: float = 2.0
    url_score: float = 1.5
    url_obfuscation_score: float = 2.0
    repeat_high_threshold: int = 50
    repeat_high_score: float = 2.0
    repeat_low_threshold: int = 10
    repeat_low_score: float = 1.0
    spam_threshold: float = 4.0
    uncertain_threshold: float = 1.5
    score_ceiling: float = 6.0
    safety_markers: tuple[str, ...] = ()


@dataclass(frozen=True)
class CallerRuleConfig:
    volume_high_threshold: int = 100
    volume_high_score: float = 2.0
    volume_low_threshold: int = 30
    volume_low_score: float = 1.0
    dup_ratio_high: float = 0.9
    dup_ratio_high_score: float = 2.5
    dup_ratio_low: float = 0.7
    dup_ratio_low_score: float = 1.5
    unique_content_max: int = 3
    unique_content_min_total: int = 20
    unique_content_score: float = 2.0
    spam_ratio_high: float = 0.8
    spam_ratio_high_score: float = 2.0
    spam_ratio_low: float = 0.5
    spam_ratio_low_score: float = 1.0
    peak_5m_threshold: int = 10
    peak_5m_score: float = 3.0
    shared_url_caller_threshold: int = 2
    shared_url_score: float = 1.0
    notification_spam_ratio_max: float = 0.2
    spam_threshold: float = 4.0
    uncertain_threshold: float = 2.0
    score_ceiling: float = 6.0
    geo_min_coverage: float = 0.5
    geo_min_sample: int = 10
    geo_province_spread_threshold: int = 8
    geo_city_entropy_threshold: float = 0.6
    geo_dispersion_score: float = 1.5
    geo_prefix_sweep_ratio: float = 0.6
    geo_prefix_sweep_min_sample: int = 30
    geo_prefix_sweep_score: float = 1.5
    geo_cross_region_max_same_province: float = 0.2
    geo_cross_region_score: float = 0.5
    geo_mvno_score: float = 0.5
    geo_locality_city_ratio: float = 0.8
    geo_locality_min_coverage: float = 0.7
    geo_locality_relief: float = 1.5


def _build_sms_rule_config(raw: dict) -> SMSRuleConfig:
    section = raw.get("sms", {})
    markers = section.pop("safety_markers", [])
    return SMSRuleConfig(**section, safety_markers=tuple(markers)) if section else SMSRuleConfig(safety_markers=tuple(markers))


def _build_caller_rule_config(raw: dict) -> CallerRuleConfig:
    section = raw.get("caller", {})
    return CallerRuleConfig(**section) if section else CallerRuleConfig()


# ── LLM 配置 ─────────────────────────────────────────

@dataclass(frozen=True)
class LLMConfig:
    api_base: str = "http://120.245.159.46:10003/v1"
    api_key: str = ""
    model: str = "google/gemma-4-26B-A4B-it"
    timeout: float = 60
    concurrency: int = 30
    max_retries: int = 0
    temperature: float = 0
    sms_max_tokens: int = 2048
    caller_max_tokens: int = 2048
    sms_attempts: int = 2
    caller_attempts: int = 3
    fallback_attempts: int = 2
    sms_similar_top_n: int = 10
    sms_content_limit: int = 2000
    caller_top_n: int = 20
    caller_content_limit: int = 2000
    caller_geo_min_coverage: float = 0.5
    caller_geo_min_sample: int = 3
    system_prompt: str = ""
    rule_candidate_max_tokens: int = 512
    rule_candidate_attempts: int = 2
    rule_candidate_repair_attempts: int = 2
    rule_candidate_max_groups_per_day: int = 20


def _build_llm_config(raw: dict) -> LLMConfig:
    config = LLMConfig(**raw) if raw else LLMConfig()
    overrides: dict[str, object] = {}
    env_map = {
        "LLM_API_BASE": "api_base",
        "LLM_API_KEY": "api_key",
        "LLM_MODEL": "model",
        "LLM_TIMEOUT": ("timeout", float),
        "LLM_CONCURRENCY": ("concurrency", int),
        "LLM_MAX_RETRIES": ("max_retries", int),
        "LLM_TEMPERATURE": ("temperature", float),
    }
    for env_name, spec in env_map.items():
        if env_name not in os.environ:
            continue
        if isinstance(spec, tuple):
            field_name, caster = spec
            overrides[field_name] = caster(os.environ[env_name])
        else:
            overrides[spec] = os.environ[env_name]
    return replace(config, **overrides) if overrides else config


# ── Prompt 模板 ──────────────────────────────────────

@dataclass(frozen=True)
class PromptTemplates:
    sms_judge: str = ""
    sms_judge_fallback: str = ""
    caller_judge: str = ""
    rule_candidate: str = ""
    rule_candidate_repair: str = ""


def _build_prompts() -> PromptTemplates:
    return PromptTemplates(
        sms_judge=_load_prompt("sms_judge.txt"),
        sms_judge_fallback=_load_prompt("sms_judge_fallback.txt"),
        caller_judge=_load_prompt("caller_judge.txt"),
        rule_candidate=_load_prompt("rule_candidate.txt"),
        rule_candidate_repair=_load_prompt("rule_candidate_repair.txt"),
    )


# ── 全局 Settings 聚合 ──────────────────────────────

@dataclass(frozen=True)
class Settings:
    database_url: str = ""
    scene_mode: str = "caller_llm"
    data_inbox: str = "data"
    sms_rule: SMSRuleConfig = field(default_factory=SMSRuleConfig)
    caller_rule: CallerRuleConfig = field(default_factory=CallerRuleConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    prompts: PromptTemplates = field(default_factory=PromptTemplates)
    intermediate_caller_judge_threshold: int = 10
    final_caller_high_risk_threshold: int = 10
    cors_origins: list[str] = field(default_factory=lambda: ["http://localhost:5173", "http://localhost:5174"])


def load_settings() -> Settings:
    rule_raw = _load_yaml("rule_config.yaml")
    llm_raw = _load_yaml("llm_config.yaml")

    db_url = os.getenv(
        "DATABASE_URL",
        "mysql+aiomysql://sms_detect:sms_detect_dev@localhost:3306/sms_detect",
    )
    scene_mode = os.getenv("SCENE_MODE", "caller_llm")
    data_inbox = os.getenv("DATA_INBOX", "data")

    return Settings(
        database_url=db_url,
        scene_mode=scene_mode,
        data_inbox=data_inbox,
        sms_rule=_build_sms_rule_config(rule_raw),
        caller_rule=_build_caller_rule_config(rule_raw),
        llm=_build_llm_config(llm_raw),
        prompts=_build_prompts(),
        intermediate_caller_judge_threshold=int(os.getenv("INTERMEDIATE_CALLER_JUDGE_THRESHOLD", "10")),
        final_caller_high_risk_threshold=int(os.getenv("FINAL_CALLER_HIGH_RISK_THRESHOLD", "10")),
        cors_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:5174").split(","),
    )


settings = load_settings()
