"""Synthetic support benchmark with separate component and provider runs."""

import argparse
import asyncio
import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any

from pydantic import BaseModel, Field

from app.core.config import Settings
from app.evaluation.cases import EvalCase, build_suite
from app.evaluation.checks import FieldEquals
from app.evaluation.contracts import run_contracts
from app.evaluation.results import CheckOutcome, CheckResult
from app.evaluation.runner import EvaluationRunner
from app.evaluation.suites import run_all
from app.llm.factory import build_provider, config_from_settings
from app.llm.prompts import INTENT_PROMPT_VERSION
from app.observability.cost import PricingTable, UsageLedger
from app.observability.integration import traced_provider
from app.observability.tracer import InMemoryRecorder, Tracer
from app.rag.embeddings import (
    FASTEMBED_MODEL,
    EmbeddingProvider,
    FastEmbedProvider,
    HashingEmbeddingProvider,
)
from app.schemas.intent import IntentCategory
from app.services.intent import IntentService
from app.tools.results import ToolOutcome

DATA = Path(__file__).with_name("data")
SPLITS = ("development", "held-out")


class SupportCase(BaseModel):
    id: str = Field(min_length=1)
    intent: IntentCategory
    category: str = Field(min_length=1)
    relevant: tuple[str, ...]
    message: str = Field(min_length=1)


def load_dataset(split: str) -> tuple[dict[str, str], list[SupportCase], str]:
    if split not in SPLITS:
        raise ValueError(f"Unknown split {split!r}")
    handbook_path = DATA / "handbook.json"
    cases_path = DATA / f"{split}.tsv"
    handbook = json.loads(handbook_path.read_text(encoding="utf-8"))
    with cases_path.open(encoding="utf-8", newline="") as source:
        rows = csv.DictReader(source, delimiter="\t")
        cases = [
            SupportCase(**{**row, "relevant": tuple(filter(None, row["relevant"].split(",")))})
            for row in rows
        ]
    if not cases or len({case.id for case in cases}) != len(cases):
        raise ValueError("Dataset must have at least one case and unique IDs")
    for case in cases:
        if set(case.relevant) - handbook.keys() or len(set(case.relevant)) != len(case.relevant):
            raise ValueError(f"Invalid relevance labels in {case.id}")
    digest = hashlib.sha256(handbook_path.read_bytes() + b"\0" + cases_path.read_bytes())
    return handbook, cases, digest.hexdigest()


class CosineRanking:
    """Exhaustive ranking of this small corpus in one embedding space."""

    def __init__(self, embedder: EmbeddingProvider, handbook: dict[str, str]) -> None:
        self._embedder = embedder
        self._vectors = dict(zip(handbook, embedder.embed(list(handbook.values())), strict=True))
        lengths = {len(vector) for vector in self._vectors.values()}
        if len(lengths) != 1:
            raise ValueError("Corpus embeddings have inconsistent dimensions")

    def rank(self, query: str) -> list[str]:
        query_vector = self._embedder.embed_one(query)
        scores = {
            key: sum(q * v for q, v in zip(query_vector, vector, strict=True))
            / (math.hypot(*query_vector) * math.hypot(*vector))
            for key, vector in self._vectors.items()
        }
        return sorted(scores, key=lambda key: (-scores[key], key))


def fuse_rankings(*rankings: list[str]) -> list[str]:
    """Equal-weight reciprocal rank fusion in rank space, with k=60."""
    scores: Counter[str] = Counter()
    for ranking in rankings:
        for position, document in enumerate(ranking, start=1):
            scores[document] += 1 / (60 + position)
    return sorted(scores, key=lambda doc: (-scores[doc], doc))


class RetrievalTarget:
    def __init__(self, method: str, rankings: tuple[CosineRanking, ...], k: int) -> None:
        self.name = method
        self._rankings = rankings
        self._k = k
        self.results: dict[str, list[str]] = {}

    async def run(self, inputs: dict[str, Any]) -> list[str]:
        ranks = [ranker.rank(inputs["message"]) for ranker in self._rankings]
        result = (ranks[0] if len(ranks) == 1 else fuse_rankings(*ranks))[: self._k]
        self.results[inputs["id"]] = result
        return result


