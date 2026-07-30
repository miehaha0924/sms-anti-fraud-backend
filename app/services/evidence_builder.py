from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from app.core.entity_extractor import ExtractedEntities
from app.core.geo_resolver import GeoInfo, GeoResolver, empty_geo_resolver
from app.core.keyword_matcher import KeywordMatcher
from app.schemas import EvidenceCard, RawSMS
from app.services.caller_aggregator import CallerAggregator
from app.services.content_cache import ContentCache


@dataclass(frozen=True, slots=True)
class EvidenceOptions:
    """Evidence groups that can be independently removed in ablation runs."""

    entities: bool = True
    keywords: bool = True
    blacklist: bool = True
    callee_history: bool = True
    repetition: bool = True
    url_sharing: bool = True
    geo: bool = True


class EvidenceCardBuilder:
    def __init__(
        self,
        matcher: KeywordMatcher,
        blacklist: set[tuple[str, str]],
        content_cache: ContentCache,
        caller_aggregator: CallerAggregator,
        options: EvidenceOptions | None = None,
        geo_resolver: GeoResolver | None = None,
    ):
        self.matcher = matcher
        self.blacklist = blacklist
        self.cache = content_cache
        self.aggregator = caller_aggregator
        self.options = options or EvidenceOptions()
        self.geo_resolver = geo_resolver or empty_geo_resolver()
        self._url_domain_sms_counts: Counter[str] = Counter()
        self._url_domain_callers: dict[str, set[str]] = defaultdict(set)

    @staticmethod
    def _apply_geo(evidence: EvidenceCard, caller_geo: GeoInfo | None, callee_geo: GeoInfo | None) -> None:
        if caller_geo is not None:
            evidence.caller_province = caller_geo.province
            evidence.caller_city = caller_geo.city
            evidence.caller_carrier = caller_geo.carrier
            evidence.caller_number_type = caller_geo.number_type
            evidence.caller_is_mvno = caller_geo.is_mvno
        if callee_geo is not None:
            evidence.callee_province = callee_geo.province
            evidence.callee_city = callee_geo.city
            evidence.callee_carrier = callee_geo.carrier
            evidence.callee_number_type = callee_geo.number_type
        if (
            caller_geo is not None
            and callee_geo is not None
            and caller_geo.resolved
            and callee_geo.resolved
        ):
            evidence.geo_same_city = (
                bool(caller_geo.city and callee_geo.city and caller_geo.city == callee_geo.city)
            )
            evidence.geo_same_province = (
                bool(
                    caller_geo.province
                    and callee_geo.province
                    and caller_geo.province == callee_geo.province
                )
            )

    def build(
        self,
        row: RawSMS,
        normalized: str | None,
        key: str,
        entities: ExtractedEntities,
    ) -> EvidenceCard:
        matched = self.matcher.match(normalized) if self.options.keywords else None
        include_entities = self.options.entities
        include_blacklist = self.options.blacklist

        evidence = EvidenceCard(
            caller=row.caller,
            callee=row.callee,
            content=row.content,
            content_normalized=normalized,
            phone_list=entities.phones if include_entities else [],
            url_list=entities.urls if include_entities else [],
            domain_list=entities.domains if include_entities else [],
            url_or_domain=entities.url_or_domain if include_entities else None,
            url_or_domain_normalized=entities.url_or_domain_normalized if include_entities else None,
            url_or_domain_host=entities.url_or_domain_host if include_entities else None,
            url_or_domain_variants=entities.url_or_domain_variants if include_entities else [],
            url_is_obfuscated=entities.url_is_obfuscated if include_entities else False,
            url_obfuscation_type=entities.url_obfuscation_type if include_entities else None,
            url_in_blacklist=(
                include_entities
                and include_blacklist
                and any(("url", value) in self.blacklist for value in entities.url_or_domain_variants)
            ),
            has_phone=include_entities and bool(entities.phones),
            has_url=include_entities and bool(entities.urls),
            caller_in_blacklist=include_blacklist and ("phone", row.caller) in self.blacklist,
            phone_in_blacklist=(
                include_entities
                and include_blacklist
                and any(("phone", value) in self.blacklist for value in entities.phones)
            ),
            domain_in_blacklist=(
                include_entities
                and include_blacklist
                and any(("domain", value) in self.blacklist for value in entities.domains)
            ),
            callee_in_blacklist=(
                include_blacklist and bool(row.callee and ("phone", row.callee) in self.blacklist)
            ),
            callee_is_new=(
                not self.aggregator.has_callee(row.caller, row.callee)
                if self.options.callee_history and row.callee
                else None
            ),
            same_content_count=self.cache.count(key) if self.options.repetition else 0,
        )
        if matched is not None:
            evidence.keyword_hits = matched.hits
            evidence.keyword_score = matched.score
            evidence.keyword_category = matched.category
        if self.options.repetition:
            evidence.similar_contents = self.cache.find_similar_contents(key)
            evidence.similar_content_count = self.cache.similar_content_count(key)
        if self.options.geo and self.geo_resolver is not None:
            caller_geo = self.geo_resolver.resolve(row.caller)
            callee_geo = self.geo_resolver.resolve(row.callee) if row.callee else None
            self._apply_geo(evidence, caller_geo, callee_geo)
        return evidence

    def observe_batch(self, grouped: dict[str, list[tuple[RawSMS, EvidenceCard]]]) -> None:
        if not self.options.url_sharing:
            return
        for items in grouped.values():
            for row, evidence in items:
                if evidence.url_or_domain_host:
                    self._url_domain_sms_counts[evidence.url_or_domain_host] += 1
                    self._url_domain_callers[evidence.url_or_domain_host].add(row.caller)
        for items in grouped.values():
            for _, evidence in items:
                if evidence.url_or_domain_host:
                    evidence.url_or_domain_shared_count = self._url_domain_sms_counts[evidence.url_or_domain_host]

    def enrich_caller(self, profile: dict, evidence: dict) -> None:
        if not self.options.url_sharing:
            profile["max_url_or_domain_sms_count"] = 0
            profile["max_url_or_domain_caller_count"] = 0
            evidence["url_or_domain_sharing"] = []
            return

        hosts = evidence["entity_summary"].get("url_or_domain_hosts") or []
        sharing = [
            {
                "host": host,
                "sms_count": self._url_domain_sms_counts[host],
                "caller_count": len(self._url_domain_callers[host]),
            }
            for host in hosts
        ]
        sharing.sort(key=lambda item: (-item["caller_count"], -item["sms_count"], item["host"]))
        profile["max_url_or_domain_sms_count"] = max((item["sms_count"] for item in sharing), default=0)
        profile["max_url_or_domain_caller_count"] = max((item["caller_count"] for item in sharing), default=0)
        evidence["url_or_domain_sharing"] = sharing[:20]
