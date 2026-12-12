# NexaAssist

**Agentic customer support, built so every answer can be checked.**

[**Live demo**](https://nexa-assist-henna.vercel.app) · [API docs](https://nexaassist-backend-k0mn.onrender.com/docs) · [Architecture](docs/architecture.md)

NexaAssist takes an inbound customer message, works out what it is, and either
answers it from a knowledge base it can cite, hands it to a person, or declines
— and records enough about the decision that you can explain it afterwards.

The distinguishing constraint is that none of that is a black box. Every answer
carries its sources. Every escalation happened because a stated rule fired. A
support system that cannot say *why* it said something is one nobody can be
accountable for.

**Try it without an account.** Open the live demo, select the shipping question,
and choose **Ask the handbook**. The public demo searches four sample policy
sections in your browser and shows the passage used. It does not access customer
data or send messages to the support team.

Choose **Open connected workspace** to use the full backend with an issued API
key. The hosted backend can take a moment to wake after inactivity.

---

## How the connected workspace handles requests

Ask *"How long does standard shipping take?"* and you get the answer **from your
document**, with the passage it came from:

```
NexaAssist
Standard shipping takes 3 to 5 business days within the country
and 7 to 14 business days internationally.

▾ Sources  1                        Grounded in your knowledge base
  📄 Shipping and delivery
  │ Standard shipping takes 3 to 5 business days within the country
  │ and 7 to 14 business days internationally. Express shipping…
  Passage 1
```

Ask *"I want a refund for my order"* and policy stops the assistant resolving it
alone:

```
NexaAssist
I have passed this to a support agent, who will confirm the details with you.

● Human support requested
  This conversation has been handed to a support agent for review.
```

Ask something the documents do not cover and it declines rather than inventing
an answer.

---

## How it works

```
message
   │
   ├─ classify ─────────  six intents, with a confidence floor below which
   │                      nothing is dispatched on a guess
   │
   ├─ route ────────────  documented questions → knowledge base (pgvector)
   │                      account-specific ones → bounded agent loop
   │                      billing → documents first, agent for what they miss
   │
   ├─ answer ───────────  grounded strictly in retrieved passages; citations
   │                      are rebuilt from retrieval, never taken from the model
   │
   ├─ policy ───────────  deterministic rules decide escalation and refusal —
   │                      not the model's opinion of its own confidence
   │
   └─ record ───────────  trace, token cost, review item, conversation turn
```

Answers reach the client over HTTP or a WebSocket. Both run the **same
pipeline**, so a streamed answer is as grounded as a fetched one.

---

## Engineering decisions worth the words

**Every external dependency has a deterministic in-process twin.** No database,
no Redis, no provider key — the service still starts, serves, and reports
precisely which components are unconfigured. That is why the test suite runs
offline and a fresh clone runs at all.

**Citations are stored as snapshots, not foreign keys.** A citation is a claim
about what one answer was based on at one moment. Resolving a reference later
would show whatever the document says *now* and attribute it to an answer that
predates the edit. Provenance that changes under you is not provenance.

**Nothing migrates on boot.** Not at startup, not in the container, not on
`docker compose up`. Applying a migration is a decision about a database
somebody chose; a container that migrates on start makes that decision for them,
once per replica.

**You cannot stream a policy-checked answer token by token.** Policy can replace
a reply outright, so the pipeline completes before the first delta is sent. The
cost is time to first token; the alternative is a client watching an answer
retract itself.

**Errors report where a request was wrong, never what it contained.** A
malformed body carrying a customer's message — card number and all — comes back
as field paths only.

---

## Running it

```bash
NEXA_DB_PASSWORD=choose-anything-local docker compose up --build
```

Client on <http://127.0.0.1:15173>, API on <http://127.0.0.1:18000>. PostgreSQL
and Redis publish no ports — they exist for the backend, and a stray published
5432 beside the one you already run is how you write to the wrong database.

Migrations are explicit:

```bash
NEXA_DB_PASSWORD=... docker compose --profile migrate run --rm migrate
```

Without Docker, see [docs/development.md](docs/development.md).

---

## Tests

```bash
pytest
cd frontend && npm run test
```

Passes on a fresh clone with no infrastructure and no credentials. Tests needing
PostgreSQL, Redis or Docker skip themselves rather than fail. The suite blocks
outbound connections, so no test can reach a real provider — a guard that has
twice caught code trying to.

To run the gated ones:

```bash
createdb nexaassist_test && pytest
```

---

## Engineering evaluation

Open `/?evaluation=1` from the public handbook to inspect the recorded development
and held-out runs. The dashboard includes retrieval by category, incomplete
rankings, deterministic policy and citation checks, tool outcomes, and sanitized
span summaries. It can read an optional provider benchmark JSON file locally.

The benchmark contains 150 synthetic support messages, with 90 development cases
and 60 held-out cases. Each case has an expected intent and a scenario category.
The 69 retrieval cases also label one or more relevant passages from the same
18-passage handbook. The splits have distinct messages and share the handbook.
Provider-dependent labels are evaluated only when an operator runs a provider
benchmark. Local fixtures exercise the citation, tool, policy and escalation
contracts separately.

Run from the repository root after installing backend development dependencies.

```bash
PYTHONPATH=backend python -m app.evaluation.support --split development --output tmp/eval/development
PYTHONPATH=backend python -m app.evaluation.support --split held-out --semantic --output tmp/eval/held-out
```

Both commands write JSON and Markdown. `--semantic` loads the local
`BAAI/bge-small-en-v1.5` model, downloading it on first use when needed. The same
run scores the lexical, semantic, and reciprocal-rank fusion methods at the same
K. The deterministic regression test runs in the existing Python CI matrix.

The optional `--allow-provider-cost` mode runs the existing intent classifier with
Groq against synthetic inputs. It requires an explicit `GROQ_API_KEY` in the
process environment and writes a separate provider report. Model pricing comes
from `LLM_PRICING` when supplied. No provider measurements are bundled.

| Held-out retrieval at K=4 (25 queries) | Hit@4 | Recall@4 | MRR@4 |
| --- | ---: | ---: | ---: |
| Lexical hashing | 60.0% | 54.0% | 0.417 |
| BGE semantic | 100.0% | 100.0% | 0.973 |
| RRF hybrid | 88.0% | 86.0% | 0.697 |

The semantic run found all labeled passages on this corpus. The sample is small,
synthetic, and shares a handbook with development. Its rankings were computed
with exhaustive cosine similarity, so the latency and quality figures do not
measure database round trips or approximate pgvector HNSW search.

See [evaluation methodology and deployment notes](docs/evaluation.md).

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/` | FastAPI service — agent loop, retrieval, policy, realtime, observability |
| `frontend/` | React + TypeScript client; tests sit beside the components they cover |
| `tests/` | Backend suite. `db/`, `redis/`, `docker/` need real infrastructure |
| `docs/` | [overview](docs/overview.md) · [architecture](docs/architecture.md) · [API](docs/api.md) · [development](docs/development.md) · [milestones](docs/milestones.md) |
| `.github/` | Fast suites on every push; a second workflow for PostgreSQL, Redis and a built stack |
| `scripts/` | `scan-secrets.sh`, run by CI on pushes and pull requests |

---

## Stack

Python 3.11+ · FastAPI · SQLAlchemy 2.0 (async) · PostgreSQL 15+ with pgvector ·
Alembic · Redis · Groq · fastembed · React 18 · TypeScript · Vite · Docker ·
GitHub Actions

Deployed on Vercel (client), Render (API) and Neon (PostgreSQL).

---

## Known limitations

- The free-tier instance runs the **lexical** embedder, which
  needs shared vocabulary between question and document. Semantic retrieval needs
  more memory than 512 MB allows.
- **Retrieval performance is only measured locally.** The benchmark ranks by
  exact cosine. A separate manual run timed pgvector HNSW on synthetic vectors
  on one Apple Silicon Mac, with no real embeddings, concurrency or free-tier hardware. When
  few chunks match the active embedding space, the exact fallback makes searches
  as slow as an exact scan. Live-provider quality and cost remain unmeasured. See
  [evaluation notes](docs/evaluation.md#local-hnsw-measurement).
- **Not multi-tenant.** Authorization scopes resources to a subject, which is not
  the same thing.
- **Not a ticketing system of record.** It models tickets to act on them.
