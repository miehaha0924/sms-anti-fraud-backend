from __future__ import annotations

import math
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.core.hasher import SIMHASH_DISTANCE_THRESHOLD, hamming_distance, simhash
from app.schemas import ContentResult, EvidenceCard

NORMAL_CATEGORIES = {"正常信息", "通知", "正常"}


@dataclass
class CallerStats:
    sms_total: int = 0
    content_hashes: set[str] = field(default_factory=set)
    callees: set[str] = field(default_factory=set)
    content_counter: Counter = field(default_factory=Counter)
    content_text: dict[str, str] = field(default_factory=dict)
    content_labels: dict[str, str] = field(default_factory=dict)
    content_simhashes: dict[str, int] = field(default_factory=dict)
    spam_count: int = 0
    normal_count: int = 0
    uncertain_count: int = 0
    categories: Counter = field(default_factory=Counter)
    keyword_agg: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    keyword_sms_dist: Counter = field(default_factory=Counter)
    risk_keyword_sms_count: int = 0
    urls: set[str] = field(default_factory=set)
    url_or_domain_hosts: set[str] = field(default_factory=set)
    url_obfuscation_types: Counter = field(default_factory=Counter)
    obfuscated_url_count: int = 0
    url_blacklist_count: int = 0
    phones: set[str] = field(default_factory=set)
    blacklist_items: set[str] = field(default_factory=set)
    timestamps: list[datetime] = field(default_factory=list)
    # geo (keyed by distinct callee)
    callee_geo: dict[str, dict] = field(default_factory=dict)
    callee_prefixes: Counter = field(default_factory=Counter)
    callee_number_types: Counter = field(default_factory=Counter)
    callee_unresolved: set[str] = field(default_factory=set)
    caller_geo: dict | None = None
    same_city_callees: set[str] = field(default_factory=set)
    same_province_callees: set[str] = field(default_factory=set)


def _geo_locality_level(
    *,
    coverage: float | None,
    sample: int | None,
    top_city_ratio: float | None,
    top_province_ratio: float | None,
    province_count: int | None,
) -> str:
    if coverage is None or sample is None or coverage < 0.5 or sample < 10:
        return "unknown"
    if top_city_ratio is not None and top_city_ratio >= 0.80:
        return "local_city"
    if top_province_ratio is not None and top_province_ratio >= 0.80:
        return "local_province"
    if province_count is not None and province_count <= 5:
        return "regional"
    return "nationwide"


def _normalized_entropy(counts: Counter) -> float | None:
    total = sum(counts.values())
    if total <= 0:
        return None
    if total == 1:
        return 0.0
    entropy = 0.0
    for count in counts.values():
        if count <= 0:
            continue
        p = count / total
        entropy -= p * math.log(p)
    return round(entropy / math.log(total), 3)


