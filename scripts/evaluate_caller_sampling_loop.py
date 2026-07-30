from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import random
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import asyncpg
from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, RateLimitError


VALID_LABELS = {"spam_sender", "normal_sender", "uncertain"}
VALID_CATEGORIES = {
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
}
SLOT_PLAN = ["frequency"] * 4 + ["risk"] * 3 + ["unknown"] * 2 + ["diversity"] * 2 + ["temporal"]
PROMPT_DIR = Path(__file__).with_name("prompts")


@dataclass(frozen=True)
class SMSRow:
    id: int
    caller: str
    callee: str | None
    content: str
    receive_time: datetime | None
    content_hash: str | None
    sms_label: str | None
    sms_category: str | None
    sms_reason_code: str | None
    url_is_obfuscated: bool
    url_in_blacklist: bool


@dataclass
class ContentItem:
    key: str
    content: str
    count: int = 0
    callees: set[str] = field(default_factory=set)
    labels: Counter = field(default_factory=Counter)
    categories: Counter = field(default_factory=Counter)
    reasons: Counter = field(default_factory=Counter)
    first_time: datetime | None = None
    last_time: datetime | None = None
    risk_score: float = 0.0
    strategy: str = ""
    variant_count: int = 1


@dataclass(frozen=True)
class LLMResult:
    label: str
    category: str
    confidence: float
    reason: str
    raw: dict[str, Any]


class ChatClient:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        concurrency: int,
        timeout: float,
        attempts: int,
        extra_body: dict[str, Any] | None = None,
    ) -> None:
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            max_retries=0,
        )
        self._model = model
        self._attempts = attempts
        self._extra_body = extra_body
        self._semaphore = asyncio.Semaphore(concurrency)
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0

    async def judge(self, system_prompt: str, payload: dict[str, Any]) -> LLMResult:
        user_content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        for attempt in range(self._attempts):
            try:
                async with self._semaphore:
                    request: dict[str, Any] = {
                        "model": self._model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_content},
                        ],
                        "temperature": 0,
                        "max_tokens": 800,
                    }
                    if self._extra_body is not None:
                        request["extra_body"] = self._extra_body
                    response = await self._client.chat.completions.create(
                        **request,
                    )
                self.calls += 1
                usage = getattr(response, "usage", None)
                self.prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
                self.completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
                content = response.choices[0].message.content or ""
                return sanitize_llm_result(parse_json_object(content))
            except (APIConnectionError, APITimeoutError, RateLimitError, ValueError) as exc:
                if attempt + 1 == self._attempts:
                    raise RuntimeError(f"模型请求失败: {type(exc).__name__}: {exc}") from exc
                await asyncio.sleep(2**attempt)
            except APIStatusError as exc:
                if exc.status_code < 500 or attempt + 1 == self._attempts:
                    raise RuntimeError(f"模型 HTTP {exc.status_code}: {exc}") from exc
                await asyncio.sleep(2**attempt)
        raise RuntimeError("模型请求重试耗尽")


def parse_json_object(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip(), flags=re.I)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.S)
        if not match:
            raise ValueError("模型响应不含 JSON 对象")
        value = json.loads(match.group(0))
    if not isinstance(value, dict):
        raise ValueError("模型响应不是 JSON 对象")
    return value


def sanitize_llm_result(value: dict[str, Any]) -> LLMResult:
    label = str(value.get("label", "uncertain"))
    if label not in VALID_LABELS:
        label = "uncertain"
    category = str(value.get("category", "正常信息"))
    if category not in VALID_CATEGORIES:
        category = "正常信息"
    try:
        confidence = float(value.get("confidence", 0.5))
    except (TypeError, ValueError):
        confidence = 0.5
    return LLMResult(
        label=label,
        category=category,
        confidence=max(0.0, min(confidence, 1.0)),
        reason=str(value.get("reason", "模型未给出理由"))[:1000],
        raw=value,
    )


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value).lower()).strip()


def content_key(row: SMSRow) -> str:
    if row.content_hash:
        return row.content_hash
    return hashlib.sha256(normalize_text(row.content).encode("utf-8")).hexdigest()


