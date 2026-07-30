from __future__ import annotations

from dataclasses import dataclass

from app.schemas import EvidenceCard
from config.settings import CallerRuleConfig, SMSRuleConfig

NORMAL_CATEGORIES = {"正常信息", "通知", "正常"}
RISK_CATEGORIES = {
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
}
LINK_OR_PHONE_HARD_CATEGORIES = {
    "赌博博彩",
    "非法服务与违禁品",
    "诱导加好友/引流",
    "仿冒身份",
    "利益诱导",
    "情感交友诱导",
}
SAFETY_CONTEXT_CATEGORIES = {"仿冒身份", "利益诱导", "诱导加好友/引流", "正常信息", "通知", "诈骗"}

FIXED_RULE_NAMES = frozenset({
    "sms_caller_blacklist",
    "sms_safety_context",
    "sms_risk_contact",
    "sms_risk_repeat",
    "sms_domain_blacklist",
    "sms_url_blacklist",
    "sms_phone_blacklist",
    "sms_repeat_score",
    "sms_url_score",
    "sms_url_obfuscation",
    "sms_normal_keyword",
    "caller_blacklist",
    "caller_normal_notification",
    "caller_risk_callee_spread",
    "caller_risk_repeat",
    "caller_volume",
    "caller_duplication",
    "caller_few_templates",
    "caller_spam_ratio",
    "caller_peak",
    "caller_shared_url",
    "caller_geo_dispersion",
    "caller_geo_prefix_sweep",
    "caller_geo_cross_region",
    "caller_geo_mvno",
    "caller_geo_locality",
})


@dataclass(slots=True)
class RuleResult:
    label: str
    category: str
    confidence: float
    reason: str
    score: float = 0.0


