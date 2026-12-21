<h1 align="center">P5 · Enterprise Knowledge Base & RAG Q&A</h1>

<p align="center">
  <strong>An enterprise knowledge base for multi-department teams</strong><br>
  Ingest → parse/chunk → hybrid retrieval → cited generation, with permissions, audit, graceful degradation and evaluation built in
</p>

<p align="center">
  <a href="README.md">中文</a> · English · <a href="docs/reports/review/architecture-review.md">Architecture review</a> · <a href="docs/README.md">Docs index</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-v1.7.1-2563EB?style=flat-square" alt="version">
  <img src="https://img.shields.io/badge/tests-681%20passed-16A34A?style=flat-square" alt="tests">
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Redis">
</p>

## Demo

<p align="center">
  <a href="docs/demo/p5-demo.mp4"><img src="docs/demo/p5-demo.gif" width="760" alt="P5 enterprise knowledge base demo"></a>
</p>

<p align="center"><sub>Knowledge-base health → cited Q&A that surfaces conflicting sources → three-layer knowledge assets → honest refusal on a boundary question · <a href="docs/demo/p5-demo.mp4">Full demo MP4 (~46s)</a></sub></p>

## Overview

P5 is a runnable enterprise knowledge base and RAG pipeline covering upload, parsing, permission filtering, hybrid retrieval, reranking, cited generation, audit, cache recovery and evaluation. It ships in two shapes: a **single-process webapp slice** for a quick tour, and a **full stack** (React + Nginx + FastAPI + Celery + PostgreSQL / Redis / MinIO).

It is positioned as a **runnable enterprise knowledge-base prototype and engineering foundation**, not a turnkey production product.

## Highlights

- **Permission before retrieval**: `permission.decide()` is the single authority, applied as a pre-filter and a post-retrieval check. JWT rotation, RBAC, department tree, explicit grants and append-only audit are included.
- **PostgreSQL is the source of truth**: text is written before vectors; deletes clear vectors before soft-deleting documents. Redis is only a realtime channel and cache; schema DDL lives in `scripts/pg_init.sql`.
- **Three retrieval routes**: vector search plus optional graph / LLM-wiki routes, fused with RRF and reranked. A failed route drops out instead of breaking the chain; empty retrieval leads to an explicit refusal, and citations trace back to page / paragraph.
- **Visible failure and recovery**: every fallback in parsing, retrieval, models and cache records its state and reason. L1 in-memory LRU + L2 PostgreSQL cache with a 7-item startup self-check.
- **Observability and evaluation**: self-hosted Langfuse traces retrieval / generation / redaction spans, tokens and cost; `evals/eval/` holds offline contracts and `evals/evalbench/` runs against the real API.
- **Ingestion and governance**: chunked upload, resume, instant dedup; local MinerU handles layout, tables, formulas and scanned OCR; freshness windows, fact-conflict detection and switchable resolution policies.

## Architecture and default ports

<details>
<summary>Architecture diagram and ports</summary>

![P5 architecture](docs/assets/architecture.svg)

| Layer | Components |
|---|---|
| Entry | React admin / webapp slice (`:12305`), showcase parsing lab (`:12405`) |
| Application | FastAPI (`:12705` direct API), Celery parsing workers |
| Data | PostgreSQL 16 + pgvector (`:12505`), Redis 7 (`:12605`), MinIO; Neo4j / Milvus are optional profiles |
| Models | DeepSeek generation · BGE-M3 embeddings · BGE-reranker |

</details>

## Quick start

Full stack:

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api alembic upgrade head
# open http://localhost:12305 · admin@demo.local / Admin@12345
```

Fastest UI preview:

```bash
docker compose -f docker-compose.infra.yml up -d postgres redis
./run-demo.sh   # webapp :12305 + parsing lab :12405 · admin / admin123
```

## Tests and benchmarks

- Full suite: **681 passed / 0 failed** (2026-12-14, 48.5s single-process). Run `./scripts/run_all_tests.sh` (or `.ps1` on Windows).
- Public retrieval benchmark (nDCG@10):

| Configuration | nDCG@10 |
|---|---:|
| BM25 baseline | 16.29% |
| bge-m3 vectors | 33.93% |
| bge-m3 + rerank | **36.09%** |

- Performance work: query-vector cache cut retrieval p50 from 855ms to 529ms; prompt-cache fixes raised same-question hit rate from 0 to 99.3% and cut repeats from 678ms to 26ms; pgvector + HNSW cut a 143-candidate lookup from 69ms to 2.2ms.

## Docs

- [Docs index](docs/README.md) · [Architecture review](docs/reports/review/architecture-review.md) · [Reports](docs/reports/README.md)
- [Permission model](docs/architecture/permission-model.md) · [Three retrieval routes](docs/kb-routes/01-design.md) · [Three-layer knowledge assets](docs/architecture/kg-three-layers.md)
- [Cache and recovery](docs/cache-recovery/) · [Langfuse observability](docs/production/observability-langfuse.md) · [MCP](docs/retrieval/mcp.md)
- [Deployment guide](docs/runbook/deployment-guide.md) · [Readiness assessment](docs/reports/assessment/enterprise-readiness.md) · [Changelog](docs/archive/CHANGELOG.md)

## Scope

Single organization, multiple users and departments. The default deployment is single-host Compose; HA, disaster-recovery drills and load testing are not done yet. Neo4j / Milvus / graph and wiki routes are optional or demo-scale. Demo credentials and sample secrets are local-only; see the [readiness assessment](docs/reports/assessment/enterprise-readiness.md).