from dataclasses import replace
from datetime import date

from app.models import DayEndDiff
from app.services.day_end.rule_candidate_generator import RuleCandidateGenerator
from config.settings import settings


class FakeSession:
    """仅用于捕获 add_all 调用的最小 session 替身，不需要真实数据库。"""

    def __init__(self):
        self.added: list = []

    def add_all(self, items):
        self.added.extend(items)


class ScriptedLLM:
    """按顺序回放预设响应的假 LLM，用于验证"生成 -> 格式研判 -> 不合格则修复"流程。"""

    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def complete(self, prompt: str, *, max_tokens=None, attempts=3, **kwargs) -> dict:
        self.prompts.append(prompt)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _diff(*, diff_id: int, category: str, content: str) -> DayEndDiff:
    return DayEndDiff(
        id=diff_id,
        task_date=date(2026, 6, 1),
        caller="13800000000",
        rule_label="normal_sender",
        rule_category="正常信息",
        rule_reason="规则未命中",
        llm_label="spam_sender",
        llm_category=category,
        llm_confidence=0.9,
        llm_reason="LLM 判定为垃圾",
        diff_type="rule_miss",
        miss_reason="keyword_missing",
        evidence_snapshot={"evidence": {"top_contents": [{"content": content, "count": 5}]}},
    )


def _fast_config(repair_attempts: int = 2, max_groups: int = 20):
    return replace(
        settings,
        llm=replace(
            settings.llm,
            rule_candidate_repair_attempts=repair_attempts,
            rule_candidate_max_groups_per_day=max_groups,
        ),
    )


async def test_generate_accepts_valid_llm_output_on_first_try():
    llm = ScriptedLLM([{"category": "骚扰催收", "keyword": "(本金|欠款)&(结清|减免)", "weight": 2.0, "reason": "催收组合"}])
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    diffs = [_diff(diff_id=1, category="骚扰催收", content="本金结清请尽快处理")]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(llm.prompts) == 1
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.generated_by == "llm"
    assert candidate.validation_status == "draft"
    assert candidate.rule_payload == {
        "category": "骚扰催收",
        "keyword": "(本金|欠款)&(结清|减免)",
        "weight": 2.0,
        "is_regex": False,
        "reason": "催收组合",
    }
    assert candidate.simulation_result["repair_attempts"] == 0
    assert candidate.source_diff_ids == [1]


async def test_generate_truncates_long_sample_content_in_prompt():
    llm = ScriptedLLM([{"category": "骚扰催收", "keyword": "本金", "weight": 2.0}])
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    long_content = "本金" + ("很长" * 400)

    await generator.generate(date(2026, 6, 1), [_diff(diff_id=101, category="骚扰催收", content=long_content)])

    assert long_content not in llm.prompts[0]
    assert long_content[:500] in llm.prompts[0]


async def test_generate_repairs_malformed_expression_and_then_succeeds():
    llm = ScriptedLLM(
        [
            {"category": "骚扰催收", "keyword": "(本金|欠款", "weight": 2.0, "reason": "括号未闭合"},
            {"category": "骚扰催收", "keyword": "(本金|欠款)&(结清|减免)", "weight": 2.0, "reason": "已修复"},
        ]
    )
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    diffs = [_diff(diff_id=2, category="骚扰催收", content="本金结清请尽快处理")]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(llm.prompts) == 2
    assert "格式校验报错信息" in llm.prompts[1] or "括号不匹配" in llm.prompts[1]
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.validation_status == "draft"
    assert candidate.rule_payload["keyword"] == "(本金|欠款)&(结清|减免)"
    assert candidate.simulation_result["repair_attempts"] == 1
    assert len(candidate.simulation_result["attempts_log"]) == 1


async def test_generate_rejects_after_exhausting_repair_attempts():
    llm = ScriptedLLM(
        [
            {"category": "骚扰催收", "keyword": "(本金|欠款", "weight": 2.0, "reason": "错误1"},
            {"category": "骚扰催收", "keyword": "本金&", "weight": 2.0, "reason": "错误2"},
        ]
    )
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config(repair_attempts=1))
    diffs = [_diff(diff_id=3, category="骚扰催收", content="本金结清请尽快处理")]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(llm.prompts) == 2  # 1 次初始 + 1 次修复重试，之后放弃
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.validation_status == "rejected"
    assert candidate.simulation_result["accepted"] is False
    assert len(candidate.simulation_result["attempts_log"]) == 2


async def test_generate_rejects_invalid_category_and_out_of_range_weight():
    llm = ScriptedLLM(
        [
            {"category": "不存在的类别", "keyword": "本金", "weight": 2.0},
            {"category": "骚扰催收", "keyword": "本金", "weight": 99},
        ]
    )
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config(repair_attempts=1))
    diffs = [_diff(diff_id=4, category="骚扰催收", content="本金结清请尽快处理")]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert candidates[0].validation_status == "rejected"