class RuleEngine:
    def __init__(
        self,
        sms_cfg: SMSRuleConfig,
        caller_cfg: CallerRuleConfig,
        enabled_fixed_rules: frozenset[str] | None = None,
    ):
        if enabled_fixed_rules is not None:
            unknown = enabled_fixed_rules - FIXED_RULE_NAMES
            if unknown:
                raise ValueError(f"未知固定规则: {sorted(unknown)}")
        self._sms = sms_cfg
        self._caller = caller_cfg
        self.enabled_fixed_rules = enabled_fixed_rules

    def _enabled(self, name: str) -> bool:
        return self.enabled_fixed_rules is None or name in self.enabled_fixed_rules

    # ── 单条短信规则评分 ─────────────────────────────

    def judge_sms(self, evidence: EvidenceCard) -> RuleResult:
        cfg = self._sms

        if not evidence.content_normalized:
            return RuleResult("uncertain", "正常信息", 0.3, "无短信内容", 0.0)

        if self._enabled("sms_caller_blacklist") and evidence.caller_in_blacklist:
            return RuleResult("spam", evidence.keyword_category or "诱导加好友/引流", 1.0, "主叫在黑名单", cfg.spam_threshold)

        # 反诈安全提示：含安全标记 + 仅命中风险提醒/正常信息类 → 判正常
        if self._enabled("sms_safety_context") and cfg.safety_markers and any(m in evidence.content_normalized for m in cfg.safety_markers):
            if set(evidence.keyword_hits).issubset(SAFETY_CONTEXT_CATEGORIES):
                return RuleResult("normal", "正常信息", 0.9, "反诈安全提示，风险词位于警示语境", 0.0)

        similar_repeat_count = evidence.same_content_count + evidence.similar_content_count
        if self._enabled("sms_risk_contact") and evidence.keyword_category in LINK_OR_PHONE_HARD_CATEGORIES and (evidence.has_url or evidence.has_phone):
            return RuleResult("spam", evidence.keyword_category, 1.0, "风险关键词且包含引流链接或号码", cfg.spam_threshold)
        if self._enabled("sms_risk_repeat") and evidence.keyword_category in RISK_CATEGORIES and similar_repeat_count >= cfg.repeat_high_threshold:
            return RuleResult(
                "spam",
                evidence.keyword_category,
                1.0,
                f"风险关键词且当日相似内容出现{similar_repeat_count}次",
                cfg.spam_threshold,
            )

        score = evidence.keyword_score
        reasons: list[str] = []

        if self._enabled("sms_domain_blacklist") and evidence.domain_in_blacklist:
            score += cfg.domain_blacklist_score
            reasons.append("域名在黑名单")
        if self._enabled("sms_url_blacklist") and evidence.url_in_blacklist:
            score += cfg.url_blacklist_score
            reasons.append("URL在黑名单")
        if self._enabled("sms_phone_blacklist") and evidence.phone_in_blacklist:
            score += cfg.phone_blacklist_score
            reasons.append("内容号码在黑名单")
        if evidence.keyword_category:
            reasons.append(f"{evidence.keyword_category}关键词")

        if self._enabled("sms_repeat_score") and similar_repeat_count >= cfg.repeat_high_threshold:
            score += cfg.repeat_high_score
            reasons.append(f"当日相似内容重复{similar_repeat_count}次")
        elif self._enabled("sms_repeat_score") and similar_repeat_count >= cfg.repeat_low_threshold:
            score += cfg.repeat_low_score

        if self._enabled("sms_url_score") and evidence.has_url and evidence.domain_list:
            score += cfg.url_score
            reasons.append("含链接")
        if self._enabled("sms_url_obfuscation") and evidence.url_is_obfuscated:
            score += cfg.url_obfuscation_score
            reasons.append(f"URL伪装({evidence.url_obfuscation_type})")

        # 纯正常信息类（仅命中正常关键词，无风险类关键词）→ 判正常
        if self._enabled("sms_normal_keyword") and evidence.keyword_hits and set(evidence.keyword_hits).issubset(NORMAL_CATEGORIES):
            return RuleResult("normal", "正常信息", 0.9, "事务或服务通知，未命中风险组合", score)

        category = evidence.keyword_category or "正常信息"
        ceiling = cfg.score_ceiling

        # 单条规则宽松判定：spam_threshold=4.0，宁可放过交给号码级 / LLM
        if score >= cfg.spam_threshold:
            return RuleResult("spam", category, min(score / ceiling, 1.0), "；".join(reasons), score)
        if score >= cfg.uncertain_threshold:
            return RuleResult("uncertain", category, min(score / ceiling, 0.75), "；".join(reasons) or "弱风险信号", score)
        return RuleResult("normal", "正常信息", max(0.6, 1 - score / ceiling), "未触发高风险规则", score)

    # ── 号码级规则评分 ───────────────────────────────

    def judge_caller(self, profile: dict) -> RuleResult:
        cfg = self._caller
        total = profile.get("sms_total", 0)

        if self._enabled("caller_blacklist") and profile.get("blacklist_hits"):
            return RuleResult("spam_sender", profile.get("dominant_category") or "诱导加好友/引流", 1.0, "号码或关联实体命中黑名单", cfg.spam_threshold)

        # 高频正常信息类号码豁免
        if (self._enabled("caller_normal_notification")
                and profile.get("dominant_category") in NORMAL_CATEGORIES
                and profile.get("spam_ratio", 0) < cfg.notification_spam_ratio_max
                and not profile.get("blacklist_hits")):
            return RuleResult("normal_sender", "正常信息", 0.9, "高频事务通知但无垃圾内容或黑名单信号", 0.0)

        risk_keyword_ratio = profile.get("risk_keyword_sms_ratio", 0)
        similar_dup = profile.get("similar_dup_ratio", 0)
        callee_count = profile.get("callee_count")
        unique_callee_ratio = profile.get("unique_callee_ratio")
        if (self._enabled("caller_risk_callee_spread")
                and callee_count is not None
                and unique_callee_ratio is not None
                and callee_count >= cfg.unique_content_min_total
                and unique_callee_ratio >= cfg.dup_ratio_high
                and risk_keyword_ratio > 0):
            return RuleResult(
                "spam_sender",
                profile.get("dominant_category") or "诱导加好友/引流",
                1.0,
                f"风险关键词且向{callee_count}个不同被叫批量发送",
                cfg.spam_threshold,
            )

        if (self._enabled("caller_risk_repeat")
                and total >= cfg.unique_content_min_total
                and risk_keyword_ratio >= cfg.spam_ratio_low
                and similar_dup >= cfg.dup_ratio_high):
            return RuleResult(
                "spam_sender",
                profile.get("dominant_category") or "诱导加好友/引流",
                1.0,
                f"风险关键词短信占比{risk_keyword_ratio:.0%}且相似重复率{similar_dup:.0%}",
                cfg.spam_threshold,
            )

        score = 0.0
        reasons: list[str] = []

        if self._enabled("caller_volume") and total >= cfg.volume_high_threshold:
            score += cfg.volume_high_score
            reasons.append(f"发送{total}条")
        elif self._enabled("caller_volume") and total >= cfg.volume_low_threshold:
            score += cfg.volume_low_score

        exact_dup = profile.get("dup_ratio", 0)
        dup = max(exact_dup, similar_dup)
        if self._enabled("caller_duplication") and dup >= cfg.dup_ratio_high:
            score += cfg.dup_ratio_high_score
            reasons.append(f"{'相似' if similar_dup > exact_dup else '精确'}重复率{dup:.0%}")
        elif self._enabled("caller_duplication") and dup >= cfg.dup_ratio_low:
            score += cfg.dup_ratio_low_score

        effective_unique = min(profile.get("unique_content", 0), profile.get("similar_content_clusters", total))
        if self._enabled("caller_few_templates") and effective_unique <= cfg.unique_content_max and total >= cfg.unique_content_min_total:
            score += cfg.unique_content_score
            reasons.append("相似内容簇极少")

        sr = profile.get("spam_ratio", 0)
        if self._enabled("caller_spam_ratio") and sr >= cfg.spam_ratio_high:
            score += cfg.spam_ratio_high_score
            reasons.append(f"垃圾占比{sr:.0%}")
        elif self._enabled("caller_spam_ratio") and sr >= cfg.spam_ratio_low:
            score += cfg.spam_ratio_low_score

        peak = profile.get("sms_count_5m_max") or 0
        if self._enabled("caller_peak") and peak >= cfg.peak_5m_threshold:
            score += cfg.peak_5m_score
            reasons.append(f"5分钟峰值{peak}")

        shared_callers = profile.get("max_url_or_domain_caller_count", 0)
        if self._enabled("caller_shared_url") and shared_callers >= cfg.shared_url_caller_threshold:
            score += cfg.shared_url_score
            reasons.append(f"同一URL/域名被{shared_callers}个主叫共享")

        coverage = profile.get("callee_geo_coverage")
        geo_sample = profile.get("callee_geo_sample")
        geo_usable = (
            coverage is not None
            and geo_sample is not None
            and coverage >= cfg.geo_min_coverage
            and geo_sample >= cfg.geo_min_sample
        )
        if geo_usable:
            province_count = profile.get("callee_province_count") or 0
            city_entropy = profile.get("callee_city_entropy_norm") or 0.0
            if (
                self._enabled("caller_geo_dispersion")
                and province_count >= cfg.geo_province_spread_threshold
                and city_entropy >= cfg.geo_city_entropy_threshold
                and total >= cfg.unique_content_min_total
                and profile.get("caller_number_type") == "mobile"
            ):
                score += cfg.geo_dispersion_score
                reasons.append(f"普通手机号触达{province_count}省且城市分散度{city_entropy}")

            top_prefix_ratio = profile.get("top_callee_prefix_ratio") or 0.0
            if (
                self._enabled("caller_geo_prefix_sweep")
                and top_prefix_ratio >= cfg.geo_prefix_sweep_ratio
                and geo_sample >= cfg.geo_prefix_sweep_min_sample
            ):
                score += cfg.geo_prefix_sweep_score
                reasons.append(f"被叫最大号段占比{top_prefix_ratio:.0%}")

            same_province_ratio = profile.get("same_province_ratio")
            if (
                self._enabled("caller_geo_cross_region")
                and same_province_ratio is not None
                and same_province_ratio <= cfg.geo_cross_region_max_same_province
                and total >= cfg.unique_content_min_total
            ):
                score += cfg.geo_cross_region_score
                reasons.append(f"同省被叫占比仅{same_province_ratio:.0%}")

            if self._enabled("caller_geo_mvno") and profile.get("caller_is_mvno") and total >= cfg.unique_content_min_total:
                score += cfg.geo_mvno_score
                reasons.append("主叫为虚商号段")

            top_city_ratio = profile.get("top_callee_city_ratio") or 0.0
            if (
                self._enabled("caller_geo_locality")
                and top_city_ratio >= cfg.geo_locality_city_ratio
                and coverage >= cfg.geo_locality_min_coverage
                and profile.get("risk_keyword_sms_ratio", 0) == 0
                and not profile.get("blacklist_hits")
            ):
                score = max(0.0, score - cfg.geo_locality_relief)
                reasons.append(f"被叫高度集中于{profile.get('top_callee_city')}({top_city_ratio:.0%})")

        category = profile.get("dominant_category") or "正常信息"
        ceiling = cfg.score_ceiling

        if score >= cfg.spam_threshold:
            return RuleResult("spam_sender", category, min(score / ceiling, 1.0), "；".join(reasons), score)
        if score >= cfg.uncertain_threshold:
            return RuleResult("uncertain", category, min(score / ceiling, 0.75), "；".join(reasons), score)
        return RuleResult("normal_sender", "正常信息", max(0.6, 1 - score / ceiling), "行为未达到风险阈值", score)