def _update_time(item: ContentItem, value: datetime | None) -> None:
    if value is None:
        return
    item.first_time = value if item.first_time is None else min(item.first_time, value)
    item.last_time = value if item.last_time is None else max(item.last_time, value)


def build_content_items(rows: Iterable[SMSRow]) -> list[ContentItem]:
    grouped: dict[str, ContentItem] = {}
    for row in rows:
        key = content_key(row)
        item = grouped.setdefault(key, ContentItem(key=key, content=row.content))
        item.count += 1
        if row.callee:
            item.callees.add(row.callee)
        if row.sms_label:
            item.labels[row.sms_label] += 1
        if row.sms_category:
            item.categories[row.sms_category] += 1
        if row.sms_reason_code:
            item.reasons[row.sms_reason_code] += 1
        _update_time(item, row.receive_time)
        if row.url_in_blacklist or row.sms_reason_code == "blacklist_hit":
            item.risk_score += 5.0
        if row.sms_label == "spam":
            item.risk_score += 3.0
        elif row.sms_label == "uncertain":
            item.risk_score += 1.0
        if row.url_is_obfuscated:
            item.risk_score += 2.0
        if row.sms_reason_code == "keyword_score_hit":
            item.risk_score += 1.0
    return list(grouped.values())


def original_samples(items: list[ContentItem], stored_evidence: dict[str, Any] | None, limit: int) -> list[ContentItem]:
    top_similar = (stored_evidence or {}).get("top_similar_contents") or []
    selected: list[ContentItem] = []
    for index, value in enumerate(top_similar[:limit]):
        if not isinstance(value, dict) or not value.get("content"):
            continue
        selected.append(
            ContentItem(
                key=f"stored:{index}",
                content=str(value["content"]),
                count=int(value.get("count", 1)),
                variant_count=int(value.get("variant_count", 1)),
                strategy="frequency",
            )
        )
    if selected:
        return selected
    fallback = sorted(items, key=lambda item: (-item.count, item.key))[:limit]
    return [copy_item(item, "frequency") for item in fallback]


def _char_ngrams(value: str, size: int = 3) -> set[str]:
    text = normalize_text(value)
    if len(text) <= size:
        return {text} if text else set()
    return {text[index : index + size] for index in range(len(text) - size + 1)}


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 1.0
    return len(left & right) / len(left | right) if left | right else 0.0


def _diversity_rank(candidates: list[ContentItem], selected: list[ContentItem]) -> list[ContentItem]:
    if not selected:
        return sorted(candidates, key=lambda item: (-item.count, item.key))
    selected_grams = [_char_ngrams(item.content) for item in selected]
    return sorted(
        candidates,
        key=lambda item: (
            max(_jaccard(_char_ngrams(item.content), existing) for existing in selected_grams),
            -item.count,
            item.key,
        ),
    )


def copy_item(item: ContentItem, strategy: str) -> ContentItem:
    return ContentItem(
        key=item.key,
        content=item.content,
        count=item.count,
        callees=set(item.callees),
        labels=Counter(item.labels),
        categories=Counter(item.categories),
        reasons=Counter(item.reasons),
        first_time=item.first_time,
        last_time=item.last_time,
        risk_score=item.risk_score,
        strategy=strategy,
        variant_count=item.variant_count,
    )


def stratified_samples(items: list[ContentItem], limit: int) -> list[ContentItem]:
    if not 1 <= limit <= 12:
        raise ValueError("代表短信采样数量必须在 1 到 12 之间")
    selected: list[ContentItem] = []
    selected_keys: set[str] = set()

    def available(predicate=lambda item: True) -> list[ContentItem]:
        return [item for item in items if item.key not in selected_keys and predicate(item)]

    for slot in SLOT_PLAN[:limit]:
        candidates = available()
        if slot == "frequency":
            candidates.sort(key=lambda item: (-item.count, item.key))
        elif slot == "risk":
            candidates = available(lambda item: item.risk_score > 0)
            candidates.sort(key=lambda item: (-item.risk_score, -item.count, item.key))
        elif slot == "unknown":
            candidates = available(lambda item: item.labels.get("uncertain", 0) > 0)
            candidates.sort(key=lambda item: (-item.labels["uncertain"], -item.count, item.key))
        elif slot == "diversity":
            candidates = _diversity_rank(candidates, selected)
        elif slot == "temporal":
            candidates = [item for item in candidates if item.first_time is not None]
            candidates.sort(key=lambda item: (item.first_time, item.key), reverse=True)
        if not candidates:
            continue
        chosen = candidates[0]
        selected.append(copy_item(chosen, slot))
        selected_keys.add(chosen.key)

    if len(selected) < limit:
        remaining = available()
        remaining.sort(key=lambda item: (-item.risk_score, -item.count, item.key))
        for item in remaining[: limit - len(selected)]:
            selected.append(copy_item(item, "fill"))
    return selected


