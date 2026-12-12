"""Deterministic checks for the synthetic dataset and evaluation contracts."""

import pytest

from app.evaluation.support import (
    build_report,
    fuse_rankings,
    intent_scores,
    load_dataset,
    markdown,
)
from app.schemas.intent import IntentCategory


def test_dataset_covers_all_intents_without_reusing_cases_between_splits():
    _, development, _ = load_dataset("development")
    _, held_out, _ = load_dataset("held-out")
    assert len(development) == 90
    assert len(held_out) == 60
    assert {case.id for case in development}.isdisjoint(case.id for case in held_out)
    messages = [case.message.casefold() for case in development + held_out]
    assert len(set(messages)) == 150
    for split in (development, held_out):
        assert {case.intent for case in split} == set(IntentCategory)
        assert {case.category for case in split} >= {
            "retrieval", "multi-source", "paraphrase", "adversarial", "policy",
            "escalation", "tool", "refusal", "unsupported", "ambiguous",
        }


def test_failed_predictions_count_toward_intent_denominator():
    _, cases, _ = load_dataset("development")
    predictions = {case.id: case.intent for case in cases[1:]}
    scores = intent_scores(cases, predictions)
    assert scores["accuracy"]["numerator"] == 89
    assert scores["accuracy"]["denominator"] == 90
    assert scores["by_intent"]["billing"]["f1"] == pytest.approx(34 / 35)
    assert scores["macro_f1"] == pytest.approx((5 + 34 / 35) / 6)


def test_rank_fusion_rewards_agreement_and_handles_ties_by_id():
    assert fuse_rankings(["c", "b", "a"], ["c", "a", "b"]) == ["c", "a", "b"]


@pytest.mark.anyio
async def test_development_offline_regression():
    report = await build_report("development", 4, semantic=False, provider=False)
    lexical = report["retrieval"]["lexical"]
    assert lexical["queries"] == 44
    assert lexical["hit"]["numerator"] >= 36
    assert lexical["recall"] >= 0.76
    assert all(score["numerator"] == score["denominator"] for score in report["checks"].values())
    assert report["tool_outcomes"] == {"invalid_params": 2, "not_found": 1, "ok": 1}
    assert report["failures"] == []
    assert "Recall@K" in markdown(report)
