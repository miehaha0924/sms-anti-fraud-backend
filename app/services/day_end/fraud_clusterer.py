from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations
from math import ceil

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.entity_extractor import extract_entities
from app.core.hasher import simhash
from app.core.preprocessor import normalize_text
from app.models import CallerResult, FraudCluster, SMSRecord


_MAX_PAIRWISE_CLUSTER_CALLERS = 100


@dataclass(slots=True)
class _ClusterBucket:
    callers: set[str] = field(default_factory=set)
    sms_ids: list[int] = field(default_factory=list)
    contents: list[str] = field(default_factory=list)
    sms_labels: Counter = field(default_factory=Counter)
    categories: Counter = field(default_factory=Counter)


class FraudClusterer:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _add(groups: dict[tuple[str, str], _ClusterBucket], key_type: str, key_value: str, row: SMSRecord) -> None:
        bucket = groups[(key_type, key_value)]
        bucket.callers.add(row.caller)
        bucket.sms_ids.append(row.id)
        bucket.sms_labels[row.sms_label or "unknown"] += 1
        bucket.categories[row.sms_category or "unknown"] += 1
        if row.content and row.content not in bucket.contents and len(bucket.contents) < 3:
            bucket.contents.append(row.content)

    @staticmethod
    def _judgment(
        *,
        key_type: str,
        bucket: _ClusterBucket,
        high_risk_callers: set[str],
        evidence_dimensions: set[str],
        public_resource_threshold: int,
        pairwise_corroboration_skipped: bool,
    ) -> dict:
        sms_count = len(bucket.sms_ids)
        risk_sms_count = bucket.sms_labels["spam"]
        risk_sms_ratio = round(risk_sms_count / sms_count, 3)
        high_risk_members = sorted(bucket.callers & high_risk_callers)
        public_resource_like = key_type == "domain" and len(bucket.callers) >= public_resource_threshold
        short_template = key_type == "template" and max(
            (len(normalize_text(content) or "") for content in bucket.contents),
            default=0,
        ) < 8
        has_risk_support = bool(risk_sms_count or high_risk_members)
        dimension_count = len(evidence_dimensions)

        if public_resource_like:
            label = "association_only"
            priority = "low"
            confidence = 0.8
            reason = "该域名被大量主叫共享，按公共资源关联处理，不作为逻辑窝点风险证据"
        elif short_template:
            label = "association_only"
            priority = "low"
            confidence = 0.8
            reason = "共享模板过短，区分度不足，仅保留关联展示"
        elif has_risk_support and dimension_count >= 2:
            label = "logical_cluster_candidate"
            priority = "high"
            confidence = 0.85
            reason = f"多个主叫共享{dimension_count}类关联证据，且簇内存在风险短信或高风险号码"
        elif has_risk_support:
            label = "logical_cluster_candidate"
            priority = "medium"
            confidence = 0.65
            reason = "簇内存在风险短信或高风险号码，但当前只有单一关联维度"
        else:
            label = "association_only"
            priority = "low"
            confidence = 0.6
            reason = "仅发现多主叫关联，缺少独立风险语义或高风险号码印证"

        return {
            "label": label,
            "priority": priority,
            "confidence": confidence,
            "method": "deterministic_daily",
            "reason": reason,
            "evidence_dimensions": sorted(evidence_dimensions),
            "independent_dimension_count": dimension_count,
            "risk_sms_count": risk_sms_count,
            "risk_sms_ratio": risk_sms_ratio,
            "high_risk_member_count": len(high_risk_members),
            "high_risk_members": high_risk_members[:20],
            "sms_label_dist": dict(bucket.sms_labels),
            "category_dist": dict(bucket.categories),
            "public_resource_like": public_resource_like,
            "pairwise_corroboration_skipped": pairwise_corroboration_skipped,
            "disposition": "display_only",
            "affects_caller_result": False,
        }

    async def cluster(self, task_date: date) -> list[FraudCluster]:
        records = (
            await self.session.scalars(
                select(SMSRecord).where(SMSRecord.task_date == task_date).order_by(SMSRecord.id)
            )
        ).all()
        high_risk_callers = {
            row.caller
            for row in (
                await self.session.scalars(
                    select(CallerResult).where(
                        CallerResult.task_date == task_date,
                        CallerResult.is_intermediate.is_(False),
                        (CallerResult.risk_level == "high") | (CallerResult.label == "spam_sender"),
                    )
                )
            ).all()
        }
        groups: dict[tuple[str, str], _ClusterBucket] = defaultdict(_ClusterBucket)
        for row in records:
            normalized = normalize_text(row.content)
            entities = extract_entities(row.content)
            for domain in entities.domains:
                self._add(groups, "domain", domain.lower(), row)
            for phone in entities.phones:
                self._add(groups, "content_phone", phone, row)
            if normalized:
                self._add(groups, "template", hex(simhash(normalized) >> 48), row)

        total_callers = len({row.caller for row in records})
        public_resource_threshold = max(20, ceil(total_callers * 0.05))
        pair_dimensions: dict[tuple[str, str], set[str]] = defaultdict(set)
        for (key_type, _), bucket in groups.items():
            if len(bucket.callers) > _MAX_PAIRWISE_CLUSTER_CALLERS:
                continue
            if key_type == "domain" and len(bucket.callers) >= public_resource_threshold:
                continue
            for pair in combinations(sorted(bucket.callers), 2):
                pair_dimensions[pair].add(key_type)

        clusters = []
        for (key_type, key_value), bucket in groups.items():
            if len(bucket.callers) < 2:
                continue
            evidence_dimensions = {key_type}
            pairwise_corroboration_skipped = (
                len(bucket.callers) > _MAX_PAIRWISE_CLUSTER_CALLERS
                or (key_type == "domain" and len(bucket.callers) >= public_resource_threshold)
            )
            if not pairwise_corroboration_skipped:
                for pair in combinations(sorted(bucket.callers), 2):
                    evidence_dimensions.update(pair_dimensions[pair])
            judgment = self._judgment(
                key_type=key_type,
                bucket=bucket,
                high_risk_callers=high_risk_callers,
                evidence_dimensions=evidence_dimensions,
                public_resource_threshold=public_resource_threshold,
                pairwise_corroboration_skipped=pairwise_corroboration_skipped,
            )
            clusters.append(
                FraudCluster(
                    task_date=task_date,
                    cluster_key_type=key_type,
                    cluster_key_value=key_value,
                    caller_count=len(bucket.callers),
                    sms_count=len(bucket.sms_ids),
                    representative_contents=bucket.contents,
                    related_entities={
                        "callers": sorted(bucket.callers)[:20],
                        "sample_sms_ids": bucket.sms_ids[:20],
                    },
                    risk_reason=judgment["reason"],
                    judgment=judgment,
                    action="display_only",
                )
            )
        self.session.add_all(clusters)
        return clusters