class CallerAggregator:
    def __init__(self):
        self._callers: dict[str, CallerStats] = {}

    def has_callee(self, caller: str, callee: str | None) -> bool:
        return bool(callee and caller in self._callers and callee in self._callers[caller].callees)

    def sms_total(self, caller: str) -> int:
        stats = self._callers.get(caller)
        return stats.sms_total if stats is not None else 0

    def update(self, caller: str, key: str, evidence: EvidenceCard, result: ContentResult, receive_time: datetime | None, callee: str | None) -> None:
        stats = self._callers.setdefault(caller, CallerStats())
        stats.sms_total += 1
        stats.content_hashes.add(key)
        stats.content_counter[key] += 1
        stats.content_text[key] = evidence.content or ""
        stats.content_labels[key] = result.sms_label
        if evidence.content_normalized:
            stats.content_simhashes[key] = simhash(evidence.content_normalized)
        if callee:
            stats.callees.add(callee)
        if receive_time:
            stats.timestamps.append(receive_time)
        setattr(stats, f"{result.sms_label}_count", getattr(stats, f"{result.sms_label}_count") + 1)
        stats.categories[result.sms_category] += 1
        for category, words in evidence.keyword_hits.items():
            stats.keyword_agg[category].update(words)
            stats.keyword_sms_dist[category] += 1
        if set(evidence.keyword_hits) - NORMAL_CATEGORIES:
            stats.risk_keyword_sms_count += 1
        stats.urls.update(evidence.url_list)
        if evidence.url_or_domain_host:
            stats.url_or_domain_hosts.add(evidence.url_or_domain_host)
        if evidence.url_is_obfuscated:
            stats.obfuscated_url_count += 1
            for item in (evidence.url_obfuscation_type or "unknown").split(","):
                stats.url_obfuscation_types[item] += 1
        if evidence.url_in_blacklist:
            stats.url_blacklist_count += 1
            stats.blacklist_items.add(f"url:{evidence.url_or_domain_normalized or evidence.url_or_domain}")
        stats.phones.update(evidence.phone_list)
        if evidence.caller_in_blacklist:
            stats.blacklist_items.add(f"phone:{caller}")
        stats.blacklist_items.update(f"domain:{value}" for value in evidence.domain_list if evidence.domain_in_blacklist)

        if stats.caller_geo is None and evidence.caller_number_type is not None:
            stats.caller_geo = {
                "province": evidence.caller_province,
                "city": evidence.caller_city,
                "carrier": evidence.caller_carrier,
                "number_type": evidence.caller_number_type,
                "is_mvno": evidence.caller_is_mvno,
                "resolved": bool(evidence.caller_province and evidence.caller_city),
            }

        if callee and callee not in stats.callee_geo and callee not in stats.callee_unresolved:
            if evidence.callee_number_type:
                stats.callee_number_types[evidence.callee_number_type] += 1
            if evidence.callee_province and evidence.callee_city:
                stats.callee_geo[callee] = {
                    "province": evidence.callee_province,
                    "city": evidence.callee_city,
                    "carrier": evidence.callee_carrier,
                    "number_type": evidence.callee_number_type,
                }
                digits = "".join(ch for ch in callee if ch.isdigit())
                if len(digits) >= 7:
                    stats.callee_prefixes[digits[:7]] += 1
                if evidence.geo_same_city:
                    stats.same_city_callees.add(callee)
                if evidence.geo_same_province:
                    stats.same_province_callees.add(callee)
            else:
                stats.callee_unresolved.add(callee)

    @staticmethod
    def _max_window(values: list[datetime], seconds: int) -> int | None:
        if not values:
            return None
        window: deque[datetime] = deque()
        maximum = 0
        for value in sorted(values):
            while window and value - window[0] > timedelta(seconds=seconds):
                window.popleft()
            window.append(value)
            maximum = max(maximum, len(window))
        return maximum

    @staticmethod
    def _similar_clusters(stats: CallerStats) -> list[dict]:
        keys = list(stats.content_counter)
        parents = list(range(len(keys)))

        def find(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        def union(left: int, right: int) -> None:
            left_root = find(left)
            right_root = find(right)
            if left_root != right_root:
                parents[right_root] = left_root

        for left, left_key in enumerate(keys):
            left_hash = stats.content_simhashes.get(left_key)
            if left_hash is None:
                continue
            for right in range(left):
                right_hash = stats.content_simhashes.get(keys[right])
                if right_hash is not None and hamming_distance(left_hash, right_hash) <= SIMHASH_DISTANCE_THRESHOLD:
                    union(left, right)

        groups: dict[int, list[str]] = defaultdict(list)
        for index, key in enumerate(keys):
            groups[find(index)].append(key)

        clusters = []
        for variants in groups.values():
            representative = max(variants, key=lambda key: (stats.content_counter[key], key))
            label_counts = Counter()
            for key in variants:
                label_counts[stats.content_labels[key]] += stats.content_counter[key]
            clusters.append({
                "content": stats.content_text[representative],
                "count": sum(stats.content_counter[key] for key in variants),
                "variant_count": len(variants),
                "label": label_counts.most_common(1)[0][0],
            })
        return sorted(clusters, key=lambda item: (-item["count"], -item["variant_count"], item["content"]))

    def _geo_profile(self, stats: CallerStats) -> dict:
        total_callees = len(stats.callees)
        resolved = len(stats.callee_geo)
        if total_callees == 0 or resolved == 0:
            return {
                "callee_geo_coverage": None,
                "callee_geo_sample": None,
                "callee_province_count": None,
                "callee_city_count": None,
                "top_callee_province": None,
                "top_callee_province_ratio": None,
                "top_callee_city": None,
                "top_callee_city_ratio": None,
                "callee_city_entropy_norm": None,
                "callee_prefix_count": None,
                "top_callee_prefix_ratio": None,
                "callee_mvno_ratio": None,
                "caller_province": (stats.caller_geo or {}).get("province"),
                "caller_city": (stats.caller_geo or {}).get("city"),
                "caller_carrier": (stats.caller_geo or {}).get("carrier"),
                "caller_number_type": (stats.caller_geo or {}).get("number_type"),
                "caller_is_mvno": bool((stats.caller_geo or {}).get("is_mvno")),
                "same_city_ratio": None,
                "same_province_ratio": None,
                "geo_locality_level": "unknown",
                "callee_geo_dist": None,
            }

        province_counts: Counter[str] = Counter()
        city_counts: Counter[str] = Counter()
        carrier_counts: Counter[str] = Counter()
        mvno_count = 0
        for info in stats.callee_geo.values():
            province_counts[info["province"]] += 1
            city_counts[info["city"]] += 1
            if info.get("carrier"):
                carrier_counts[info["carrier"]] += 1
                if "虚拟" in info["carrier"]:
                    mvno_count += 1

        top_province, top_province_count = province_counts.most_common(1)[0]
        top_city, top_city_count = city_counts.most_common(1)[0]
        top_prefix_ratio = None
        if stats.callee_prefixes:
            top_prefix_ratio = round(stats.callee_prefixes.most_common(1)[0][1] / resolved, 3)

        coverage = round(resolved / total_callees, 3)
        top_city_ratio = round(top_city_count / resolved, 3)
        top_province_ratio = round(top_province_count / resolved, 3)
        province_count = len(province_counts)
        city_count = len(city_counts)
        same_city_ratio = round(len(stats.same_city_callees) / resolved, 3) if (stats.caller_geo or {}).get("resolved") else None
        same_province_ratio = (
            round(len(stats.same_province_callees) / resolved, 3)
            if (stats.caller_geo or {}).get("resolved")
            else None
        )

        return {
            "callee_geo_coverage": coverage,
            "callee_geo_sample": resolved,
            "callee_province_count": province_count,
            "callee_city_count": city_count,
            "top_callee_province": top_province,
            "top_callee_province_ratio": top_province_ratio,
            "top_callee_city": top_city,
            "top_callee_city_ratio": top_city_ratio,
            "callee_city_entropy_norm": _normalized_entropy(city_counts),
            "callee_prefix_count": len(stats.callee_prefixes) or None,
            "top_callee_prefix_ratio": top_prefix_ratio,
            "callee_mvno_ratio": round(mvno_count / resolved, 3),
            "caller_province": (stats.caller_geo or {}).get("province"),
            "caller_city": (stats.caller_geo or {}).get("city"),
            "caller_carrier": (stats.caller_geo or {}).get("carrier"),
            "caller_number_type": (stats.caller_geo or {}).get("number_type"),
            "caller_is_mvno": bool((stats.caller_geo or {}).get("is_mvno")),
            "same_city_ratio": same_city_ratio,
            "same_province_ratio": same_province_ratio,
            "geo_locality_level": _geo_locality_level(
                coverage=coverage,
                sample=resolved,
                top_city_ratio=top_city_ratio,
                top_province_ratio=top_province_ratio,
                province_count=province_count,
            ),
            "callee_geo_dist": {
                "province": dict(province_counts.most_common(10)),
                "city": dict(city_counts.most_common(10)),
                "carrier": dict(carrier_counts.most_common(10)),
            },
        }

    def get_profile(self, caller: str) -> dict:
        stats = self._callers[caller]
        total = stats.sms_total
        unique = len(stats.content_hashes)
        top = stats.content_counter.most_common(1)[0][1]
        similar_clusters = self._similar_clusters(stats)
        similar_unique = len(similar_clusters)
        similar_top = similar_clusters[0]["count"]
        dominant = stats.categories.most_common(1)[0][0] if stats.categories else "正常信息"
        profile = {
            "sms_total": total,
            "unique_content": unique,
            "dup_ratio": round(1 - unique / total, 3),
            "top_content_ratio": round(top / total, 3),
            "similar_content_clusters": similar_unique,
            "similar_dup_ratio": round(1 - similar_unique / total, 3),
            "top_similar_content_ratio": round(similar_top / total, 3),
            "spam_count": stats.spam_count,
            "normal_count": stats.normal_count,
            "uncertain_count": stats.uncertain_count,
            "spam_ratio": round(stats.spam_count / total, 3),
            "callee_count": len(stats.callees) or None,
            "unique_callee_ratio": round(len(stats.callees) / total, 3) if stats.callees else None,
            "category_dist": dict(stats.categories),
            "dominant_category": dominant,
            "keyword_sms_dist": dict(stats.keyword_sms_dist),
            "risk_keyword_sms_count": stats.risk_keyword_sms_count,
            "risk_keyword_sms_ratio": round(stats.risk_keyword_sms_count / total, 3),
            "has_url": bool(stats.urls),
            "obfuscated_url_count": stats.obfuscated_url_count,
            "obfuscated_url_ratio": round(stats.obfuscated_url_count / total, 3),
            "url_blacklist_count": stats.url_blacklist_count,
            "has_phone_in_content": bool(stats.phones),
            "blacklist_hits": len(stats.blacklist_items),
            "sms_count_5m_max": self._max_window(stats.timestamps, 300),
            "sms_count_1h_max": self._max_window(stats.timestamps, 3600),
        }
        profile.update(self._geo_profile(stats))
        return profile

    def get_evidence(self, caller: str) -> dict:
        stats = self._callers[caller]
        top = stats.content_counter.most_common(20)
        geo_profile = self._geo_profile(stats)
        if geo_profile["callee_geo_sample"] is None:
            if not stats.callees:
                reason = "no_callee"
            elif not self._has_any_geo_signal(stats):
                reason = "resolver_unavailable"
            else:
                reason = "low_coverage"
            geo_summary: dict = {"available": False, "reason": reason}
        else:
            geo_summary = {
                "available": True,
                "coverage": geo_profile["callee_geo_coverage"],
                "sample_callees_resolved": geo_profile["callee_geo_sample"],
                "caller_belonging": {
                    "province": geo_profile["caller_province"],
                    "city": geo_profile["caller_city"],
                    "carrier": geo_profile["caller_carrier"],
                    "number_type": geo_profile["caller_number_type"],
                    "is_mvno": geo_profile["caller_is_mvno"],
                },
                "province_dist": (geo_profile["callee_geo_dist"] or {}).get("province", {}),
                "city_dist": (geo_profile["callee_geo_dist"] or {}).get("city", {}),
                "carrier_dist": (geo_profile["callee_geo_dist"] or {}).get("carrier", {}),
                "number_type_dist": dict(stats.callee_number_types),
                "top_prefixes": [
                    {"prefix": prefix, "callee_count": count}
                    for prefix, count in stats.callee_prefixes.most_common(5)
                ],
                "locality_level": geo_profile["geo_locality_level"],
                "unresolved_count": len(stats.callee_unresolved),
            }
        return {
            "top_contents": [{"content": stats.content_text[key], "count": count, "label": stats.content_labels[key]} for key, count in top],
            "top_similar_contents": self._similar_clusters(stats)[:20],
            "keyword_summary": {key: sorted(value) for key, value in stats.keyword_agg.items()},
            "entity_summary": {
                "urls": sorted(stats.urls),
                "url_or_domain_hosts": sorted(stats.url_or_domain_hosts),
                "url_obfuscation_types": dict(stats.url_obfuscation_types),
                "phones_in_content": sorted(stats.phones),
                "blacklist_hits": sorted(stats.blacklist_items),
            },
            "callee_summary": {"total": len(stats.callees) or None, "sample_callees": sorted(stats.callees)[:5] or None},
            "geo_summary": geo_summary,
        }

    @staticmethod
    def _has_any_geo_signal(stats: CallerStats) -> bool:
        return bool(stats.caller_geo and stats.caller_geo.get("number_type"))

    def all_callers(self) -> list[str]:
        return list(self._callers)
