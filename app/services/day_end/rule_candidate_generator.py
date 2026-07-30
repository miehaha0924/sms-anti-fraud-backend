from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.hasher import SIMHASH_DISTANCE_THRESHOLD, hamming_distance, simhash
from app.core.llm_client import LLMClient
from app.core.preprocessor import normalize_text
from app.core.rule_expression import (
    MAX_ALTERNATIVES_PER_GROUP,
    MAX_EXPRESSION_LENGTH,
    MAX_GROUPS,
    RuleExpressionError,
    validate_expression,
)
from app.models import CandidateRule, DayEndDiff
from config.settings import VALID_CATEGORIES, Settings, settings

_URL_RE = re.compile(r"https?://\S+", re.I)
_LONG_DIGITS_RE = re.compile(r"\d{5,}")
_MAX_SAMPLE_CONTENT_CHARS = 500


def _signature_text(content: str) -> str:
    """归一化 + 去掉 URL/长数字（手机号等每个号码各不相同），
    让同一模板但号码/链接不同的短信仍能被判定为同一签名。"""
    normalized = normalize_text(content) or ""
    normalized = _URL_RE.sub("", normalized)
    normalized = _LONG_DIGITS_RE.sub("", normalized)
    return normalized


@dataclass(slots=True)
class _DiffGroup:
    """一组内容近似（SimHash 距离在阈值内）且类别相同的 rule_miss diff。
    只对每个分组调用一次 LLM，而不是对每条 diff 各调用一次，用于压缩调用次数。"""

    category_hint: str | None
    contents: list[str]
    signature: int
    diff_ids: list[int] = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.diff_ids)