class RelevanceCheck:
    name = "retrieval_hit"

    def evaluate(self, case: EvalCase, output: list[str]) -> CheckResult:
        hit = bool(set(case.expectations["relevant"]).intersection(output))
        return CheckResult(
            check=self.name,
            outcome=CheckOutcome.PASSED if hit else CheckOutcome.FAILED,
            detail=None if hit else "No labeled passage appeared in the ranking.",
        )


def ratio(numerator: int, denominator: int) -> dict[str, Any]:
    return {
        "numerator": numerator, "denominator": denominator,
        "value": numerator / denominator if denominator else None,
    }


def latency(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "count": len(ordered),
        **{
            f"p{p}_ms": round(ordered[math.ceil(len(ordered) * p / 100) - 1], 3)
            if ordered else None
            for p in (50, 95)
        },
    }


def retrieval_scores(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "queries": len(rows),
        "hit": ratio(sum(row["recall"] > 0 for row in rows), len(rows)),
        "recall": mean(row["recall"] for row in rows),
        "mrr": mean(row["reciprocal_rank"] for row in rows),
    }


async def evaluate_retrieval(
    cases: list[SupportCase], target: RetrievalTarget
) -> dict[str, Any]:
    labeled = {case.id: case for case in cases if case.relevant}
    suite = build_suite(target.name, [
        {
            "id": case.id,
            "inputs": {"id": case.id, "message": case.message},
            "expectations": {"relevant": case.relevant},
        }
        for case in labeled.values()
    ])
    report = await EvaluationRunner(target, [RelevanceCheck()]).run(suite)
    rows = []
    for result in report.results:
        expected = labeled[result.case_id]
        ranked = target.results.get(result.case_id, [])
        relevant = set(expected.relevant)
        positions = [pos for pos, key in enumerate(ranked, 1) if key in relevant]
        rows.append({
            "id": expected.id, "category": expected.category, "intent": expected.intent,
            "expected": expected.relevant, "ranked": ranked, "error": result.error,
            "recall": len(positions) / len(relevant),
            "reciprocal_rank": 1 / positions[0] if positions else 0.0,
        })
    return {
        **retrieval_scores(rows),
        "by_category": {
            category: retrieval_scores([row for row in rows if row["category"] == category])
            for category in sorted({row["category"] for row in rows})
        },
        "latency": latency([row.duration_ms for row in report.results]),
        "failures": [row for row in rows if row["recall"] < 1.0],
    }


class IntentTarget:
    name = "intent"

    def __init__(self, service: IntentService) -> None:
        self._service = service
        self.predictions: dict[str, str] = {}

    async def run(self, inputs: dict[str, Any]) -> Any:
        result = await self._service.analyze(inputs["message"])
        self.predictions[inputs["id"]] = result.intent.value
        return result


def intent_scores(cases: list[SupportCase], predictions: dict[str, str]) -> dict[str, Any]:
    actual = Counter(case.intent for case in cases)
    predicted = Counter(predictions.get(case.id) for case in cases)
    correct = Counter(case.intent for case in cases if predictions.get(case.id) == case.intent)
    labels = {
        label.value: {
            "support": actual[label],
            "f1": 2 * correct[label] / (actual[label] + predicted[label])
            if actual[label] + predicted[label] else 0.0,
        }
        for label in IntentCategory
    }
    return {
        "accuracy": ratio(correct.total(), len(cases)),
        "macro_f1": mean(label["f1"] for label in labels.values()),
        "by_intent": labels,
    }


