<h1 align="center">P5 · 企业级知识库与 RAG 问答系统</h1>

<p align="center">
  <strong>面向企业内部多部门的知识库：文档接入 → 解析分块 → 检索重排 → 带引用生成</strong><br>
  权限、审计、降级与评测都在主链路里
</p>

<p align="center">
  中文 · <a href="README.en.md">English</a> · <a href="docs/reports/review/architecture-review.md">架构说明</a> · <a href="docs/README.md">文档索引</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-v1.7.1-2563EB?style=flat-square" alt="version">
  <img src="https://img.shields.io/badge/tests-681%20passed-16A34A?style=flat-square" alt="tests">
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL">
  <img src="https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white" alt="Redis">
</p>

## 演示

<p align="center">
  <a href="docs/demo/p5-demo.mp4"><img src="docs/demo/p5-demo.gif" width="760" alt="P5 企业级知识库动态演示"></a>
</p>

<p align="center"><sub>工作台健康度 → 命中冲突来源的带引用问答 → 知识资产三层图谱 → 边界问题诚实拒答 · <a href="docs/demo/p5-demo.mp4">完整演示 MP4（约 46 秒）</a></sub></p>

## 项目简介

P5 是一套可运行的企业知识库 / RAG 问答系统，覆盖文档上传、解析分块、权限过滤、混合检索、重排生成、引用回溯、审计、缓存恢复与评测。它提供 **webapp 单进程切片**（快速体验）和 **完整服务栈**（React + Nginx + FastAPI + Celery + PostgreSQL / Redis / MinIO）两种形态。

定位是**可运行的企业知识库原型与工程底座**，不是开箱即用的生产产品。

## 核心看点

- **权限先于检索**：`permission.decide()` 是唯一权限判定入口，检索前过滤、召回后复核；JWT 刷新轮换、RBAC、部门树、显式授权与只追加审计。
- **PostgreSQL 是状态真值**：先写文本再写向量，删除先清向量再软删文档；Redis 只做实时通道与缓存；DDL 统一在 `scripts/pg_init.sql`。
- **三路取证 + 重排**：向量检索 + 可选图谱 / LLM Wiki，RRF 融合后重排；单路失败只缺席，不拖垮主链路。检索为空明确拒答，答案引用可回溯到页码 / 段落。
- **失败可见、可恢复**：解析、检索、模型、缓存各层降级都写状态与原因；L1 内存 LRU + L2 PostgreSQL 缓存，启动自检 7 项。
- **可观测与评测**：Langfuse 自托管追踪检索 / 生成 / 脱敏 span、token 与成本；`evals/eval/` 离线契约 + `evals/evalbench/` 真实 API 工作台。
- **文档解析与治理**：分片上传 / 断点续传 / 秒传去重；本地 MinerU 处理版面、表格、公式与扫描件 OCR；入库新鲜度、事实冲突检测与可切换裁决策略。

## 架构与默认端口

<details>
<summary>系统架构图与端口</summary>

![P5 总体架构图](docs/assets/architecture.svg)

| 层 | 组件 |
|---|---|
| 接入层 | React 管理端 / webapp 演示切片（`:12305`）、showcase 解析工作台（`:12405`） |
| 应用层 | FastAPI（API 直连 `:12705`）、Celery 异步解析任务 |
| 数据层 | PostgreSQL 16 + pgvector（`:12505`）、Redis 7（`:12605`）、MinIO；Neo4j / Milvus 仅作可选 profile |
| 模型层 | DeepSeek 生成 · BGE-M3 嵌入 · BGE-reranker 精排 |

</details>

## 快速开始

完整栈：

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api alembic upgrade head
# 打开 http://localhost:12305 · admin@demo.local / Admin@12345
```

最快看到界面：

```bash
docker compose -f docker-compose.infra.yml up -d postgres redis
./run-demo.sh   # webapp :12305 + 解析工作台 :12405 · admin / admin123
```

## 测试与评测

- 全量 **681 passed / 0 failed**（2026-12-14，单进程 48.5s）；脚本：`./scripts/run_all_tests.sh`（Windows 用 `.ps1`）。
- 公开检索基准（nDCG@10）：

| 配置 | nDCG@10 |
|---|---:|
| BM25 基线 | 16.29% |
| bge-m3 向量 | 33.93% |
| bge-m3 + 重排 | **36.09%** |

- 性能改造：查询向量缓存让检索 p50 855 → 529ms；提示词缓存修复后同问命中 0 → 99.3%，重复问 678 → 26ms；pgvector + HNSW 让 143 候选检索 69 → 2.2ms。

## 文档

- [文档索引](docs/README.md) · [架构复核](docs/reports/review/architecture-review.md) · [验收与评测报告](docs/reports/README.md)
- [权限模型](docs/architecture/permission-model.md) · [三路取证](docs/kb-routes/01-design.md) · [知识资产三层](docs/architecture/kg-three-layers.md)
- [缓存与恢复](docs/cache-recovery/) · [可观测 Langfuse](docs/production/observability-langfuse.md) · [MCP](docs/retrieval/mcp.md)
- [部署指南](docs/runbook/deployment-guide.md) · [边界评估](docs/reports/assessment/enterprise-readiness.md) · [版本记录](docs/archive/CHANGELOG.md)

## 边界

单组织 + 多用户多部门；默认单机 Compose，未做高可用 / 容灾演练与压测；Neo4j / Milvus / 图谱与 Wiki 为可选或演示规模。演示口令与示例密钥仅用于本地，详见 [边界评估](docs/reports/assessment/enterprise-readiness.md)。