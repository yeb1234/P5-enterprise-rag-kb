# P5 — Enterprise Knowledge Base & RAG Q&A

<p align="center">
  <a href="README.md">中文</a> · <a href="README.en.md">English</a> · <a href="docs/reports/review/architecture-review.md">Architecture</a> · <a href="docs/README.md">Docs index</a>
</p>

**A multi-department enterprise knowledge base: document ingestion → parsing and chunking → retrieval and reranking → grounded answers with citations. Permissions, audit, graceful degradation and evaluation stay on the main path.**

![version](https://img.shields.io/badge/version-v1.8.0-2563EB?style=flat-square)
![tests](https://img.shields.io/badge/tests-702%20passed-16A34A?style=flat-square)
![python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white)

<p align="center">
  <img src="docs/assets/webapp-dashboard.png" width="920" alt="P5 webapp dashboard">
</p>
<p align="center"><sub>The webapp dashboard: documents, Q&A, tasks, evaluation, audit and system boundaries in one place (real local run, demo data).</sub></p>

## Overview

P5 is a runnable enterprise knowledge base / RAG system. It covers the full loop from document upload to answer citation tracing: upload, parsing, chunking, permission filtering, hybrid retrieval, reranking, generation, citations, audit, cache recovery, evaluation and an external tool endpoint. Each part has code, database tables and tests behind it.

Two runtime shapes are provided:

- **Single-process webapp slice** — `backend/webapp/` runs the complete UI in one process, intended for quick demos and end-to-end debugging.
- **Full service stack** — `frontend/` + `docker/nginx/` + `backend/` + Celery + PostgreSQL/Redis/MinIO, matching a multi-replica, asynchronous production layout.

Positioning: a **runnable enterprise knowledge-base prototype and engineering base**, not a turnkey production product. Implemented features, demo-grade features and explicit gaps are separated in this README and under `docs/`.

## What is implemented

| Capability | Where it lives | Key constraint |
|---|---|---|
| Document ingestion | Chunked upload, resumable transfer, batch aggregation, instant deduplication | Fixed 8 MiB request size; large files never enter API memory; task state is persisted in PostgreSQL |
| Parsing and chunking | `backend/parsing/` three-level strategy (in-house / paid OCR / multimodal fallback) | Per-page quality gate escalates gradually; budget gate caps the most expensive path |
| Retrieval | Vector retrieval + optional graph / LLM Wiki routes, RRF fusion, reranking | Vector route is on by default; a failed optional route is absent, not fatal |
| Q&A | SSE streaming, citations back to page/paragraph, explicit refusal on empty retrieval | No fabrication; degradation is visible and recorded |
| Multi-turn | Coreference rewrite ("that mouse" → the full question with model number), history injection, resume after a dropped stream | The rewrite is shown as a chip; the original question is never silently replaced |
| Document structuring (DocAI) | Four stages: layout → recognition → structure → semantic extraction, original page beside annotations | Only stages ② and ④ call models; ①③ are rule-level and say so on the page |
| Knowledge governance | Freshness decay, effective/expiry windows, fact-conflict detection and arbitration | Policies are switchable; ranking flips and arbitration are observable |
| Content safety | Rule-based PII/sensitive-data detection at ingest, model input, output and log export | Audit records keep category and count, not raw text |
| Cache and recovery | L1 in-memory LRU + L2 PostgreSQL, 13-segment cache keys, 7 startup checks | Version bump drives lazy invalidation; TTL is not an access-control mechanism |
| Observability and cost | Self-hosted Langfuse: per-question spans for retrieval / generation / redaction, with tokens, cost and prompt-cache hit rate | Data never leaves the host; payloads off by default; fully no-op without keys |
| Parsing | Local MinerU service (3070 Ti / DirectML): layout, tables, formulas to LaTeX, scanned OCR; falls back to pypdf | 1.7 s for 3 pages; every document records its parse path and degradation reason |
| Ingest queue | Celery + Redis, `auto/celery/inline` backends; Redis ZSET tracks queued and active jobs, `SET NX EX` idempotency lock | `documents` stays the single source of truth; a failed enqueue degrades to inline immediately |
| Organization and permissions | JWT refresh rotation, RBAC, department tree, explicit ACL grants, append-only audit | Permission decisions converge on a single `decide()` function |
| Evaluation | `evals/eval/` offline contracts + `evals/evalbench/` live-API workbench + layered public benchmarks | Frozen areas stay diff-free; incomparable results are marked `NOT_COMPARABLE` |
| External interface | Read-only MCP gateway (JSON-RPC 2.0) with per-client scope | P5 remains responsible for ingestion, permissions and index maintenance |
| Tool layer | 8 tools (4 retrieval + ticket create/status + reparse + sandboxed execution); each must declare `input_schema` / `required_role` / `timeout_s` / `side_effect` | Permission check precedes argument validation; write tools sit behind an approval gate, retries never duplicate a ticket |
| Code sandbox | `backend/sandbox/` runs `python_interpreter` in a restricted container: no egress, read-only root, CPU/memory/time quotas | Tool output is tagged as data, never treated as system instructions |
| Prompts and parameters | 22 parameters exposed as a structured catalog; 13 prompts versioned in PostgreSQL, editable and rollback-able from the settings page | Call sites resolve a prompt by key; prompts are no longer scattered string literals |

## Architecture

<p align="center">
  <img src="docs/assets/architecture.svg" width="100%" alt="P5 architecture">
</p>

```text
Access      React admin (:12305)   webapp demo slice (:12305)   showcase parser (:12405)
                 │                        │                        │
Application FastAPI services · backend API :12705 / webapp same-origin / Celery workers
                 │
Data        PostgreSQL 16 + pgvector :12505   Redis 7 :12605   MinIO   Neo4j (optional)   Milvus (optional)
                 │
Models      DeepSeek generation   BGE-M3 embedding   BGE-reranker
```

Five design constraints:

1. **PostgreSQL is the source of truth for state.** Redis is only a real-time channel. Write text before vectors; delete vectors before soft-deleting a document.
2. **Permissions first.** `permission.decide()` is the only authority; filtering happens before retrieval and is re-checked after recall.
3. **One DDL source.** `scripts/pg_init.sql` owns schema creation; business code does not create tables.
4. **Failures must be visible.** Parsing, retrieval, model and cache degradation all write a status and reason; exceptions are not swallowed.
5. **Optional capabilities do not pollute the default path.** Neo4j and Milvus only start under their compose profiles; graph and Wiki routes are off by default.

### P5 host ports (1XX05)

| Purpose | Host port | Notes |
|---|---:|---|
| Main site / frontend | `12305` | webapp; frontend uses relative `/api` |
| Parser workbench | `12405` | showcase; parsing left, ingest JSON right |
| PostgreSQL | `12505` | container-internal port stays `5432` |
| Redis | `12605` | container-internal port stays `6379` |
| Direct API | `12705` | same webapp container; `/api`, `/api-docs` |
| Parser API (optional) | `12805` | standalone `backend/parsing/server.py`; only with `--profile parsing` |
| Langfuse | `12795` | self-hosted observability, loopback only |

## Retrieval pipeline

<p align="center">
  <img src="docs/assets/retrieval-pipeline.svg" width="100%" alt="Three-route retrieval and fusion">
</p>

Only the vector route is on by default. Set `WEBAPP_RAG_ROUTE_GRAPH` / `WEBAPP_RAG_ROUTE_WIKI` to enable the other two routes.

- **Vector route** — a lexical gate only decides whether there is a relevant signal; hits are ranked by cosine similarity in pgvector. Lightweight candidates are fetched first, then text is loaded by id, so the full corpus is never pulled into the process.
- **Graph route** — `agent/retriever/kgraph/` builds a term co-occurrence graph. Neo4j stores relationships, not raw text. Multi-hop results come back as clues and are re-checked in PostgreSQL by `chunk_id`. Text2Cypher passes a keyword allowlist, an `EXPLAIN` precheck and a read-only session; failures fall back to a template and record `fallback_reason`.
- **Wiki route** — `agent/retriever/llmwiki/` passes scenario/source/freshness gates, filters sources by scenario, and writes Markdown pages with claim-level evidence. A source fingerprint change invalidates the corresponding conclusions.
- **Fusion** — results hit by multiple routes rank first; within a group, RRF (Σ 1/(60+rank)) is used. Cosine scores, hop decay and page-match scores are not added across different scales.
- **Reranking** — cross-encoder or LLM reranking. When top-1 leads top-2 by ≥ 0.05, reranking is skipped adaptively; failures degrade gracefully and leave a trace.

## Observability: Langfuse live traces

<p align="center">
  <img src="docs/assets/langfuse-token-cost.png" width="100%" alt="Langfuse trace view">
</p>
<p align="center"><sub>Self-hosted Langfuse on <code>127.0.0.1:12795</code>: trace list on the left, the span tree of one question in the middle, real token count, cost and cache hit rate on the right.</sub></p>

The trace above is a real question, not sample data:

- **The span tree builds itself.** `chat.stream` is the root; `rag.retrieve` (0.33 s) and `llm.stream_answer` (6.95 s) attach as children through a contextvar — business code never passes `parent_id`. Only cross-thread cases (Celery worker, background thread) carry an explicit `trace_id`.
- **Cost is computed, not guessed.** 2,172 prompt → 188 completion tokens, ¥0.0013, with `cache_hit_rate` recorded on the output. Langfuse's column is dollars, so the value is converted with the rate in `.env`.
- **Coverage**: 10 observation types on the main path — chat / retrieval / streaming generation / upload / background parsing / AgentFlow (10 nodes inside) / output redaction / tool calls / graph sync / Wiki build.
- **Payloads off by default.** With `LANGFUSE_PAYLOADS=0` only counts and identifiers are stored; turn it on temporarily when you need to inspect content.
- **No external SaaS.** Web, worker, ClickHouse, MinIO, PostgreSQL and Redis all run in local compose; credentials live in `.env.langfuse` and `.env`, both gitignored. Without keys the decorators collapse to plain functions.

## Screens

<p align="center">
  <img src="docs/assets/chat-rewrite-chip.png" width="100%" alt="Coreference rewrite chip">
</p>
<p align="center"><sub>Multi-turn: "that mouse" from the previous turn is resolved into the full question with the model number; the rewrite is shown as a chip you can check against the original.</sub></p>

<p align="center">
  <img src="docs/assets/docai-result.png" width="100%" alt="Document structuring">
</p>
<p align="center"><sub>Document structuring: tables restored to cell level with a stability marker, plus how each semantic block was extracted.</sub></p>

## Quick start

### Run the webapp only

```bash
# 1) Start infrastructure (PostgreSQL required; Redis optional)
docker compose -f docker-compose.infra.yml up -d postgres redis

# 2) Configure
cp .env.example .env
#    P5 host ports are standardized as 12505 (PG) / 12605 (Redis);
#    container-internal ports stay 5432 / 6379.

# 3) Start the service (Python 3.11+; runtime deps live in requirements-base.txt, test deps are added in requirements.txt)
pip install -r requirements.txt
#    the webapp slice uses both layers (guardrails / agentflow live under agent/), so PYTHONPATH must include them
#    macOS / Linux:  export PYTHONPATH="backend:agent/graphs:agent/retriever:agent/harness"
#    Windows:        $env:PYTHONPATH="backend;agent\graphs;agent\retriever;agent\harness"
python -m uvicorn webapp.main:app --host 127.0.0.1 --port 12305
```

Open `http://127.0.0.1:12305` and sign in with `admin / admin123`. The login page can initialize demo data on first use. `./run-demo.sh` starts both the webapp (12305 / API 12705) and the parser workbench (12405).

### Run the full stack

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api alembic upgrade head
# http://localhost:12305
# admin@demo.local / Admin@12345
```

### Optional components

```bash
docker compose -f docker-compose.infra.yml --profile milvus up -d   # comparison-only Milvus
docker compose --profile parsing up -d --build parser                # standalone parser service

# Observability: self-hosted Langfuse, UI on 12795; first boot creates org/project/account/API keys
cp .env.langfuse.example .env.langfuse    # copy the sanitized example first and replace secrets
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d
# login admin@p5f.local, password in .env.langfuse; the app reports with LANGFUSE_HOST + key pair from .env

# Code sandbox: execution container for python_interpreter, off by default, showcase stack only
docker compose -f docker-compose.showcase.yml up -d sandbox
# then set WEBAPP_SANDBOX_ENABLED=on in settings or .env

docker compose -f docker-compose.infra.yml --profile graphrag up -d neo4j
# Enable routes in .env: WEBAPP_RAG_ROUTE_GRAPH=on, WEBAPP_RAG_ROUTE_WIKI=on
# Wiki also needs WEBAPP_WIKI_SCENARIO=<scenario>; it stays off without one.
```

## Repository layout

The root is split into `frontend` / `backend` / `agent` so the three layers are visible at a glance:

```text
frontend/                   React admin UI (Vite + AntD): pages, components, API client (see frontend/README.md)
backend/                    Business logic and runtime base (see backend/README.md)
  app/                      FastAPI service: core / db / models / schemas / api / services / integrations / tasks
  webapp/                   Single-process demo slice: routes, retrieval, providers, cache, evaluation, static pages
  parsing/                  Document parsing: page metadata, quality gate, budget gate, multimodal fallback
  cache/                    Cache and recovery: L1/L2, 13-segment keys, startup checks
  sandbox/                  Restricted python_interpreter execution service
  tests/                    Cross-package backend tests
  pgkit.py / shared_infra.py Shared PostgreSQL and infrastructure helpers
  Dockerfile requirements.txt alembic.ini migrations/

agent/                      Agent orchestration, retrieval and safety (see agent/README.md)
  graphs/agentflow/         Stateful agent orchestration (LangGraph): retrieval, rewrite retry, human approval, resume
  retriever/kgraph/         Graph retrieval: term co-occurrence graph, multi-hop queries, Text2Cypher guards
  retriever/llmwiki/        LLM Wiki: three gates, pages and claim-level evidence chains
  retriever/knowledge/      Knowledge governance: freshness, fact-conflict detection and arbitration
  harness/guardrails/       Content safety: PII rules, checksum validation, four-egress redaction

docker/                     Deployment material (see docker/README.md)
  nginx/nginx.conf          Reverse proxy, SSE buffering off, security headers
  Dockerfile.parse          Parser service image
  Dockerfile.sandbox        Sandbox execution service image

evals/                      Offline and live evaluation system (see evals/README.md)
  eval/                     Offline evaluation contracts (frozen objects, metrics, incomparability marker)
  eval/benchmarks/          Public and self-built sets: FailureSensorIQ sample, industrial instructions, multimodal strata
  evalbench/                Live-API evaluation workbench: prompts / params / models, iterative convergence
  evalfmt/                  Evaluation result formatting and comparison

data/                       Read-only demo seed (data/kg_demo/); runtime data goes to .data/ and runtime/ (ignored)
docs/                       Design, review, delivery and operations documents (single documentation entry)
  README.md                 Documentation index and placement rules
  reports/                  Acceptance, review, evaluation, verification and readiness evidence
  assets/                   Architecture diagrams, retrieval diagram and UI screenshots
  runbook/ architecture/ retrieval/ quality/ security/ parsing/ production/ … topic folders

delivery/                   Demo and delivery material
  README.md                 Delivery package index: acceptance commands, evidence, external-sharing boundary
  showcase/                 Parser workbench (standalone page + contract tests)
  demo/                     Frozen demo scenario and talk track
  career/                   Personal interview material (gitignored, not published)

scripts/                    DDL, initialization, operations and test scripts (see scripts/README.md); run_all_tests.ps1 / .sh is the test entry
runtime/                    Local runtime output (uploaded blobs, screenshots, scratch; gitignored)
```

The root keeps only engineering entry files and governance docs: `README.md` / `README.en.md`, `SECURITY.md`, `CONTRIBUTING.md`, `pytest.ini`, `requirements.txt` / `requirements-base.txt`, `.env.example` / `.env.langfuse.example`, `run-demo.sh`, five `docker-compose*.yml` stacks and `.github/workflows/ci.yml`. `backend/`, `agent/graphs/`, `agent/retriever/`, `agent/harness/`, `evals/` and `delivery/` are on `PYTHONPATH`, so top-level Python imports (`webapp` / `parsing` / `agentflow` / `kgraph` / `eval` / `showcase`) stay unchanged.

## Tests

The full suite requires PostgreSQL (SQLite has been removed). Each test process uses an isolated schema `kb_test_<uuid8>` and drops it afterwards, so the business database is untouched.

The root `pytest.ini` lists all 13 `tests/` directories, so the whole suite is one command:

```bash
# Windows
powershell -ExecutionPolicy Bypass -File scripts/run_all_tests.ps1
# macOS / Linux
./scripts/run_all_tests.sh

# equivalent manual form (the scripts only fill in the DSN and three env vars)
WEBAPP_DATABASE_URL=postgresql://kb:kb_demo_only@127.0.0.1:12505/kb \
LANGFUSE_TRACING=0 PARSING_OFFLINE=1 python -m pytest
```

Two settings make the single process work: `--import-mode=importlib` (`agentflow`, `backend`, `eval` and `evalbench` all ship an `__init__.py` inside `tests/`, so the default `prepend` mode lets same-named packages shadow each other) and `pythonpath = . backend agent/graphs agent/retriever agent/harness evals delivery` (`backend/tests` imports `from app.*`).

**Measured on 2026-12-17: 702 passed / 5 skipped / 0 failed** (single process, Python 3.11 in container, 22.40s; full regression after performance fixes, AgentFlow, local combo evaluation and structure audit). Historical snapshots: 681 passed on 2026-12-14, 680 passed on 2026-12-08.

The per-suite counts change quickly and are intentionally no longer hard-coded here; use the live `pytest -q` output. Dependencies are installed with `pip install -r requirements.txt` (runtime dependencies live in `requirements-base.txt`).

## Evaluation

Public retrieval benchmark (`evals/evalbench/`, nDCG@10 on a 100k-passage corpus):

| Configuration | nDCG@10 |
|---|---:|
| BM25 baseline | 16.29% |
| bge-m3 vector | 33.93% |
| bge-m3 + reranking | **36.09%** |

The 2026-11-27 dual-pool review used 200 queries on 3k and 12k document pools with real external embedding and reranking:

| Pool | nDCG@10 | Recall@5 | Mean latency | Rerank skip |
|---|---:|---:|---:|---:|
| 3,000 docs | 0.6747 | 0.7419 | 625 ms | 29.0% |
| 12,000 docs | 0.5547 | 0.6086 | 850 ms | 24.5% |

The converged defaults are `top_k=5`, `rerank_depth=20`, `rerank=external`, `margin=0.05`. Details and limitations: [`docs/reports/review/retrieval-param-review-2026-11-27.md`](docs/reports/review/retrieval-param-review-2026-11-27.md).

## Documentation

The full documentation map is [`docs/README.md`](docs/README.md). Most design documents are written in Chinese; the index gives the topic and status of each page. **All reports (acceptance, review, evaluation, verification, readiness, observability checks) live in [`docs/reports/README.md`](docs/reports/README.md).** Common entry points:

- [`docs/reports/review/architecture-review.md`](docs/reports/review/architecture-review.md) — architecture boundaries and current scope
- [`docs/reports/acceptance/acceptance-report.md`](docs/reports/acceptance/acceptance-report.md) — final acceptance and test report
- [`docs/quality/evaluation-plan.md`](docs/quality/evaluation-plan.md) — evaluation plan
- [`docs/reports/evaluation/retrieval-param-convergence.md`](docs/reports/evaluation/retrieval-param-convergence.md) — historical parameter convergence
- [`docs/runbook/deployment-guide.md`](docs/runbook/deployment-guide.md) — deployment guide
- [`docs/runbook/operations.md`](docs/runbook/operations.md) — operations, security and high-availability boundaries
- [`docs/retrieval/mcp.md`](docs/retrieval/mcp.md) — read-only MCP gateway

## Known limitations

- **Single organization, multiple users and departments.** Multi-tenancy is a direction, not implemented. The `tenant_id` naming in `backend/` is technical debt; see `docs/architecture/org-model-change-plan.md`.
- **No department-level permission.** Departments are used for cost and rate-limit dimensions; authorization still relies on roles and explicit ACL grants.
- **No load or disaster-recovery drill.** There is no P95 first-token baseline, no primary/standby RTO/RPO exercise and no alert channel. The default deployment is single-host Compose, not high availability.
- **Parsing boundary.** pypdf is the main path; scanned documents, two-column layouts and complex tables do not have full OCR/multimodal fallback. Paid OCR is not connected; fields remain `__TBC__`.
- **Milvus is comparison-only.** The default path uses pgvector; Milvus is not in the default compose set.
- **Graph / Wiki are demo scale.** The graph is term co-occurrence (not a semantic KG); Wiki task state is in process memory and is lost on restart or multiple replicas. See `docs/kb-routes/01-design.md`.
- **Isolation strength.** Multi-user isolation relies on code discipline and schema conventions, not database constraints. A missing filter is an authorization risk; production needs a cross-tenant test set.
- **Demo credentials.** `admin/admin123` and `admin@demo.local/Admin@12345` are local-only; default keys and demo data must not be used in production.

## Version

Current **v1.8.0** (2026-12-17): full-path performance work and AgentFlow concurrency fixes, local Strata + SiliconFlow embedding/reranker combo evaluation and P2 backoff algorithm integration, and a commercial-delivery structure audit (build boundaries / single source of dependencies / CI / directory READMEs). Full suite: **702 passed / 5 skipped**. Version coordinates and per-item changes are in `docs/archive/CHANGELOG.md`; measured performance and evaluation reports are under `docs/reports/performance/2026-12-17-p5-performance-audit.md` and `docs/reports/evaluation/`.