async def evaluate_intent(cases: list[SupportCase]) -> dict[str, Any]:
    settings = Settings(_env_file=None)
    if settings.llm_provider != "groq" or not settings.llm_api_key:
        raise ValueError("Provider mode requires GROQ_API_KEY in the process environment")
    recorder = InMemoryRecorder()
    ledger = UsageLedger()
    provider = traced_provider(
        build_provider(config_from_settings(settings)), Tracer(recorder),
        pricing=PricingTable.from_entries(settings.llm_pricing), ledger=ledger,
    )
    target = IntentTarget(IntentService(provider))
    suite = build_suite("intent", [
        {"id": case.id, "inputs": {"id": case.id, "message": case.message},
         "expectations": {"intent": case.intent}} for case in cases
    ])
    report = await EvaluationRunner(
        target, [FieldEquals("intent")], timeout_seconds=settings.llm_total_timeout_seconds + 1,
    ).run(suite)
    labels = {case.id: case for case in cases}
    return {
        "provider": settings.llm_provider, "model": settings.llm_model,
        "prompt_version": INTENT_PROMPT_VERSION,
        "intent": intent_scores(cases, target.predictions),
        "by_category": {
            category: intent_scores(
                [case for case in cases if case.category == category], target.predictions
            )["accuracy"]
            for category in sorted({case.category for case in cases})
        },
        "failures": [
            {"id": result.case_id, "expected": labels[result.case_id].intent,
             "actual": target.predictions.get(result.case_id), "error": result.error}
            for result in report.failing()
        ],
        "latency": latency([result.duration_ms for result in report.results]),
        "usage": {
            "input_tokens": ledger.input_tokens, "output_tokens": ledger.output_tokens,
            "reported_calls": sum(e.usage_reported for e in ledger.entries),
            "completed_calls": ledger.calls,
            "estimated_cost_usd": str(ledger.total_cost)
            if ledger.calls == len(cases) and ledger.fully_priced
            and all(e.usage_reported for e in ledger.entries)
            else None,
        },
        "traces": [
            {"name": span.name, "kind": span.kind, "status": span.status,
             "duration_ms": round(span.duration_ms, 3)}
            for span in recorder.spans[:20]
        ],
    }


async def build_report(split: str, k: int, *, semantic: bool, provider: bool) -> dict[str, Any]:
    handbook, cases, digest = load_dataset(split)
    report: dict[str, Any] = {
        "version": 1, "split": split, "dataset_sha256": digest, "cases": len(cases),
        "case_categories": dict(sorted(Counter(case.category for case in cases).items())),
        "mode": "provider" if provider else "offline",
    }
    if provider:
        return {**report, **await evaluate_intent(cases)}

    lexical = CosineRanking(HashingEmbeddingProvider(), handbook)
    rankings = {"lexical": (lexical,)}
    if semantic:
        embedded = CosineRanking(FastEmbedProvider(), handbook)
        rankings.update(semantic=(embedded,), hybrid=(lexical, embedded))
    retrieval = {
        name: await evaluate_retrieval(cases, RetrievalTarget(name, rankers, k))
        for name, rankers in rankings.items()
    }
    contracts, spans, outcomes = await run_contracts()
    suites = [*await run_all(), *contracts]
    return {
        **report, "k": k, "retrieval": retrieval,
        "semantic_model": FASTEMBED_MODEL if semantic else None,
        "checks": {suite.suite: ratio(suite.passed, suite.total) for suite in suites},
        "tool_execution": ratio(outcomes.count(ToolOutcome.OK), len(outcomes)),
        "tool_outcomes": dict(sorted(Counter(outcomes).items())),
        "traces": [
            {"name": span.name, "kind": span.kind, "status": span.status,
             "duration_ms": round(span.duration_ms, 3)}
            for span in spans
        ],
        "failures": [line for suite in suites for line in suite.describe_failures()],
    }


