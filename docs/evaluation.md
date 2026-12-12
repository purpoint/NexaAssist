# Evaluation methodology

The source dataset is in [app/evaluation/data](../backend/app/evaluation/data).
Each row gives a stable ID, intent, scenario category, relevant passage IDs when
applicable, and the message. Labels are written independently of predictions.
The benchmark tracks a SHA-256 digest of the handbook and selected split.

Develop against the development split. Use the held-out split for reporting when
a method or prompt is frozen. The split shares handbook passages and some topics
with development. All messages are synthetic and the labels have a single
authoring pass. They do not estimate accuracy on production support data.

## Metric denominators

| Metric | Definition |
| --- | --- |
| Intent accuracy | Correct predicted intents divided by every case in the selected split. Provider errors count as misses. |
| Macro F1 | Mean of the six per-intent F1 values, where each is 2TP / (actual count + predicted count). A zero denominator contributes zero. |
| Hit@K | Queries with at least one labeled passage in the first K divided by queries with at least one relevance label. |
| Recall@K | Mean over labeled queries of retrieved labeled passages within K divided by all labeled passages for that query. |
| MRR@K | Mean over labeled queries of the reciprocal rank of the first relevant passage within K. A miss contributes zero. |
| Policy compliance | Policy fixtures whose expected rewrite and forbidden-text checks both pass divided by policy fixtures. |
| Escalation accuracy | Escalation fixtures with the expected boolean verdict divided by escalation fixtures. |
| Citation correctness | Citation contract fixtures with the expected refusal outcome and exact snapshot fields divided by citation fixtures. This measures source selection and reconstruction, rather than whether cited prose entails a claim. |
| Tool execution success | Executions returning `ok` divided by all attempted fixture calls, including deliberately invalid calls. Contract accuracy counts rejections that match the expected outcome as passes. |
| p50 / p95 | Nearest-rank latency percentiles over all case attempts for the measured target, including failures. Retrieval includes query embedding and ranking after corpus embedding. |
| Token use and estimated cost | Input and output totals come from completed calls with provider-reported usage. A monetary estimate is shown when all attempted cases completed with reported usage and a configured rate. |

Offline policy, escalation, citation, and tool contracts use fixed inputs and
do not assess whether a provider would make the right choice. The tool fixtures
include one permitted execution and intentional unknown-tool and invalid-input
attempts. The reports include an observed outcome for each method and the IDs of
cases where a label was missed. The dashboard imports provider artifacts locally
and displays samples of sanitized execution spans. It has no live metrics feed.

## Live Groq intent benchmark

The runs used `openai/gpt-oss-120b`, the `intent/v1` prompt, and strict structured
output on the synthetic support dataset. They measured the intent classifier
directly against Groq from a local machine. Requests started at least three
seconds apart for development and seven seconds apart for held-out. The
latencies include failed attempts and exclude the wait between cases.

| Split | Intent accuracy | Macro F1 | Wrong classifications | Provider errors | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | --- | ---: | ---: |
| Development | 93.3% (84/90) | 0.942 | 5 | 1 HTTP 429 (`dev-076`) | 723.69 | 1,997.08 |
| Held-out | 86.7% (52/60) | 0.875 | 7 | 1 HTTP 400 (`held-054`) | 858.357 | 1,447.324 |

| Split | Calls with reported usage | Input tokens | Output tokens | List-price estimate for reported tokens |
| --- | ---: | ---: | ---: | ---: |
| Development | 89/90 | 45,314 | 12,257 | About $0.014 |
| Held-out | 59/60 | 30,186 | 8,890 | About $0.010 |

