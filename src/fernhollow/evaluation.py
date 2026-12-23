"""A small, readable evaluation harness for the RAG pipeline.

It scores two things separately, because they fail for different reasons:

Retrieval (did we find the right document?)
- hit_rate@k: share of answerable questions where an expected document is in the top k.
- mrr: mean reciprocal rank of the first expected document.
- precision_at_k, recall_at_k, ndcg_at_k: document-level retrieval quality.

Answer (did we use it well?)
- keyword_coverage: share of the must-include words found in the answer.
- citation_rate: share of answerable questions whose answer cites at least one source.
- refusal_accuracy: share of out-of-scope questions answered with "I don't know".

Cost and speed (module 01: choosing a model)
- avg_prompt_tokens, avg_completion_tokens: from the model's usage report (0 for the stub).
- avg_latency_ms, p95_latency_ms: time per question, retrieval plus generation.

These are cheap, deterministic checks that run in CI with the stub model. Model-graded
metrics (groundedness, relevance) come in module 09 with Foundry evaluators.

Run it:  python -m fernhollow.evaluation --golden eval/golden.jsonl --out eval/results/stub.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings
from .factory import build_service
from .ingest import ingest
from .models import NO_ANSWER
from .rag import RagService


@dataclass
class GoldenItem:
    id: str
    question: str
    expected_docs: list[str]
    must_include: list[str] = field(default_factory=list)
    category: str = "answerable"


@dataclass
class ItemResult:
    id: str
    category: str
    retrieved_docs: list[str]
    hit: bool
    reciprocal_rank: float
    keyword_coverage: float
    cited: bool
    refused: bool
    answer: str
    latency_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    expected_docs: list[str] = field(default_factory=list)
    precision: float = 0.0
    recall: float = 0.0
    ndcg: float = 0.0


def load_golden(path: str | Path) -> list[GoldenItem]:
    items = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(GoldenItem(**json.loads(line)))
    return items


def is_refusal(answer: str) -> bool:
    lowered = answer.lower()
    return lowered.startswith("i don't know") or NO_ANSWER.lower() in lowered


def precision_at_k(retrieved: list[str], expected: list[str], k: int) -> float:
    """Share of k positions occupied by distinct relevant documents."""
    if k <= 0:
        raise ValueError("k must be at least 1")
    return len(set(retrieved[:k]) & set(expected)) / k


def recall_at_k(retrieved: list[str], expected: list[str], k: int) -> float:
    """Share of distinct expected documents found in the top k."""
    if k <= 0:
        raise ValueError("k must be at least 1")
    relevant = set(expected)
    return len(set(retrieved[:k]) & relevant) / len(relevant) if relevant else 1.0


def ndcg_at_k(retrieved: list[str], expected: list[str], k: int) -> float:
    """Binary relevance nDCG, counting each relevant document only once."""
    if k <= 0:
        raise ValueError("k must be at least 1")
    relevant = set(expected)
    if not relevant:
        return 1.0
    seen: set[str] = set()
    dcg = 0.0
    for position, doc in enumerate(retrieved[:k], start=1):
        if doc in relevant and doc not in seen:
            dcg += 1 / math.log2(position + 1)
            seen.add(doc)
    ideal = sum(1 / math.log2(position + 1) for position in range(1, min(len(relevant), k) + 1))
    return dcg / ideal


def score_item(item: GoldenItem, service: RagService) -> ItemResult:
    result = service.answer(item.question)
    docs = []
    for hit in result.hits:
        if hit.chunk.doc_id not in docs:
            docs.append(hit.chunk.doc_id)
    rank = next((i + 1 for i, d in enumerate(docs) if d in item.expected_docs), 0)
    answer_lower = result.text.lower()
    coverage = (
        sum(1 for word in item.must_include if word.lower() in answer_lower)
        / len(item.must_include)
        if item.must_include
        else 1.0
    )
    return ItemResult(
        id=item.id,
        category=item.category,
        retrieved_docs=docs,
        hit=rank > 0,
        reciprocal_rank=1.0 / rank if rank else 0.0,
        keyword_coverage=coverage,
        cited=bool(result.citations),
        refused=is_refusal(result.text),
        answer=result.text,
        expected_docs=item.expected_docs,
        precision=precision_at_k(docs, item.expected_docs, service.top_k),
        recall=recall_at_k(docs, item.expected_docs, service.top_k),
        ndcg=ndcg_at_k(docs, item.expected_docs, service.top_k),
        latency_ms=result.latency_ms,
        prompt_tokens=int(result.usage.get("prompt_tokens", 0) or 0),
        completion_tokens=int(result.usage.get("completion_tokens", 0) or 0),
    )


def summarise(results: list[ItemResult]) -> dict[str, float]:
    answerable = [r for r in results if r.category == "answerable"]
    out_of_scope = [r for r in results if r.category == "out_of_scope"]

    def mean(values: list[float]) -> float:
        return round(sum(values) / len(values), 3) if values else 0.0

    return {
        "questions": len(results),
        "hit_rate": mean([1.0 if r.hit else 0.0 for r in answerable]),
        "mrr": mean([r.reciprocal_rank for r in answerable]),
        "precision_at_k": mean([r.precision for r in answerable]),
        "recall_at_k": mean([r.recall for r in answerable]),
        "ndcg_at_k": mean([r.ndcg for r in answerable]),
        "keyword_coverage": mean([r.keyword_coverage for r in answerable]),
        "citation_rate": mean([1.0 if r.cited else 0.0 for r in answerable]),
        "refusal_accuracy": mean([1.0 if r.refused else 0.0 for r in out_of_scope]),
        "avg_prompt_tokens": mean([float(r.prompt_tokens) for r in results]),
        "avg_completion_tokens": mean([float(r.completion_tokens) for r in results]),
        "avg_latency_ms": mean([float(r.latency_ms) for r in results]),
        "p95_latency_ms": percentile([r.latency_ms for r in results], 95),
    }


def percentile(values: list[int], pct: int) -> int:
    """Nearest-rank percentile. Small and dependency-free; fine for a few dozen questions."""
    if not values:
        return 0
    ordered = sorted(values)
    rank = max(1, -(-pct * len(ordered) // 100))
    return ordered[rank - 1]


def run(golden: str, service: RagService) -> tuple[dict[str, float], list[ItemResult]]:
    results = [score_item(item, service) for item in load_golden(golden)]
    return summarise(results), results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate Fernhollow Assist.")
    parser.add_argument("--golden", default="eval/golden.jsonl")
    parser.add_argument("--out", default=None, help="Write a JSON report here")
    parser.add_argument("--ingest", action="store_true", help="Index data/docs first")
    parser.add_argument("--min-hit-rate", type=float, default=0.0)
    parser.add_argument("--min-ndcg", type=float, default=0.0)
    parser.add_argument("--min-refusal-accuracy", type=float, default=0.0)
    args = parser.parse_args(argv)
    if not 0 <= args.min_ndcg <= 1:
        parser.error("--min-ndcg must be between 0 and 1")

    settings = Settings.from_env()
    service = build_service(settings)
    if args.ingest or settings.search_provider == "memory":
        ingest(settings.data_dir, service.embedder, service.retriever)
    summary, results = run(args.golden, service)

    print(json.dumps(summary, indent=2))
    if args.out:
        report = {
            "run_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "profile": settings.profile,
            "llm_provider": settings.llm_provider,
            "search_provider": settings.search_provider,
            "model": getattr(service.chat, "model", getattr(service.chat, "chat_model", "")),
            "summary": summary,
            "items": [asdict(r) for r in results],
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    failed = []
    if summary["hit_rate"] < args.min_hit_rate:
        failed.append(f"hit_rate {summary['hit_rate']} < {args.min_hit_rate}")
    if summary["ndcg_at_k"] < args.min_ndcg:
        failed.append(f"ndcg_at_k {summary['ndcg_at_k']} < {args.min_ndcg}")
    if summary["refusal_accuracy"] < args.min_refusal_accuracy:
        failed.append(
            f"refusal_accuracy {summary['refusal_accuracy']} < {args.min_refusal_accuracy}"
        )
    if failed:
        print("EVAL GATE FAILED: " + "; ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