def max_window(timestamps: list[datetime], seconds: int) -> int | None:
    if not timestamps:
        return None
    values = sorted(timestamps)
    left = 0
    maximum = 0
    for right, value in enumerate(values):
        while value.timestamp() - values[left].timestamp() > seconds:
            left += 1
        maximum = max(maximum, right - left + 1)
    return maximum


def behavior_profile(rows: list[SMSRow], items: list[ContentItem]) -> dict[str, Any]:
    timestamps = [row.receive_time for row in rows if row.receive_time is not None]
    callees = {row.callee for row in rows if row.callee}
    return {
        "physical_sms_total": len(rows),
        "exact_content_count": len(items),
        "unique_recipient_count": len(callees) or None,
        "unique_recipient_ratio": round(len(callees) / len(rows), 4) if callees and rows else None,
        "first_receive_time": min(timestamps).isoformat(sep=" ") if timestamps else None,
        "last_receive_time": max(timestamps).isoformat(sep=" ") if timestamps else None,
        "peak_5m": max_window(timestamps, 300),
        "peak_1h": max_window(timestamps, 3600),
    }


def _recipient_aliases(rows: list[SMSRow]) -> dict[str, str]:
    values = sorted({row.callee for row in rows if row.callee})
    return {value: f"R{index:04d}" for index, value in enumerate(values, 1)}


def candidate_payload(profile: dict[str, Any], samples: list[ContentItem]) -> dict[str, Any]:
    return {
        "behavior": profile,
        "representative_messages": [
            {
                "index": index,
                "occurrences": item.count,
                "exact_variants_in_cluster": item.variant_count,
                "recipient_count": len(item.callees) or None,
                "first_time": item.first_time.isoformat(sep=" ") if item.first_time else None,
                "last_time": item.last_time.isoformat(sep=" ") if item.last_time else None,
                "content": item.content[:1000],
            }
            for index, item in enumerate(samples, 1)
        ],
    }


def independent_audit_rows(rows: list[SMSRow], limit: int, *, seed: int, round_index: int) -> list[SMSRow]:
    if limit <= 12:
        raise ValueError("独立审计读取量必须大于 12")
    rng = random.Random(f"{seed}:{rows[0].caller if rows else ''}:{round_index}")
    if len(rows) <= limit:
        selected = list(rows)
        rng.shuffle(selected)
        return selected
    indices = rng.sample(range(len(rows)), limit)
    return [rows[index] for index in indices]


def audit_payload(profile: dict[str, Any], rows: list[SMSRow]) -> dict[str, Any]:
    aliases = _recipient_aliases(rows)
    return {
        "behavior": profile,
        "raw_physical_messages": [
            {
                "index": index,
                "receive_time": row.receive_time.isoformat(sep=" ") if row.receive_time else None,
                "recipient": aliases.get(row.callee) if row.callee else None,
                "content": row.content[:1000],
            }
            for index, row in enumerate(rows, 1)
        ],
    }


def consensus(results: list[LLMResult]) -> LLMResult:
    if not results:
        raise ValueError("审计结果不能为空")
    counts = Counter(result.label for result in results)
    label, count = counts.most_common(1)[0]
    if count <= len(results) // 2:
        label = "uncertain"
        matching = results
    else:
        matching = [result for result in results if result.label == label]
    categories = Counter(result.category for result in matching)
    category = categories.most_common(1)[0][0] if categories else "正常信息"
    agreement = count / len(results) if label != "uncertain" else counts.get("uncertain", 0) / len(results)
    mean_confidence = sum(result.confidence for result in matching) / len(matching)
    return LLMResult(
        label=label,
        category=category,
        confidence=round(mean_confidence * max(agreement, 1 / len(results)), 4),
        reason=f"{len(results)}轮独立审计共识：{dict(counts)}；" + " | ".join(result.reason for result in matching)[:700],
        raw={"round_label_counts": dict(counts), "agreement": round(agreement, 4)},
    )


