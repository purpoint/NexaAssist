"""Local pgvector HNSW measurement against a DISPOSABLE PostgreSQL.

Not part of CI and separate from the offline benchmark in app.evaluation.support.
It times the real ``DocumentService.search`` path on clustered *synthetic*
vectors, not real embeddings, so it says nothing about relevance or live model
quality. This script drops and recreates the HNSW index and deletes every document
first, so it refuses to run unless DATABASE_URL has a local host and a database
name containing "bench".

    DATABASE_URL=postgresql+asyncpg://... PYTHONPATH=backend \
        python scripts/measure_hnsw.py --output tmp/hnsw
"""

import argparse
import asyncio
import json
import math
import os
import platform
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.models.document import EMBEDDING_DIMENSIONS as DIM
from app.services.document import DocumentService

SPACE, OTHER = "synthetic:clustered-v1", "synthetic:other-v1"
TOP_K, QUERIES, CLUSTERS, NOISE, SEED = 4, 300, 100, 0.35, 20260101
INDEX_DDL = (
    "CREATE INDEX ix_document_chunks_embedding ON document_chunks "
    "USING hnsw (embedding vector_cosine_ops)"
)


class StubEmbedder:
    """Returns the vector for a query id, so the real query path runs unchanged."""

    name, space_id = "stub", SPACE

    def __init__(self) -> None:
        self.vectors: dict[str, list[float]] = {}

    def embed_one(self, query: str) -> list[float]:
        return self.vectors[query]


def unit(a: np.ndarray) -> np.ndarray:
    return (a / np.linalg.norm(a, axis=1, keepdims=True)).astype(np.float32)