async def test_generate_rejects_failed_llm_group_and_continues():
    llm = ScriptedLLM(
        [
            RuntimeError("502"),
            {"category": "骚扰催收", "keyword": "本金", "weight": 2.0},
        ]
    )
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    diffs = [
        _diff(diff_id=40, category="骚扰催收", content="本金结清请尽快处理"),
        _diff(diff_id=41, category="骚扰催收", content="低息贷款秒批到账"),
    ]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(candidates) == 2
    assert candidates[0].validation_status == "rejected"
    assert candidates[0].simulation_result["llm_error"] == "502"
    assert candidates[1].validation_status == "draft"


async def test_generate_skips_diffs_that_are_not_rule_miss():
    llm = ScriptedLLM([])
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    diff = _diff(diff_id=5, category="骚扰催收", content="本金结清")
    diff.diff_type = "consistent"

    candidates = await generator.generate(date(2026, 6, 1), [diff])

    assert candidates == []
    assert llm.prompts == []


async def test_generate_deduplicates_identical_category_and_keyword():
    # 这两条内容的 SimHash 距离超过分组阈值（相差较大，不会被预先分组去重），
    # 因此仍会各触发一次 LLM 调用；这里验证的是"生成结果恰好相同时"的事后去重保护。
    llm = ScriptedLLM(
        [
            {"category": "骚扰催收", "keyword": "本金", "weight": 2.0},
            {"category": "骚扰催收", "keyword": "本金", "weight": 2.0},
        ]
    )
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    diffs = [
        _diff(diff_id=6, category="骚扰催收", content="本金结清请尽快处理"),
        _diff(diff_id=7, category="骚扰催收", content="本金结清请尽快处理2"),
    ]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(llm.prompts) == 2  # 两条内容差异较大，各自成组，各触发一次调用
    assert len(candidates) == 1


async def test_generate_groups_near_duplicate_contents_into_a_single_llm_call():
    """方案1：调用前按“类别 + 代表性短信近似度”分组，同一模板只调用一次 LLM。"""
    llm = ScriptedLLM([{"category": "非法服务与违禁品", "keyword": "(出具|代开)&(增值税|发票)", "weight": 3.0}])
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config())
    diffs = [
        _diff(diff_id=10, category="非法服务与违禁品", content="专用发票可开可查联系13800000001"),
        _diff(diff_id=11, category="非法服务与违禁品", content="专用发票可开可查联系13900000002"),
        _diff(diff_id=12, category="非法服务与违禁品", content="专用发票可开可查联系13700000003"),
    ]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(llm.prompts) == 1  # 号码不同但模板相同，三条 diff 只触发一次调用
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.source_diff_ids == [10, 11, 12]
    assert candidate.simulation_result["affected_diffs"] == 3


async def test_generate_only_calls_llm_for_top_n_largest_groups_and_reports_stats():
    """方案2：按分组影响面（号码数）从大到小排序，只对 Top N 分组发起调用，超出上限的分组直接跳过。"""
    llm = ScriptedLLM(
        [
            {"category": "骚扰催收", "keyword": "(出具|代开)&(增值税|发票)", "weight": 3.0},  # 命中模板 A（3 个号码）
            {"category": "骚扰催收", "keyword": "(低息|无抵押)&(贷款|放款)", "weight": 2.5},  # 命中模板 B（2 个号码）
        ]
    )
    generator = RuleCandidateGenerator(FakeSession(), llm, config=_fast_config(max_groups=2))
    diffs = [
        _diff(diff_id=20, category="骚扰催收", content="专用发票可开可查联系13800000001"),  # A
        _diff(diff_id=21, category="骚扰催收", content="低息贷款秒批到账联系13800000004"),  # B
        _diff(diff_id=22, category="骚扰催收", content="同城交友速配请点击链接查看资料"),  # C（单条）
        _diff(diff_id=23, category="骚扰催收", content="棋牌下注体验金到账领取地址如下"),  # D（单条）
        _diff(diff_id=24, category="骚扰催收", content="专用发票可开可查联系13900000002"),  # A
        _diff(diff_id=25, category="骚扰催收", content="低息贷款秒批到账联系13900000005"),  # B
        _diff(diff_id=26, category="骚扰催收", content="专用发票可开可查联系13700000003"),  # A
    ]

    candidates = await generator.generate(date(2026, 6, 1), diffs)

    assert len(llm.prompts) == 2  # 4 个分组去重后，只对最大的 2 个（A=3, B=2）调用
    assert generator.last_run_stats == {
        "rule_miss_diffs": 7,
        "dedup_groups": 4,
        "llm_called_groups": 2,
        "skipped_groups_over_limit": 2,
        "skipped_diffs_over_limit": 2,  # C、D 各 1 条号码，未触发 LLM 调用
    }
    assert len(candidates) == 2
    all_source_ids = sorted(sum((candidate.source_diff_ids for candidate in candidates), []))
    assert all_source_ids == [20, 21, 24, 25, 26]  # A 组(20,24,26) + B 组(21,25)，不含 C(22)/D(23)