def markdown(report: dict[str, Any]) -> str:
    lines = ["# NexaAssist evaluation", "", f"Mode `{report['mode']}` · Split `{report['split']}`",
             "", f"Cases {report['cases']} · Dataset SHA-256 `{report['dataset_sha256']}`", ""]
    if report["mode"] == "offline":
        lines.extend(["## Retrieval", "", "| Method | Queries | Hit@K | Recall@K | MRR@K | p50 ms | p95 ms |",
                      "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
        for method, result in report["retrieval"].items():
            lines.append(
                f"| {method} | {result['queries']} | {result['hit']['value']:.3f} | "
                f"{result['recall']:.3f} | {result['mrr']:.3f} | "
                f"{result['latency']['p50_ms']} | {result['latency']['p95_ms']} |"
            )
        lines.extend(["", f"K = {report['k']}", "", "## Deterministic checks", ""])
        lines.extend(f"- {name} · {score['numerator']}/{score['denominator']}"
                     for name, score in report["checks"].items())
        tool = report["tool_execution"]
        lines.append(f"- Tool execution success · {tool['numerator']}/{tool['denominator']}")
        lines.extend(["", "## Retrieval by category", "",
                      "| Method | Category | Queries | Hit@K | Recall@K | MRR@K |",
                      "| --- | --- | ---: | ---: | ---: | ---: |"])
        for method, result in report["retrieval"].items():
            for category, row in result["by_category"].items():
                lines.append(
                    f"| {method} | {category} | {row['queries']} | {row['hit']['value']:.3f} | "
                    f"{row['recall']:.3f} | {row['mrr']:.3f} |"
                )
        lines.extend(["", "## Retrieval failures", ""])
        for method, result in report["retrieval"].items():
            for row in result["failures"]:
                lines.append(f"- {method} · {row['id']} · expected {', '.join(row['expected'])} · "
                             f"ranked {', '.join(row['ranked']) or 'none'}")
    else:
        intent = report["intent"]
        value = intent["accuracy"]
        lines.extend([f"Model `{report['model']}` · Prompt `{report['prompt_version']}`",
                      "", f"Intent accuracy {value['numerator']}/{value['denominator']}",
                      f"Macro F1 {intent['macro_f1']:.3f}", "", "## Intent by category", ""])
        lines.extend(f"- {name} · {value['numerator']}/{value['denominator']}"
                     for name, value in report["by_category"].items())
        lines.extend(["", "## Intent by label", "", "| Label | Support | F1 |", "| --- | ---: | ---: |"])
        lines.extend(f"| {name} | {row['support']} | {row['f1']:.3f} |"
                     for name, row in intent["by_intent"].items())
        usage = report["usage"]
        timing = report["latency"]
        cost = usage["estimated_cost_usd"] or "unavailable"
        lines.extend(["", "## Provider usage and latency", "",
                      f"- Input tokens · {usage['input_tokens']}",
                      f"- Output tokens · {usage['output_tokens']}",
                      f"- Usage reported · {usage['reported_calls']}/{usage['completed_calls']} completed calls",
                      f"- Estimated cost in USD · {cost}",
                      f"- p50 · {timing['p50_ms']} ms",
                      f"- p95 · {timing['p95_ms']} ms"])
    lines.extend(["", "## Check or provider failures", ""])
    lines.extend(f"- {failure}" for failure in report["failures"])
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=SPLITS, default="development")
    parser.add_argument("--k", type=int, choices=range(1, 19), default=4)
    parser.add_argument("--semantic", action="store_true", help="Load or download the local ONNX model")
    parser.add_argument("--allow-provider-cost", action="store_true", help="Run actual provider intent calls")
    parser.add_argument("--output", type=Path, required=True, help="Destination stem for JSON and Markdown")
    args = parser.parse_args()
    if args.semantic and args.allow_provider_cost:
        parser.error("Run offline and provider measurements separately")
    report = asyncio.run(build_report(
        args.split, args.k, semantic=args.semantic, provider=args.allow_provider_cost,
    ))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    args.output.with_suffix(".md").write_text(markdown(report), encoding="utf-8")


if __name__ == "__main__":
    main()