def result_dict(result: LLMResult) -> dict[str, Any]:
    return {
        "label": result.label,
        "category": result.category,
        "confidence": result.confidence,
        "reason": result.reason,
        "details": result.raw,
    }


def sample_metadata(samples: list[ContentItem], include_content: bool) -> list[dict[str, Any]]:
    values = []
    for item in samples:
        value = {
            "key": item.key,
            "strategy": item.strategy,
            "count": item.count,
            "recipient_count": len(item.callees) or None,
            "risk_score_for_sampling": item.risk_score,
        }
        if include_content:
            value["content"] = item.content
        values.append(value)
    return values


def comparison(
    original: LLMResult,
    stratified: LLMResult,
    audit: LLMResult,
    production_label: str | None = None,
) -> dict[str, Any]:
    original_match = original.label == audit.label
    stratified_match = stratified.label == audit.label
    return {
        "audit_decisive": audit.label != "uncertain",
        "production_agrees_with_audit": production_label == audit.label if production_label else None,
        "original_agrees_with_audit": original_match,
        "stratified_agrees_with_audit": stratified_match,
        "stratified_changed_label": original.label != stratified.label,
        "stratified_changed_to_audit": not original_match and stratified_match,
        "stratified_changed_away_from_audit": original_match and not stratified_match,
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    decisive = [row for row in results if row["comparison"]["audit_decisive"]]

    def rate(rows: list[dict[str, Any]], key: str) -> float | None:
        if not rows:
            return None
        return round(sum(bool(row["comparison"][key]) for row in rows) / len(rows), 4)

    return {
        "caller_count": total,
        "audit_decisive_count": len(decisive),
        "audit_uncertain_count": total - len(decisive),
        "proxy_agreement_all": {
            "production": rate(
                [row for row in results if row["comparison"]["production_agrees_with_audit"] is not None],
                "production_agrees_with_audit",
            ),
            "original": rate(results, "original_agrees_with_audit"),
            "stratified": rate(results, "stratified_agrees_with_audit"),
        },
        "proxy_agreement_audit_decisive": {
            "production": rate(
                [row for row in decisive if row["comparison"]["production_agrees_with_audit"] is not None],
                "production_agrees_with_audit",
            ),
            "original": rate(decisive, "original_agrees_with_audit"),
            "stratified": rate(decisive, "stratified_agrees_with_audit"),
        },
        "paired_changes": {
            "to_audit": sum(row["comparison"]["stratified_changed_to_audit"] for row in results),
            "away_from_audit": sum(row["comparison"]["stratified_changed_away_from_audit"] for row in results),
            "label_changed": sum(row["comparison"]["stratified_changed_label"] for row in results),
        },
        "warning": "这些是一致率，不是有真值监督下的准确率。最终冲突样本仍需人工复核。",
    }


def normalize_database_url(value: str) -> str:
    return value.replace("mysql+asyncmy://", "mysql://", 1)


async def select_callers(
    connection,
    task_date: date,
    *,
    min_sms: int,
    max_callers: int,
    seed: int,
    requested: list[str] | None,
) -> list[str]:
    if requested:
        records = await connection.fetch(
            """
            SELECT caller, COUNT(*) AS sms_count
            FROM sms_record
            WHERE task_date = %s AND caller IN (%s)
            GROUP BY caller
            HAVING COUNT(*) >= %s
            """,
            task_date,
            tuple(requested),
            min_sms,
        )
    else:
        records = await connection.fetch(
            """
            SELECT caller, COUNT(*) AS sms_count
            FROM sms_record
            WHERE task_date = %s
            GROUP BY caller
            HAVING COUNT(*) >= %s
            """,
            task_date,
            min_sms,
        )
    callers = [str(record["caller"]) for record in records]
    random.Random(seed).shuffle(callers)
    return callers[:max_callers]


async def load_rows(connection, task_date: date, callers: list[str]) -> dict[str, list[SMSRow]]:
    records = await connection.fetch(
        """
        SELECT id, caller, callee, content, receive_time, content_hash,
               sms_label, sms_category, sms_reason_code,
               url_is_obfuscated, url_in_blacklist
        FROM sms_record
        WHERE task_date = %s AND caller IN (%s)
        ORDER BY caller, receive_time NULLS LAST, id
        """,
        task_date,
        tuple(callers),
    )
    grouped: dict[str, list[SMSRow]] = {caller: [] for caller in callers}
    for record in records:
        content = str(record["content"] or "").strip()
        if not content:
            continue
        grouped[str(record["caller"])].append(
            SMSRow(
                id=int(record["id"]),
                caller=str(record["caller"]),
                callee=record["callee"],
                content=content,
                receive_time=record["receive_time"],
                content_hash=record["content_hash"],
                sms_label=record["sms_label"],
                sms_category=record["sms_category"],
                sms_reason_code=record["sms_reason_code"],
                url_is_obfuscated=bool(record["url_is_obfuscated"]),
                url_in_blacklist=bool(record["url_in_blacklist"]),
            )
        )
    return grouped


async def load_production_results(
    connection, task_date: date, callers: list[str]
) -> dict[str, dict[str, Any]]:
    records = await connection.fetch(
        """
        SELECT caller, label, category, confidence, method, reason, evidence
        FROM caller_result
        WHERE task_date = %s AND caller IN (%s) AND is_intermediate = 0
        """,
        task_date,
        tuple(callers),
    )
    values: dict[str, dict[str, Any]] = {}
    for record in records:
        value = dict(record)
        if isinstance(value.get("evidence"), str):
            value["evidence"] = json.loads(value["evidence"])
        values[str(record["caller"])] = value
    return values


def read_requested_callers(path: Path | None) -> list[str] | None:
    if path is None:
        return None
    values = [line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines()]
    return [value for value in values if value]


def load_existing(path: Path) -> tuple[list[dict[str, Any]], set[str]]:
    if not path.exists():
        return [], set()
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows, {str(row["caller"]) for row in rows}


def append_jsonl(path: Path, value: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")


def write_csv(path: Path, results: list[dict[str, Any]]) -> None:
    fields = [
        "caller",
        "sms_total",
        "production_label",
        "original_label",
        "stratified_label",
        "audit_label",
        "audit_confidence",
        "audit_decisive",
        "production_agrees_with_audit",
        "original_agrees_with_audit",
        "stratified_agrees_with_audit",
        "stratified_changed_label",
        "stratified_changed_to_audit",
        "stratified_changed_away_from_audit",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in results:
            audit = row["audit_consensus"]
            comparison_row = row["comparison"]
            writer.writerow(
                {
                    "caller": row["caller"],
                    "sms_total": row["profile"]["physical_sms_total"],
                    "production_label": (row.get("production") or {}).get("label"),
                    "original_label": row["original_candidate"]["label"],
                    "stratified_label": row["stratified_candidate"]["label"],
                    "audit_label": audit["label"],
                    "audit_confidence": audit["confidence"],
                    **comparison_row,
                }
            )


async def evaluate_caller(
    caller: str,
    rows: list[SMSRow],
    production: dict[str, Any] | None,
    candidate_client: ChatClient,
    audit_client: ChatClient,
    candidate_prompt: str,
    audit_prompt: str,
    *,
    sample_size: int,
    audit_max_sms: int,
    audit_rounds: int,
    seed: int,
    include_content: bool,
) -> dict[str, Any]:
    items = build_content_items(rows)
    profile = behavior_profile(rows, items)
    stored_evidence = production.get("evidence") if production else None
    original = original_samples(items, stored_evidence, sample_size)
    stratified = stratified_samples(items, sample_size)

    try:
        original_result, stratified_result = await asyncio.gather(
            candidate_client.judge(candidate_prompt, candidate_payload(profile, original)),
            candidate_client.judge(candidate_prompt, candidate_payload(profile, stratified)),
        )
    except Exception as exc:
        raise RuntimeError(f"候选模型阶段失败: {exc}") from exc
    audit_payloads = [
        audit_payload(
            profile,
            independent_audit_rows(rows, audit_max_sms, seed=seed, round_index=round_index),
        )
        for round_index in range(audit_rounds)
    ]
    try:
        audit_results = list(
            await asyncio.gather(*(audit_client.judge(audit_prompt, payload) for payload in audit_payloads))
        )
    except Exception as exc:
        raise RuntimeError(f"LongCat审计阶段失败: {exc}") from exc
    audit_consensus = consensus(audit_results)

    production_export = None
    if production:
        production_export = {
            "label": production.get("label"),
            "category": production.get("category"),
            "confidence": production.get("confidence"),
            "method": production.get("method"),
            "reason": production.get("reason"),
        }
    return {
        "caller": caller,
        "profile": profile,
        "production": production_export,
        "original_samples": sample_metadata(original, include_content),
        "stratified_samples": sample_metadata(stratified, include_content),
        "original_candidate": result_dict(original_result),
        "stratified_candidate": result_dict(stratified_result),
        "audit_rounds": [result_dict(result) for result in audit_results],
        "audit_consensus": result_dict(audit_consensus),
        "comparison": comparison(
            original_result,
            stratified_result,
            audit_consensus,
            str(production.get("label")) if production and production.get("label") else None,
        ),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="独立比较号码级高频抽样与分层抽样，并用 LongCat 多轮审计形成代理参照。")
    parser.add_argument("--task-date", required=True, type=date.fromisoformat, help="评估日期，格式 YYYY-MM-DD")
    parser.add_argument("--output-dir", type=Path, default=Path("output/caller_sampling_loop"))
    parser.add_argument("--caller-file", type=Path, help="可选，每行一个主叫号码")
    parser.add_argument("--min-sms", type=int, default=5)
    parser.add_argument("--max-callers", type=int, default=100)
    parser.add_argument("--sample-size", type=int, default=12, help="候选方案代表短信数，最大 12")
    parser.add_argument("--audit-max-sms", type=int, default=60, help="每轮独立审计最多读取的物理原始短信数，必须大于 12")
    parser.add_argument("--audit-rounds", type=int, default=3)
    parser.add_argument("--seed", type=int, default=20260711)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--caller-concurrency", type=int, default=4)
    parser.add_argument("--progress-every", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--include-content", action="store_true", help="在本地 JSONL 中保存采样短信原文；默认不保存")
    parser.add_argument("--resume", action="store_true", help="跳过 results.jsonl 中已经完成的号码")
    return parser


def validate_args(args: argparse.Namespace) -> None:
    if not 1 <= args.sample_size <= 12:
        raise ValueError("--sample-size 必须在 1 到 12 之间")
    if args.audit_max_sms <= 12:
        raise ValueError("--audit-max-sms 必须大于 12，保证审计读取量高于候选方案")
    if args.audit_rounds < 3 or args.audit_rounds % 2 == 0:
        raise ValueError("--audit-rounds 必须是大于等于 3 的奇数，才能形成严格多数共识")
    if (
        args.max_callers < 1
        or args.min_sms < 1
        or args.concurrency < 1
        or args.caller_concurrency < 1
        or args.progress_every < 1
    ):
        raise ValueError("号码数、最小短信数和并发数必须为正整数")


async def async_main(args: argparse.Namespace) -> int:
    validate_args(args)
    load_dotenv()
    api_key = os.getenv("LONGCAT_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("缺少 LONGCAT_API_KEY；密钥只允许通过环境变量提供")
    database_url = normalize_database_url(
        os.getenv("DATABASE_URL", "mysql+asyncmy://sms_detect:sms_detect_dev@localhost:3306/sms_detect")
    )
    api_base = os.getenv("LONGCAT_API_BASE", "https://api.longcat.chat/openai/v1")
    model = os.getenv("LONGCAT_MODEL", "LongCat-2.0")
    candidate_prompt = (PROMPT_DIR / "caller_sampling_candidate.txt").read_text(encoding="utf-8").strip()
    audit_prompt = (PROMPT_DIR / "caller_sampling_audit.txt").read_text(encoding="utf-8").strip()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    result_path = args.output_dir / "results.jsonl"
    error_path = args.output_dir / "errors.jsonl"
    results, completed = load_existing(result_path) if args.resume else ([], set())
    if not args.resume:
        result_path.unlink(missing_ok=True)
        error_path.unlink(missing_ok=True)

    connection = await asyncmy.connect(database_url)
    try:
        callers = await select_callers(
            connection,
            args.task_date,
            min_sms=args.min_sms,
            max_callers=args.max_callers,
            seed=args.seed,
            requested=read_requested_callers(args.caller_file),
        )
        callers = [caller for caller in callers if caller not in completed]
        rows_by_caller = await load_rows(connection, args.task_date, callers)
        production = await load_production_results(connection, args.task_date, callers)
    finally:
        await connection.close()

    candidate_model = os.getenv("LLM_MODEL", "google/gemma-4-26B-A4B-it")
    candidate_client = ChatClient(
        api_key=os.getenv("LLM_API_KEY", ""),
        base_url=os.getenv("LLM_API_BASE", "http://120.245.159.46:10003/v1"),
        model=candidate_model,
        concurrency=args.concurrency,
        timeout=args.timeout,
        attempts=args.attempts,
    )
    audit_client = ChatClient(
        api_key=api_key,
        base_url=api_base,
        model=model,
        concurrency=args.concurrency,
        timeout=args.timeout,
        attempts=args.attempts,
        extra_body={"thinking": {"type": "disabled"}},
    )
    started = time.perf_counter()
    caller_semaphore = asyncio.Semaphore(args.caller_concurrency)

    async def run_one(caller: str) -> tuple[str, dict[str, Any] | None, Exception | None]:
        async with caller_semaphore:
            rows = rows_by_caller.get(caller, [])
            if not rows:
                return caller, None, ValueError("没有非空短信内容")
            try:
                result = await evaluate_caller(
                    caller,
                    rows,
                    production.get(caller),
                    candidate_client,
                    audit_client,
                    candidate_prompt,
                    audit_prompt,
                    sample_size=args.sample_size,
                    audit_max_sms=args.audit_max_sms,
                    audit_rounds=args.audit_rounds,
                    seed=args.seed,
                    include_content=args.include_content,
                )
                return caller, result, None
            except Exception as exc:  # 单个号码失败不能中断整个高成本评估
                return caller, None, exc

    tasks = [asyncio.create_task(run_one(caller)) for caller in callers]
    for index, completed_task in enumerate(asyncio.as_completed(tasks), 1):
        caller, result, error = await completed_task
        if error is not None:
            append_jsonl(error_path, {"caller": caller, "error": f"{type(error).__name__}: {error}"})
            print(f"[{index}/{len(callers)}] {caller}: ERROR {type(error).__name__}: {error}", file=sys.stderr)
            continue
        assert result is not None
        append_jsonl(result_path, result)
        results.append(result)
        if index % args.progress_every == 0 or index == len(callers):
            print(
                f"[{index}/{len(callers)}] latest={caller} "
                f"original={result['original_candidate']['label']} "
                f"stratified={result['stratified_candidate']['label']} "
                f"audit={result['audit_consensus']['label']}",
                flush=True,
            )

    summary = summarize(results)
    summary.update(
        {
            "task_date": args.task_date.isoformat(),
            "candidate_model": candidate_model,
            "audit_model": model,
            "sample_size": args.sample_size,
            "audit_max_sms": args.audit_max_sms,
            "audit_rounds": args.audit_rounds,
            "candidate_llm_calls": candidate_client.calls,
            "candidate_prompt_tokens": candidate_client.prompt_tokens,
            "candidate_completion_tokens": candidate_client.completion_tokens,
            "audit_llm_calls": audit_client.calls,
            "audit_prompt_tokens": audit_client.prompt_tokens,
            "audit_completion_tokens": audit_client.completion_tokens,
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        }
    )
    (args.output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_csv(args.output_dir / "comparison.csv", results)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    try:
        return asyncio.run(async_main(build_parser().parse_args()))
    except (ValueError, RuntimeError, OSError, asyncmy.MySQLError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
