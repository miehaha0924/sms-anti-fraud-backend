from __future__ import annotations

from app.models import CallerResult


PUBLIC_PROFILE_FIELDS = (
    "sms_total",
    "unique_content",
    "dup_ratio",
    "top_content_ratio",
    "similar_content_clusters",
    "similar_dup_ratio",
    "top_similar_content_ratio",
    "spam_count",
    "normal_count",
    "uncertain_count",
    "spam_ratio",
    "callee_count",
    "unique_callee_ratio",
    "category_dist",
    "keyword_sms_dist",
    "risk_keyword_sms_count",
    "risk_keyword_sms_ratio",
    "has_url",
    "obfuscated_url_count",
    "obfuscated_url_ratio",
    "url_blacklist_count",
    "has_phone_in_content",
    "blacklist_hits",
    "sms_count_5m_max",
    "sms_count_1h_max",
    "max_url_or_domain_sms_count",
    "max_url_or_domain_caller_count",
    "callee_geo_coverage",
    "callee_geo_sample",
    "callee_province_count",
    "callee_city_count",
    "top_callee_province",
    "top_callee_province_ratio",
    "top_callee_city",
    "top_callee_city_ratio",
    "callee_city_entropy_norm",
    "callee_prefix_count",
    "top_callee_prefix_ratio",
    "callee_mvno_ratio",
    "caller_province",
    "caller_city",
    "caller_carrier",
    "caller_number_type",
    "caller_is_mvno",
    "same_city_ratio",
    "same_province_ratio",
    "geo_locality_level",
    "callee_geo_dist",
)


def _reason_codes(row: CallerResult, risk_cap_applied: bool) -> list[str]:
    codes = [f"{(row.risk_level or 'medium').upper()}_RISK"]
    if risk_cap_applied:
        codes.append("BELOW_FINAL_HIGH_RISK_THRESHOLD")
    profile = row.profile or {}
    if profile.get("blacklist_hits"):
        codes.append("BLACKLIST_HIT")
    if profile.get("risk_keyword_sms_count"):
        codes.append("RISK_KEYWORD_STATISTICS")
    if profile.get("obfuscated_url_count"):
        codes.append("OBFUSCATED_URL_STATISTICS")
    return codes


def build_external_evidence(
    row: CallerResult,
    *,
    intermediate_threshold: int,
    final_high_risk_threshold: int,
) -> dict:
    """Project existing caller results into a content-free allowlisted payload.

    This function intentionally does not read SMS records or run any detector.
    """

    profile = row.profile or {}
    internal = row.evidence or {}
    detail = internal.get("rule_or_llm_detail") or {}
    risk_cap_applied = bool(detail.get("risk_cap_applied"))
    top_contents = internal.get("top_contents") or []
    top_similar = internal.get("top_similar_contents") or []
    keyword_summary = internal.get("keyword_summary") or {}
    entity_summary = internal.get("entity_summary") or {}

    return {
        "schema_version": "1.0",
        "judgment": {
            "risk_level": row.risk_level or "medium",
            "category": row.category,
            "confidence": row.confidence,
            "method": row.method,
            "reason_codes": _reason_codes(row, risk_cap_applied),
        },
        "thresholds": {
            "intermediate_sms_threshold": intermediate_threshold,
            "final_high_risk_sms_threshold": final_high_risk_threshold,
            "judged_sms_total": row.judged_sms_total or profile.get("sms_total", 0),
            "meets_intermediate_threshold": profile.get("sms_total", 0) >= intermediate_threshold,
            "meets_final_high_risk_threshold": profile.get("sms_total", 0) >= final_high_risk_threshold,
            "risk_cap_applied": risk_cap_applied,
        },
        "statistics": {key: profile.get(key) for key in PUBLIC_PROFILE_FIELDS},
        "content_statistics": {
            "top_content_occurrences": [
                {"count": item.get("count", 0), "label": item.get("label")}
                for item in top_contents
            ],
            "top_similar_clusters": [
                {
                    "count": item.get("count", 0),
                    "variant_count": item.get("variant_count", 0),
                    "label": item.get("label"),
                }
                for item in top_similar
            ],
        },
        "rule_statistics": {
            "keyword_category_rule_counts": {
                category: len(matches) for category, matches in keyword_summary.items()
            },
        },
        "entity_statistics": {
            "url_count": len(entity_summary.get("urls") or []),
            "url_or_domain_host_count": len(entity_summary.get("url_or_domain_hosts") or []),
            "phone_in_content_count": len(entity_summary.get("phones_in_content") or []),
            "blacklist_entity_count": len(entity_summary.get("blacklist_hits") or []),
            "url_obfuscation_type_counts": dict(entity_summary.get("url_obfuscation_types") or {}),
            "url_or_domain_sharing_item_count": len(internal.get("url_or_domain_sharing") or []),
        },
        "callee_statistics": {
            "total": (internal.get("callee_summary") or {}).get("total"),
            "geo_available": bool((internal.get("geo_summary") or {}).get("available")),
            "geo_locality_level": profile.get("geo_locality_level"),
            "callee_province_count": profile.get("callee_province_count"),
            "callee_city_count": profile.get("callee_city_count"),
            "top_callee_city": profile.get("top_callee_city"),
            "top_callee_city_ratio": profile.get("top_callee_city_ratio"),
            "callee_city_entropy_norm": profile.get("callee_city_entropy_norm"),
            "same_city_ratio": profile.get("same_city_ratio"),
            "same_province_ratio": profile.get("same_province_ratio"),
        },
    }