def sample(rng: np.random.Generator, centers: np.ndarray, n: int) -> np.ndarray:
    picks = centers[rng.integers(0, len(centers), n)]
    return unit(picks + NOISE * rng.standard_normal((n, DIM)) / math.sqrt(DIM))


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank, as in docs/evaluation.md."""
    ranked = sorted(values)
    return ranked[max(1, math.ceil(pct / 100 * len(ranked))) - 1]


async def load(engine, corpus: np.ndarray, target_share: float) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM documents"))
        await conn.execute(text("DROP INDEX IF EXISTS ix_document_chunks_embedding"))
        doc = uuid.uuid4()
        await conn.execute(
            text("INSERT INTO documents (id, title, content) VALUES (:i, 'synthetic', 'synthetic')"),
            {"i": doc},
        )
        rng = np.random.default_rng(SEED + 1)
        in_target = rng.random(len(corpus)) < target_share
        rows = [
            {"i": uuid.uuid4(), "d": doc, "o": n, "e": "[" + ",".join(map(str, v.tolist())) + "]",
             "s": SPACE if in_target[n] else OTHER}
            for n, v in enumerate(corpus)
        ]
        for start in range(0, len(rows), 2000):
            await conn.execute(
                text("INSERT INTO document_chunks (id, document_id, ordinal, content, embedding, "
                     "embedding_space) VALUES (:i, :d, :o, 'synthetic', CAST(:e AS vector), :s)"),
                rows[start:start + 2000],
            )
        started = time.perf_counter()
        await conn.execute(text(INDEX_DDL))
        await conn.execute(text("ANALYZE document_chunks"))
    return round(time.perf_counter() - started, 1), int(in_target.sum())


async def run(engine, svc, queries: list[str], ef_search: int, exact: bool) -> tuple[list, list[float], int]:
    calls = 0
    original = svc._retrieve_ranked

    async def counted(statement):
        nonlocal calls
        calls += 1
        return await original(statement)

    svc._retrieve_ranked = counted
    ids, millis = [], []
    async with engine.connect() as conn:
        session = AsyncSession(bind=conn)
        svc._session = session
        await conn.execute(text(f"SET hnsw.ef_search = {int(ef_search)}"))
        if exact:
            await conn.execute(text("SET enable_indexscan = off"))
        for q in queries[:10]:  # warm-up, not measured
            await svc.search(q, top_k=TOP_K)
        calls = 0
        for q in queries:
            t = time.perf_counter()
            hits = await svc.search(q, top_k=TOP_K)
            millis.append((time.perf_counter() - t) * 1000)
            ids.append([h.chunk_id for h in hits])
    svc._retrieve_ranked = original
    return ids, millis, calls


async def plan(engine, vector: list[float]) -> str:
    async with engine.connect() as conn:
        rows = await conn.execute(text(
            "EXPLAIN SELECT id FROM document_chunks WHERE embedding_space = :s "
            "ORDER BY embedding <=> CAST(:v AS vector) LIMIT 4"),
            {"s": SPACE, "v": "[" + ",".join(map(str, vector)) + "]"})
        return "\n".join(r[0] for r in rows)


async def scenario(engine, size: int, share: float, label: str) -> dict:
    rng = np.random.default_rng(SEED)
    centers = unit(rng.standard_normal((CLUSTERS, DIM)))
    corpus, queries = sample(rng, centers, size), sample(rng, centers, QUERIES)
    index_seconds, target_rows = await load(engine, corpus, share)
    embedder = StubEmbedder()
    names = [f"q{n}" for n in range(QUERIES)]
    embedder.vectors = {n: v.tolist() for n, v in zip(names, queries)}
    svc = DocumentService(None, embedder)  # session is swapped in by run()
    truth, exact_ms, _ = await run(engine, svc, names, 40, exact=True)
    result = {"scenario": label, "corpus_rows": size, "rows_in_target_space": target_rows,
              "index_build_and_analyze_seconds": index_seconds, "queries": QUERIES, "top_k": TOP_K,
              "exact_scan": {"p50_ms": percentile(exact_ms, 50), "p95_ms": percentile(exact_ms, 95)},
              "plan": await plan(engine, queries[0].tolist()), "hnsw": []}
    for ef in (40, 100, 200):
        ids, ms, calls = await run(engine, svc, names, ef, exact=False)
        overlap = [len(set(a) & set(b)) / TOP_K for a, b in zip(ids, truth)]
        result["hnsw"].append({
            "ef_search": ef, "recall_vs_exact": sum(overlap) / len(overlap),
            "p50_ms": percentile(ms, 50), "p95_ms": percentile(ms, 95),
            "queries_using_exact_fallback": calls - QUERIES,
            "queries_returning_fewer_than_k": sum(len(i) < TOP_K for i in ids)})
    return result


def require_disposable(url: str) -> None:
    parsed = urlparse(url)
    # A query string can override the host (``?host=...``), so any is rejected.
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.query or "bench" not in parsed.path:
        raise SystemExit("Refusing to run: DATABASE_URL must be local, have no query string, "
                         "and name a database containing 'bench'.")


async def main(output: Path, sizes: list[int]) -> None:
    url = os.environ["DATABASE_URL"]
    require_disposable(url)
    engine = create_async_engine(url)
    async with engine.connect() as conn:
        server = (await conn.execute(text("SELECT version()"))).scalar_one()
        ext = (await conn.execute(text("SELECT extversion FROM pg_extension WHERE extname='vector'"))).scalar_one()
    results = []
    for size in sizes:
        results.append(await scenario(engine, size, 1.0, "dense: every chunk in the queried space"))
        results.append(await scenario(engine, size, 0.02, "sparse: 2% of chunks in the queried space"))
    report = {
        "kind": "local pgvector HNSW measurement on synthetic clustered vectors; not live quality",
        "seed": SEED, "clusters": CLUSTERS, "dimensions": DIM,
        "index": "hnsw vector_cosine_ops, pgvector defaults (m=16, ef_construction=64)",
        "environment": {"postgres": server, "pgvector": ext, "machine": platform.platform(),
                        "python": platform.python_version()},
        "latency_note": "wall time of DocumentService.search on localhost, sequential, nearest-rank percentiles",
        "results": results}
    output.mkdir(parents=True, exist_ok=True)
    (output / "hnsw.json").write_text(json.dumps(report, indent=2) + "\n")
    lines = ["| Scenario | Rows | ef_search | Recall@4 vs exact | p50 ms | p95 ms | Fallback queries | Short results |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in results:
        lines.append(f"| {r['scenario'].split(':')[0]} exact scan | {r['corpus_rows']} | - | 1.000 | "
                     f"{r['exact_scan']['p50_ms']:.2f} | {r['exact_scan']['p95_ms']:.2f} | - | - |")
        for h in r["hnsw"]:
            lines.append(f"| {r['scenario'].split(':')[0]} HNSW | {r['corpus_rows']} | {h['ef_search']} | "
                         f"{h['recall_vs_exact']:.3f} | {h['p50_ms']:.2f} | {h['p95_ms']:.2f} | "
                         f"{h['queries_using_exact_fallback']} | {h['queries_returning_fewer_than_k']} |")
    (output / "hnsw.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("tmp/hnsw"))
    parser.add_argument("--sizes", type=int, nargs="+", default=[10000, 50000])
    args = parser.parse_args()
    asyncio.run(main(args.output, args.sizes))
