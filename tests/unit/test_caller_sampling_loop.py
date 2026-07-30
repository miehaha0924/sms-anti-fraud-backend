from datetime import datetime, timedelta

import pytest

from scripts.evaluate_caller_sampling_loop import (
    ContentItem,
    LLMResult,
    SMSRow,
    consensus,
    independent_audit_rows,
    stratified_samples,
    summarize,
    write_csv,
)


def _item(index: int, *, count: int = 1, risk: float = 0, uncertain: int = 0) -> ContentItem:
    item = ContentItem(key=str(index), content=f"内容{index}", count=count, risk_score=risk)
    if uncertain:
        item.labels["uncertain"] = uncertain
    item.first_time = datetime(2026, 7, 11, 10) + timedelta(minutes=index)
    return item


def _result(label: str, confidence: float = 0.9) -> LLMResult:
    return LLMResult(label, "正常信息", confidence, label, {})


def test_stratified_sampling_never_exceeds_twelve_and_keeps_risk_unknown_diversity():
    items = [_item(index, count=100 - index) for index in range(20)]
    items[10].risk_score = 20
    items[11].labels["uncertain"] = 5

    selected = stratified_samples(items, 12)

    assert len(selected) == 12
    assert len({item.key for item in selected}) == 12
    assert items[10].key in {item.key for item in selected}
    assert items[11].key in {item.key for item in selected}
    assert {item.strategy for item in selected} >= {"frequency", "risk", "unknown", "diversity", "temporal"}


def test_sampling_rejects_more_than_twelve():
    with pytest.raises(ValueError, match="1 到 12"):
        stratified_samples([_item(1)], 13)


def test_independent_audit_reads_more_than_candidate_limit_and_varies_by_round():
    rows = [
        SMSRow(
            id=index,
            caller="13800000000",
            callee=f"139{index:08d}",
            content=f"短信{index}",
            receive_time=datetime(2026, 7, 11, 10) + timedelta(seconds=index),
            content_hash=str(index),
            sms_label=None,
            sms_category=None,
            sms_reason_code=None,
            url_is_obfuscated=False,
            url_in_blacklist=False,
        )
        for index in range(100)
    ]

    first = independent_audit_rows(rows, 60, seed=1, round_index=0)
    second = independent_audit_rows(rows, 60, seed=1, round_index=1)

    assert len(first) == 60
    assert len(second) == 60
    assert {row.id for row in first} != {row.id for row in second}


def test_consensus_requires_a_strict_majority():
    stable = consensus([_result("spam_sender"), _result("spam_sender"), _result("normal_sender")])
    tied = consensus([_result("spam_sender"), _result("normal_sender")])

    assert stable.label == "spam_sender"
    assert stable.raw["agreement"] == pytest.approx(2 / 3, abs=0.001)
    assert tied.label == "uncertain"


def test_summary_reports_proxy_agreement_and_paired_direction():
    rows = [
        {
            "comparison": {
                "audit_decisive": True,
                "production_agrees_with_audit": True,
                "original_agrees_with_audit": False,
                "stratified_agrees_with_audit": True,
                "stratified_changed_label": True,
                "stratified_changed_to_audit": True,
                "stratified_changed_away_from_audit": False,
            }
        },
        {
            "comparison": {
                "audit_decisive": False,
                "production_agrees_with_audit": False,
                "original_agrees_with_audit": True,
                "stratified_agrees_with_audit": False,
                "stratified_changed_label": True,
                "stratified_changed_to_audit": False,
                "stratified_changed_away_from_audit": True,
            }
        },
    ]

    value = summarize(rows)

    assert value["proxy_agreement_all"] == {"production": 0.5, "original": 0.5, "stratified": 0.5}
    assert value["proxy_agreement_audit_decisive"] == {"production": 1.0, "original": 0.0, "stratified": 1.0}
    assert value["paired_changes"]["to_audit"] == 1


def test_csv_export_accepts_all_comparison_fields(tmp_path):
    output = tmp_path / "comparison.csv"
    write_csv(
        output,
        [
            {
                "caller": "13800000000",
                "profile": {"physical_sms_total": 3},
                "production": {"label": "normal_sender"},
                "original_candidate": {"label": "normal_sender"},
                "stratified_candidate": {"label": "uncertain"},
                "audit_consensus": {"label": "uncertain", "confidence": 0.5},
                "comparison": {
                    "audit_decisive": False,
                    "production_agrees_with_audit": True,
                    "original_agrees_with_audit": False,
                    "stratified_agrees_with_audit": True,
                    "stratified_changed_label": True,
                    "stratified_changed_to_audit": True,
                    "stratified_changed_away_from_audit": False,
                },
            }
        ],
    )

    assert "stratified_changed_label" in output.read_text(encoding="utf-8-sig")
