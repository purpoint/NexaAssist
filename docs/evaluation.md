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