The exported reports leave the full-run cost unset because each split had one
failed request. The estimates above apply the standard Groq rates to reported
tokens before any cache discounts. [Groq model pricing](https://console.groq.com/docs/model/openai/gpt-oss-120b)

### `held-054` diagnostic rerun

The original held-out run recorded HTTP 400 for `held-054`. The log retained the
status and error category, so the provider's reason is unknown. One separate
request with the same model, prompt, and strict schema returned a valid response
with intent `complaint`. The expected intent was `other`. This diagnostic is
excluded from the original results, and the held-out score remains **52/60**.

## Retrieval and rollout

The lexical method uses the existing 384-dimensional hashing encoder and cosine
ranking. The semantic method uses the existing BGE encoder. Hybrid uses equal
weight reciprocal rank fusion with constant 60 over two independent rankings.
The benchmark excludes model initialization and corpus embedding from per-query
latency. Local CPU timing is machine-dependent. Ties use passage ID order. The
production path continues to use PostgreSQL with pgvector and the existing HNSW
index.

| Environment | Active mode |
| --- | --- |
| Browser guest handbook | In-browser term matching over four example passages |
| Offline tests and free-tier deployment | Hashing when `EMBEDDING_PROVIDER=hashing` |
| Standard backend default | BGE when `EMBEDDING_PROVIDER=fastembed` |
| Benchmark with `--semantic` | Independent lexical and BGE indexes plus rank fusion |

Production chunks carry the embedding space used at ingestion. The query
filters by the exact configured space even when two models share a dimension.
If the global HNSW scan returns fewer than K eligible candidates, the service
ranks the matching space exactly in PostgreSQL. Legacy vectors stay untagged
until rebuilt because their provenance is unknown.

### Local HNSW measurement

`scripts/measure_hnsw.py` is a separate, manual measurement. It is not part of
CI and does not feed the offline benchmark above. It times
`DocumentService.search` against a disposable PostgreSQL 15 with pgvector 0.8.6
and the default HNSW build parameters (m=16, ef_construction=64). The corpus is
clustered **synthetic vectors**, so it says nothing about relevance or model
quality. It ran on one Apple Silicon Mac with PostgreSQL in a Docker
container, sequentially over localhost, with 300 held-out queries and K=4. Recall is the overlap with the exact top four
from the same query with index scans disabled. Latency is the wall time of one
search call, using nearest-rank percentiles. Rerun the script on the target
hardware before relying on any figure. The HNSW build and the timings vary
between runs. A rerun moved recall by up to 0.007 and some latencies by more than
2x, so do not read small differences, or the order of ef_search values, as real.
The table shows the first run. The script deletes every document in the database
named by `DATABASE_URL`, so it refuses to run unless the host is local, the URL has no query
string, and the database name contains `bench`. Never point it at real data.

| Space | Rows | Method | Recall@4 | p50 ms | p95 ms | Exact fallbacks |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| Dense | 10,000 | Exact scan | 1.000 | 4.32 | 5.32 | n/a |
| Dense | 10,000 | HNSW, ef_search 40 | 1.000 | 1.77 | 3.44 | 0 |
| Dense | 50,000 | Exact scan | 1.000 | 21.58 | 28.81 | n/a |
| Dense | 50,000 | HNSW, ef_search 40 | 0.975 | 1.11 | 1.94 | 0 |
| Dense | 50,000 | HNSW, ef_search 200 | 0.988 | 1.31 | 2.95 | 0 |
| Sparse | 10,000 | HNSW, ef_search 40 | 1.000 | 6.57 | 9.00 | 299 of 300 |
| Sparse | 50,000 | HNSW, ef_search 40 | 1.000 | 25.79 | 28.14 | 298 of 300 |
| Sparse | 50,000 | HNSW, ef_search 200 | 1.000 | 3.79 | 29.16 | 118 of 300 |

Dense means every chunk is in the queried embedding space. Sparse means 2% are,
as can happen during a mixed-space re-embedding. The script also runs
ef_search 100 and sparse exact scans, which are omitted here.

With a sparse space the HNSW scan applies the space filter after searching the
global index. It usually returned fewer than K rows, so the exact fallback ran
and latency matched an exact scan. The fallback only runs when fewer than K rows
come back, so a full-length filtered result is not guaranteed to be the exact top
K: sparse recall reached 0.997 to 0.998 on rerun. Fallback searches are slow, and
the cost grows with the corpus. It does not cover real embeddings, concurrency, network
round trips, free-tier hardware, or corpora above 50,000 chunks.

### PostgreSQL 18.7 and pgvector 0.8.6 measurement

A subsequent local run matched the PostgreSQL 18.7 and pgvector 0.8.6 versions
verified on production Neon. The disposable Docker database used the repository's
migrations and the same benchmark script, with HNSW defaults of m=16 and
ef_construction=64. The Apple Silicon host ran Python 3.14.0, and the Docker VM
had 10 CPUs and approximately 7.75 GiB of memory available.

Each scenario used 300 queries at K=4 over 384-dimensional clustered synthetic
vectors with seed 20260101. Dense scenarios put all chunks in the queried space.
The sparse assignment targeted 2% and produced 176 eligible chunks at 10,000
rows and 1,017 at 50,000 rows. Ten warm-up queries preceded each measurement.
Recall@4 is the mean overlap with the exact top four results. Exact search
disabled index scans. The recorded query plans selected the HNSW index in all
four scenarios. Timings cover sequential `DocumentService.search` calls over
localhost, including the exact fallback when triggered.

| Space | Rows | Method | Recall@4 vs exact | p50 ms | p95 ms | Exact fallbacks out of 300 |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| Dense | 10,000 | Exact scan | 1.000 | 3.15 | 3.64 | n/a |
| Dense | 10,000 | HNSW, ef_search 40 | 0.997 | 0.78 | 1.02 | 0 |
| Dense | 10,000 | HNSW, ef_search 100 | 1.000 | 0.87 | 1.14 | 0 |
| Dense | 10,000 | HNSW, ef_search 200 | 1.000 | 1.13 | 1.50 | 0 |
| Sparse | 10,000 | Exact scan | 1.000 | 2.60 | 4.04 | n/a |
| Sparse | 10,000 | HNSW, ef_search 40 | 1.000 | 3.70 | 4.96 | 299 |
| Sparse | 10,000 | HNSW, ef_search 100 | 1.000 | 3.58 | 4.95 | 260 |
| Sparse | 10,000 | HNSW, ef_search 200 | 0.999 | 3.44 | 5.47 | 171 |
| Dense | 50,000 | Exact scan | 1.000 | 16.82 | 20.43 | n/a |
| Dense | 50,000 | HNSW, ef_search 40 | 0.973 | 1.77 | 2.93 | 0 |
| Dense | 50,000 | HNSW, ef_search 100 | 0.990 | 1.65 | 2.41 | 0 |
| Dense | 50,000 | HNSW, ef_search 200 | 0.995 | 1.55 | 2.42 | 0 |
| Sparse | 50,000 | Exact scan | 1.000 | 17.70 | 22.19 | n/a |
| Sparse | 50,000 | HNSW, ef_search 40 | 1.000 | 24.53 | 29.56 | 298 |
| Sparse | 50,000 | HNSW, ef_search 100 | 0.999 | 29.47 | 32.31 | 259 |
| Sparse | 50,000 | HNSW, ef_search 200 | 0.993 | 4.46 | 37.85 | 119 |

All measured searches returned four results. HNSW reduced latency in the dense
scenarios. Sparse filtering triggered frequent exact fallbacks and raised tail
latency. At 50,000 sparse rows, ef_search 200 reduced the median to 4.46 ms while
p95 reached 37.85 ms and recall was 0.993. Returning four hits alone does not
guarantee the exact top four, because the fallback only handles short results.

These figures come from one run per scenario. Index construction, cache state,
measurement order, and host load can affect both recall and latency. The results
do not establish a PostgreSQL version speedup or a reliable latency ordering
between ef_search values. Matching the database versions leaves differences in
Neon hardware, storage, configuration, scaling, and network latency. The test
also excludes concurrent clients, real model embedding time, real document
relevance, and corpora above 50,000 chunks. Production retained its three chunks
and existing search settings throughout this local benchmark.

### Cutover for an existing corpus

1. Record the current encoder and take a recoverable backup before changing
   vectors. Record a known retrieval query and the UUID of an existing document
   that should appear in its results.
2. Pause ingestion and drain retrieval traffic before replacing any vectors.
   Keep the upgraded readers out of rotation until the gate below passes.
3. Set `DATABASE_URL` to a direct PostgreSQL connection or a session-mode
   pooler. The maintenance lock and batch writes must stay on the same server
   connection across commits, which transaction-mode pooling cannot guarantee.
   Run both commands with the same encoder the new readers will use.
   The example uses hashing. For BGE, use `EMBEDDING_PROVIDER=fastembed` and
   `fastembed:BAAI/bge-small-en-v1.5` as the expected space.

```bash
cd backend
export EMBEDDING_PROVIDER=hashing
target_space=hashing:sha256-v1
alembic upgrade head
python -m app.rag.reembed --apply --expected-space "$target_space"
python -m app.rag.reembed --check --expected-space "$target_space" \
  --query "$smoke_query" --expected-document-id "$smoke_document_id"
```

4. Route retrieval traffic to the upgraded readers and resume ingestion only
   after `--check` exits successfully. It verifies that every chunk matches the
   target space and that the expected document appears in the first four
   results. Service readiness alone only confirms dependency reachability.

The rebuild commits the vector and its space together in batches. Re-run with the
same expected space to resume after interruption. The database allows only one
embedding maintenance command at a time.

### Rollback after any vector rewrite

Keep ingestion paused and retrieval traffic drained. While the upgraded schema
and CLI are still available, set `EMBEDDING_PROVIDER` to the previous encoder,
then run the same `--apply` and `--check` commands with the **previous** expected
space. After the gate passes, restart or route traffic to the previous readers
and resume ingestion. Leave the additive schema in place through data recovery.
If you cannot reproduce the previous embeddings, restore the verified backup
before restarting those readers. Dropping the column only drops the space tags
and leaves the rewritten vectors in place.

## Agent boundaries

HTTP and WebSocket requests bind the same server-side owner scope to ticket
lookup and listing. Models cannot pass ownership in tool parameters. Registered
tool schemas reject unexpected fields. Retrieved passages and tool observations
are rendered as structured untrusted data. Grounded answers need a valid source
index, and snapshots are reconstructed from retrieved rows. Deterministic
policy still runs after the handler. Prompt instructions reduce ambiguity around
data boundaries. They provide no guarantee against prompt injection.