class RuleCandidateGenerator:
    """日终候选关键词规则生成。

    规则本身由 LLM 完成（读取当日 rule_miss 差异样本，生成多词表达式候选规则），
    随后立即做一次独立的格式研判（`validate_expression` / `_judge_payload`）；
    格式不合格时把报错信息带回给 LLM 重新生成（修复），超过重试次数仍不合格则
    落一条 `validation_status=rejected` 的候选记录用于人工排查，不进入模拟环节。

    为控制 LLM 调用次数：
    1. 调用前先按"类别 + 代表性短信 SimHash 近似度"对 rule_miss diff 分组去重，
       同一模板的批量号码只触发一次生成，结果映射回该组全部号码（`source_diff_ids`）。
    2. 按分组内号码数（影响面）从大到小排序，只对 Top N 个分组发起 LLM 调用，
       超出上限的分组直接跳过（不消耗调用次数），统计写入 `last_run_stats` 供观测。
    """

    def __init__(self, session: AsyncSession, llm_client: LLMClient, config: Settings = settings):
        self.session = session
        self.llm_client = llm_client
        self._prompt_tpl = config.prompts.rule_candidate
        self._repair_tpl = config.prompts.rule_candidate_repair
        self._llm_cfg = config.llm
        self.last_run_stats: dict = {}

    # ── 样本提取 ─────────────────────────────────────

    @staticmethod
    def _sample_contents(diff: DayEndDiff, limit: int = 3) -> list[str]:
        evidence = (diff.evidence_snapshot or {}).get("evidence") or {}
        contents: list[str] = []
        for bucket in ("top_contents", "top_similar_contents"):
            for item in evidence.get(bucket) or []:
                content = str(item.get("content") or "").strip()
                if content and content not in contents:
                    contents.append(content)
                if len(contents) >= limit:
                    break
            if len(contents) >= limit:
                break
        return contents

    @staticmethod
    def _format_contents(contents: list[str]) -> str:
        return "\n".join(
            f"  {index}. {content[:_MAX_SAMPLE_CONTENT_CHARS]}" for index, content in enumerate(contents, 1)
        ) or "  （无代表性短信）"

    # ── 调用前分组去重 + 限流 ─────────────────────────

    @classmethod
    def _group_diffs(cls, diffs: list[DayEndDiff]) -> list[_DiffGroup]:
        groups: list[_DiffGroup] = []
        for diff in diffs:
            if diff.diff_type != "rule_miss":
                continue
            contents = cls._sample_contents(diff)
            if not contents:
                continue
            category_hint = diff.llm_category
            signature = simhash(_signature_text(contents[0]))
            diff_id = diff.id

            target = next(
                (
                    group
                    for group in groups
                    if group.category_hint == category_hint
                    and hamming_distance(group.signature, signature) <= SIMHASH_DISTANCE_THRESHOLD
                ),
                None,
            )
            if target is None:
                groups.append(_DiffGroup(category_hint, contents, signature, [diff_id] if diff_id is not None else []))
            elif diff_id is not None:
                target.diff_ids.append(diff_id)
        return groups

    def _select_groups(self, groups: list[_DiffGroup]) -> tuple[list[_DiffGroup], list[_DiffGroup]]:
        max_groups = max(0, self._llm_cfg.rule_candidate_max_groups_per_day)
        ordered = sorted(groups, key=lambda group: group.size, reverse=True)
        return ordered[:max_groups], ordered[max_groups:]

    # ── prompt 构建 ──────────────────────────────────

    def _build_prompt(self, contents: list[str], category_hint: str | None) -> str:
        return self._prompt_tpl.format(
            max_length=MAX_EXPRESSION_LENGTH,
            max_groups=MAX_GROUPS,
            max_alternatives=MAX_ALTERNATIVES_PER_GROUP,
            categories="、".join(sorted(VALID_CATEGORIES)),
            sample_contents=self._format_contents(contents),
            category_hint=category_hint or "无明确参考类别，请结合样本内容判断",
        )

    def _build_repair_prompt(self, contents: list[str], previous_payload: dict, error_message: str) -> str:
        return self._repair_tpl.format(
            max_length=MAX_EXPRESSION_LENGTH,
            max_groups=MAX_GROUPS,
            max_alternatives=MAX_ALTERNATIVES_PER_GROUP,
            categories="、".join(sorted(VALID_CATEGORIES)),
            sample_contents=self._format_contents(contents),
            previous_payload=previous_payload,
            error_message=error_message,
        )

    # ── 格式研判（独立于 LLM 生成逻辑）────────────────

    @staticmethod
    def _judge_payload(data: dict) -> dict:
        """独立的候选规则格式研判：合法返回规范化 payload，不合法抛出 RuleExpressionError。"""
        category = str(data.get("category") or "").strip()
        keyword = str(data.get("keyword") or "").strip()
        if category not in VALID_CATEGORIES:
            raise RuleExpressionError(f"非法类别: {category!r}，必须是 {sorted(VALID_CATEGORIES)} 之一")
        validate_expression(keyword)
        try:
            weight = float(data.get("weight", 1.5))
        except (TypeError, ValueError) as exc:
            raise RuleExpressionError(f"weight 非法: {data.get('weight')!r}") from exc
        if not (0 < weight <= 10):
            raise RuleExpressionError(f"weight 超出合理范围(0,10]: {weight}")
        return {
            "category": category,
            "keyword": keyword,
            "weight": weight,
            "is_regex": False,
            "reason": str(data.get("reason") or ""),
        }

    # ── LLM 生成 + 修复循环 ───────────────────────────

    async def _generate_one(self, contents: list[str], category_hint: str | None) -> tuple[dict | None, dict]:
        attempts_log: list[dict] = []
        prompt = self._build_prompt(contents, category_hint)
        last_raw: dict = {}
        max_attempts = 1 + max(0, self._llm_cfg.rule_candidate_repair_attempts)
        for attempt in range(max_attempts):
            try:
                raw = await self.llm_client.complete(
                    prompt,
                    max_tokens=self._llm_cfg.rule_candidate_max_tokens,
                    attempts=self._llm_cfg.rule_candidate_attempts,
                )
            except Exception as exc:
                attempts_log.append({"attempt": attempt, "raw": last_raw, "error": f"LLM 调用失败: {exc}"})
                return None, {
                    "repair_attempts": attempt,
                    "attempts_log": attempts_log,
                    "rejected_raw": last_raw,
                    "llm_error": str(exc),
                }
            last_raw = raw
            try:
                payload = self._judge_payload(raw)
            except RuleExpressionError as exc:
                attempts_log.append({"attempt": attempt, "raw": raw, "error": str(exc)})
                prompt = self._build_repair_prompt(contents, raw, str(exc))
                continue
            return payload, {"repair_attempts": attempt, "attempts_log": attempts_log}
        return None, {
            "repair_attempts": max_attempts - 1,
            "attempts_log": attempts_log,
            "rejected_raw": last_raw,
        }

    # ── 主入口 ───────────────────────────────────────

    async def generate(self, task_date: date, diffs: list[DayEndDiff]) -> list[CandidateRule]:
        groups = self._group_diffs(diffs)
        selected, skipped = self._select_groups(groups)
        self.last_run_stats = {
            "rule_miss_diffs": sum(group.size for group in groups),
            "dedup_groups": len(groups),
            "llm_called_groups": len(selected),
            "skipped_groups_over_limit": len(skipped),
            "skipped_diffs_over_limit": sum(group.size for group in skipped),
        }

        candidates: list[CandidateRule] = []
        seen: set[tuple[str, str]] = set()
        for group in selected:
            payload, generation_meta = await self._generate_one(group.contents, group.category_hint)
            generation_meta["affected_diffs"] = group.size

            if payload is None:
                candidates.append(
                    CandidateRule(
                        task_date=task_date,
                        rule_type="keyword",
                        rule_payload=generation_meta.get("rejected_raw") or {},
                        generated_by="llm",
                        source_diff_ids=group.diff_ids,
                        validation_status="rejected",
                        simulation_result={"accepted": False, "error": "格式校验多次失败，已放弃修复", **generation_meta},
                    )
                )
                continue

            key = (payload["category"], payload["keyword"])
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                CandidateRule(
                    task_date=task_date,
                    rule_type="keyword",
                    rule_payload=payload,
                    generated_by="llm",
                    source_diff_ids=group.diff_ids,
                    validation_status="draft",
                    simulation_result={"format_check": "passed", **generation_meta},
                )
            )
        self.session.add_all(candidates)
        return candidates
