# P5 · 企业级知识库与 RAG 问答系统

<p align="center">
  <a href="README.md">中文</a> · <a href="README.en.md">English</a> · <a href="docs/reports/review/architecture-review.md">架构说明</a> · <a href="docs/README.md">文档索引</a>
</p>

**面向企业内部多部门的知识库系统：文档接入 → 解析分块 → 检索重排 → 带引用生成，一条链路跑通，权限、审计、降级与评测都在主链路里。**

![version](https://img.shields.io/badge/version-v1.8.0-2563EB?style=flat-square)
![tests](https://img.shields.io/badge/tests-702%20passed-16A34A?style=flat-square)
![python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-7-DC382D?style=flat-square&logo=redis&logoColor=white)

<p align="center">
  <img src="docs/assets/webapp-dashboard.png" width="920" alt="P5 webapp 工作台截图">
</p>
<p align="center"><sub>webapp 工作台：文档、问答、任务、评测、审计与系统边界的统一入口（真实运行截图，本地演示库）</sub></p>

## 项目简介

P5 是一套可运行的企业知识库 / RAG 问答系统，覆盖从文档上传到答案引用回溯的完整闭环。它不是只演示“问一句话、返回一段文本”的聊天壳：上传、解析、分块、权限过滤、混合检索、重排、生成、引用、审计、缓存恢复、评测与对外工具出口，每一段都有对应的代码、表结构和测试。

项目提供两种运行形态：

- **webapp 单进程切片**：`backend/webapp/` 一个进程即可打开完整界面，适合快速体验与端到端联调。
- **完整服务栈**：`frontend/` + `docker/nginx/` + `backend/` + Celery + PostgreSQL/Redis/MinIO，对应多副本与异步任务的生产架构。

定位是**可运行的企业知识库原型与工程底座**，不是开箱即用的生产产品。已实现的能力、演示级能力和明确未做的边界，在 README 末尾与 `docs/` 中分开标注。

## 30 秒看懂

| 维度 | 内容 |
|---|---|
| **一句话定位** | 企业内部多部门知识库：上传 → 解析 → 分块 → 权限过滤 → 检索重排 → 带引用生成 → 审计与评测 |
| **核心用户** | 需要沉淀文档、控制部门/角色可见范围、并让答案可回溯到页码/段落的企业团队 |
| **技术主线** | FastAPI + React + PostgreSQL/pgvector + Redis + Celery + MinIO；DeepSeek 生成 + BGE-M3 嵌入 + BGE-reranker 精排；可选 Neo4j 图谱 / LLM Wiki / Milvus 对照 |
| **工程重心** | 权限先于检索（单一 `permission.decide()`）、PG 是状态真值、解析质量门与预算闸、三路取证 + RRF、降级可见、缓存恢复、离线/在线评测分开 |
| **可验证结果** | 702 passed / 5 skipped；公开检索基准 nDCG@10：BM25 16.29% → bge-m3 33.93% → bge-m3 + 重排 36.09% |
| **性能实测** | 向量切换 pgvector + HNSW：143 候选 69ms → 2.2ms；查询向量缓存让检索 p50 855 → 529ms；自适应重排检索均值 814 → 701ms（−14%）；重复问 678 → 26ms |

## 面试官先看：六个关键取舍

1. **状态真值只认 PostgreSQL**：先写文本再写向量，删除先清向量再软删文档；Redis 只是实时通道与缓存，不能替代真相源。
2. **权限不是检索后的过滤补丁**：检索前按 `permission.decide()` 过滤，召回后再二次复核；权限与审计表只追加，避免「查到了但不该看」。
3. **三路检索默认只面向量**：图谱（术语共现图）和 LLM Wiki 是可选增强，单路失败只缺席、不拖垮主链路；融合用 RRF 排名，不把余弦、跳数衰减分、页面匹配分硬相加。
4. **评测允许「不可比」**：冻结区零 diff；基准配置、数据或口径变化导致不可比时标记 `NOT_COMPARABLE`，负结果保留在迭代记录中，不只展示好看的数字。
5. **降级要让人看见**：解析（MinerU → pypdf）、嵌入/重排、模型、缓存、队列各层都有降级状态与原因，页面与 trace 可查，不静默吞异常。
6. **对外只读、写操作留边界**：MCP 网关只暴露只读工具并按 client 配 scope；入库、权限、索引维护仍由 P5 自己负责，工具层写操作进审批闸且重试不重复建单。

## 核心能力

| 能力 | 落点 | 关键约束 |
|---|---|---|
| 文档接入 | 分片上传、断点续传、批次聚合、秒传去重 | 单请求恒定 8MiB，大文件不进 API 内存；PG 记任务真值 |
| 解析与分块 | `backend/parsing/` 三级策略（自研 / 收费 OCR / 多模态兜底）；自研层含 BOM 领域识别与 OOXML `.xlsx` 读取 | 质量门禁逐页升级，预算闸门限制最贵链路占比；BOM 走 7 项专项检查，样例与证据在 `evals/bom/` |
| 检索 | 向量检索 + 可选图谱 / LLM Wiki 三路取证，RRF 融合后重排 | 默认只开向量；单路失败只缺席，不拖垮主链路 |
| 问答 | SSE 流式输出、引用回溯到页码/段落、检索为空明确拒答 | 不编造；降级可见、留痕 |
| 多轮对话 | 指代改写（「那个鼠标」补全成带型号的完整问句）、会话历史注入、断线续传 | 改写结果作为 chip 展示，原问题不被静默替换 |
| 文档结构化（DocAI） | 四段流水线：版面分析 → 文字识别 → 结构还原 → 语义结构化，左原图右标注 | ①③ 是规则级、只有 ②④ 碰模型，能力上限写在页面上 |
| 知识治理 | 入库新鲜度（时间衰减 + 生效/过期窗口）、事实冲突检测与裁决 | 策略可切换，排序翻转与裁决可观测 |
| 内容安全 | 规则级 PII/敏感信息检测，覆盖入库、进模型、输出、日志导出四个出口 | 命中台账只存类别与数量，不存原文 |
| 缓存与恢复 | L1 内存 LRU + L2 PostgreSQL，13 段缓存 key，启动自检 7 项 | 版本递增做懒失效；TTL 不承担权限控制 |
| 可观测与成本 | Langfuse 自托管：一次问答的检索 / 生成 / 脱敏各段 span，带 token、成本、prompt 缓存命中率 | 数据不出厂；默认只记计数不记正文；未配 key 全 no-op |
| 文档解析 | 本地 MinerU 常驻服务（3070 Ti / DirectML）：版面分析、表格、公式转 LaTeX、扫描件 OCR；失败自动回退 pypdf | 3 页 1.7 s；每份文档的解析路径与降级原因写进 `parse_meta` |
| 解析队列 | Celery + Redis 消费，`auto/celery/inline` 三后端；Redis ZSET 登记排队与活跃，`SET NX EX` 幂等锁 | `documents` 仍是唯一事实源；投递失败当场降级 inline |
| 组织与权限 | JWT 刷新轮换、RBAC、部门树、显式授权、审计只追加 | 权限判定收敛到单一 `decide()` 函数 |
| 评测 | `evals/eval/` 离线契约体系 + `evals/evalbench/` 真实 API 工作台 + 分层公开基准 | 冻结区零 diff，结果不可比就标 `NOT_COMPARABLE` |
| 对外接口 | 只读 MCP 网关（JSON-RPC 2.0）+ per-client scope | P5 保有入库、权限与索引维护职责 |
| 工具层 | 8 个工具（4 检索 + 建单/查单/触发重解析 + 沙箱执行），每个必须声明 `input_schema` / `required_role` / `timeout_s` / `side_effect` | 先判权限再校验参数；写工具进审批闸，重试不重复建单 |
| 代码沙箱 | `backend/sandbox/` 受限容器跑 `python_interpreter`：无外网、只读根、CPU/内存/时长配额 | 返回内容打数据边界标记，不当 system 指令用 |
| 提示词与参数 | 22 个参数出结构化清单，13 段提示词入 PG 版本化，设置页可改可回滚 | 调用点按 key 取版本，提示词不再散落在代码字符串里 |
| Agent 编排 | `agent/graphs/agentflow/` LangGraph 状态图：检索 → 判定 → 改写重试 → 生成 → 安全出口 → 人工审批 | 可选挂载；PG checkpointer 支持跨进程恢复，不进主链路 |

## 系统架构

<p align="center">
  <img src="docs/assets/architecture.svg" width="100%" alt="P5 总体架构图">
</p>

```text
接入层   React 管理端 (:12305)   webapp 演示切片 (:12305)   showcase 解析工作台 (:12405)
              │                         │                         │
应用层   FastAPI 服务层 · backend API :12705 / webapp 同源 / Celery 异步任务
              │
数据层   PostgreSQL 16 + pgvector :12505   Redis 7 :12605   MinIO   Neo4j（可选）   Milvus（可选）
              │
模型层   DeepSeek 生成   BGE-M3 嵌入   BGE-reranker 精排
```

核心设计约束：

1. **PG 是状态真值**，Redis 只是实时通道；先写文本再写向量，删除先清向量再软删文档。
2. **权限先行**：`permission.decide()` 是唯一权威；检索前过滤、召回后二次复核。
3. **DDL 单一事实源**：`scripts/pg_init.sql`，不在业务代码里建表。
4. **失败要可见**：解析、检索、模型、缓存各层降级都写状态与原因，不静默吞异常。
5. **可选能力不污染默认路径**：Neo4j / Milvus 只在对应 compose profile 启动；图谱与 Wiki 两路默认关闭。

### P5 宿主端口（1XX05）

| 用途 | 宿主端口 | 说明 |
|---|---:|---|
| 主站 / 前端 | `12305` | webapp 页面；前端用相对 `/api`，同源即可 |
| 解析工作台 | `12405` | showcase；左侧解析、右侧入库 JSON |
| PostgreSQL | `12505` | 容器内仍是 `5432`，数据卷不变 |
| Redis | `12605` | 容器内仍是 `6379`，AOF 卷不变 |
| API 直连 | `12705` | 同一 webapp 容器；`/api` 与 `/api-docs` 可直接调 |
| 解析 API（可选） | `12805` | 独立 `parsing/server.py`；`--profile parsing` 才启动 |
| Langfuse | `12795` | 自托管观测台；仅本机绑定 |

完整启停、冒烟与回滚见 [`docs/runbook/port-matrix.md`](docs/runbook/port-matrix.md)。

## 检索链路：三路取证

<p align="center">
  <img src="docs/assets/retrieval-pipeline.svg" width="100%" alt="三路检索与融合链路">
</p>

默认只开向量一路；打开 `WEBAPP_RAG_ROUTE_GRAPH` / `WEBAPP_RAG_ROUTE_WIKI` 后，另外两路才参与召回。

- **向量路**：词法门禁只判定“有没有相关信号”，命中后放到 pgvector 做余弦排序；轻量候选 + 正文回捞，避免把全池正文搬进进程。
- **图谱路**：`agent/retriever/kgraph/` 从术语共现建图，Neo4j 里只放关系、不放原文；多跳查询返回线索后，按 `chunk_id` 回 PG 复核。Text2Cypher 过关键词白名单、EXPLAIN 预检、只读会话三道防护，失败回退模板并留 `fallback_reason`。
- **Wiki 路**：`agent/retriever/llmwiki/` 先过场景 / 信源 / 新鲜度三道门禁，再按场景筛信源，输出 Markdown 页面与 claims 证据链；源文件指纹一变，对应结论整条弃用。
- **融合**：被多路同时命中的结果排最前，组内按 RRF（Σ 1/(60+名次)）排序；不同量纲的余弦、跳数衰减分、页面匹配分不相加。
- **重排**：cross-encoder 或 LLM 重排；top1 领先 top2 ≥ 0.05 时自适应跳过，失败优雅跳过并留痕。


## 运行界面

以下截图来自本地启动的 webapp、文档结构化页与解析工作台，使用演示库数据，不是设计稿。

<p align="center">
  <img src="docs/assets/webapp-search.png" width="100%" alt="检索调试页面">
</p>
<p align="center"><sub>检索调试：一次查询的分词、命中/降级判定，以及每条分块的得分与来源。</sub></p>

<p align="center">
  <img src="docs/assets/webapp-runtime.png" width="100%" alt="缓存与恢复页面">
</p>
<p align="center"><sub>缓存与恢复：L1/L2 容量、缓存 key 逐段拆解，以及 7 项启动自检结果。</sub></p>

<p align="center">
  <img src="docs/assets/chat-rewrite-chip.png" width="100%" alt="多轮指代改写">
</p>
<p align="center"><sub>多轮指代：上一轮说的「那个鼠标」，这一轮问「怎么看」，被补全成带型号的完整问句；改写结果以 chip 展示，可对照原话核对。</sub></p>

<p align="center">
  <img src="docs/assets/docai-result.png" width="100%" alt="文档结构化页面">
</p>
<p align="center"><sub>文档结构化：表格还原到 cell 级并标「结构稳定」，右侧是语义结构化段落的抽取方式、模型与耗时。</sub></p>

<p align="center">
  <img src="docs/assets/showcase-parsing.png" width="100%" alt="解析工作台页面">
</p>
<p align="center"><sub>解析工作台：页级解析轨迹、参数面板与入库 JSON 同屏对照。</sub></p>

## 可观测：Langfuse 实时运行页面

<p align="center">
  <img src="docs/assets/langfuse-token-cost.png" width="100%" alt="Langfuse trace 页面">
</p>
<p align="center"><sub>自托管 Langfuse（<code>127.0.0.1:12795</code>）：左侧 trace 列表，中间一次问答的 span 树，右侧是这次生成的真实 token、成本与缓存命中率。</sub></p>

图里这一条 trace 就是一次真实问答，没有合成数据：

- **span 树自己长出来**：`chat.stream` 是根，`rag.retrieve`（0.33 s）和 `llm.stream_answer`（6.95 s）自动成为子节点。父子关系靠 contextvar 挂，业务代码里不传 `parent_id`；只有 Celery worker、后台线程这类跨线程场景才显式带上 `trace_id`。
- **成本是真算的**：2,172 prompt → 188 completion，折 ¥0.0013，`cache_hit_rate` 记在 output 里。报给 Langfuse 的 cost 是美元（它的列符号固定 `$`），按 `.env` 里的汇率折算。
- **覆盖面**：主链路 10 类 observation —— 问答 / 检索 / 流式生成 / 上传 / 后台解析 / AgentFlow（含 10 个节点）/ 出口脱敏 / 工具调用 / 图谱同步 / Wiki 构建。
- **默认不记正文**：`LANGFUSE_PAYLOADS=0` 时只记计数与标识（问题长度、命中条数、token 数），要排查具体内容才临时打开。
- **不接受外部 SaaS**：web、worker、ClickHouse、MinIO、PG、Redis 全在本机 compose 里，凭证只写 `.env.langfuse` 与 `.env`，两个文件都不入库。未配 key 时装饰器退化成原函数，主链路零开销。

## 快速开始

### 只跑 webapp（最快看到界面）

```bash
# 1) 起基础设施（PG 必须；Redis 可选）
docker compose -f docker-compose.infra.yml up -d postgres redis

# 2) 配置
cp .env.example .env
#    至少确认 WEBAPP_DATABASE_URL；P5 宿主端口已统一为 12505（PG）/ 12605（Redis），
#    容器内仍是 5432 / 6379，不要改内部端口

# 3) 起服务（Python 3.11+；运行依赖统一在 requirements-base.txt，测试依赖追加在 requirements.txt）
pip install -r requirements.txt
#    webapp 切片同时用到 backend 与 agent 两层（guardrails / agentflow 在 agent/ 下），PYTHONPATH 要带齐
#    macOS / Linux:  export PYTHONPATH="backend:agent/graphs:agent/retriever:agent/harness"
#    Windows:        $env:PYTHONPATH="backend;agent\graphs;agent\retriever;agent\harness"
python -m uvicorn webapp.main:app --host 127.0.0.1 --port 12305
```

打开 `http://127.0.0.1:12305`，用 `admin / admin123` 登录；首次可在登录页初始化演示数据。也可以直接跑 `./run-demo.sh`，一次拉起 webapp（12305 / API 直连 12705）与解析工作台（12405）。

### 起完整栈

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api alembic upgrade head
# http://localhost:12305
# admin@demo.local / Admin@12345
```

### 可选组件

```bash
docker compose -f docker-compose.infra.yml --profile milvus up -d   # 对照用 Milvus
docker compose --profile parsing up -d --build parser               # 独立解析服务

# 可观测：Langfuse 自托管，UI 在 12795；首次启动自动建组织/项目/账号/API key
cp .env.langfuse.example .env.langfuse    # 先复制脱敏样例并替换密码/密钥
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d
# 登录：admin@p5f.local，口令见 .env.langfuse；应用侧上报用 .env 的 LANGFUSE_HOST + 双 key

# 代码沙箱：python_interpreter 的执行容器，只在 showcase 栈里，默认关闭
docker compose -f docker-compose.showcase.yml up -d sandbox
# 再在设置页或 .env 把 WEBAPP_SANDBOX_ENABLED 设 on

# 图谱检索：Neo4j 只在 graphrag profile 启动，默认不进主链路
docker compose -f docker-compose.infra.yml --profile graphrag up -d neo4j
# .env 里按需打开：WEBAPP_RAG_ROUTE_GRAPH=on、WEBAPP_RAG_ROUTE_WIKI=on
# Wiki 另需指定业务场景 WEBAPP_WIKI_SCENARIO=<场景名>，未指定则不启动
```

## 项目结构

根目录直接分成 `frontend` / `backend` / `agent` 三块，打开就能看出哪层是哪层：

```text
frontend/                    React 管理端（Vite + AntD）：页面、组件、API 客户端；详见 frontend/README.md
backend/                     业务与运行时底座；详见 backend/README.md
  app/                       FastAPI 服务端：core / db / models / schemas / api / services / integrations / tasks
  webapp/                    单进程演示切片：路由、检索、提供商、缓存、评测、静态页面
  parsing/                   文档解析：页级元数据、质量门禁、预算闸门、多模态兜底
  cache/                     缓存与恢复：L1/L2、13 段 key、启动自检
  sandbox/                   python_interpreter 的受限执行服务
  tests/                     后端跨包测试
  pgkit.py / shared_infra.py 跨包共享的 PG 与基础设施纯函数
  Dockerfile requirements.txt alembic.ini migrations/

agent/                       Agent 编排、检索与安全层；详见 agent/README.md
  graphs/agentflow/          状态化 Agent 编排（LangGraph）：检索、改写重试、人工审批、跨进程恢复
  retriever/kgraph/          图谱检索：术语共现建图、多跳查询、Text2Cypher 防护
  retriever/llmwiki/         LLM Wiki：三道门禁、页面与 claims 证据链
  retriever/knowledge/       知识治理：新鲜度、事实冲突检测与裁决
  harness/guardrails/        内容安全：PII 规则、校验位、四出口脱敏

docker/                      部署物料；详见 docker/README.md
  nginx/nginx.conf           反代、SSE 关缓冲、安全响应头
  Dockerfile.parse           解析服务镜像
  Dockerfile.sandbox         沙箱执行服务镜像

evals/                       离线与在线评测体系；详见 evals/README.md
  eval/                      离线评测契约（冻结区：对象、口径、结果不可比标记）
  eval/benchmarks/           公开基准与自建集：FailureSensorIQ 抽样、工业指令语料、多模态分层检索
  evalbench/                 真实 API 评估工作台：多提示词/多参数/多模型，逐轮分支收敛
  evalfmt/                   评测结果格式化与对照

data/                        只读演示种子（data/kg_demo/）；运行期数据写 .data/、runtime/（均被忽略）
docs/                        设计、复核、交付与运维文档（唯一文档入口）
  README.md                  文档总索引与目录归属规则
  reports/                   验收 / 评审 / 评测 / 验证 / 就绪清单等交付证据
  assets/                    README 架构图、检索链路图与界面截图
  runbook/ architecture/ retrieval/ quality/ security/ parsing/ production/ … 主题文档

delivery/                    演示与交付物料
  README.md                  交付包索引：验收命令、证据入口、外发边界
  showcase/                  解析工作台（独立页面 + 契约测试）
  demo/                      冻结演示场景与话术
  career/                    个人面试材料（.gitignore 排除，不随项目发布）

scripts/                     DDL、初始化、运维与测试脚本；详见 scripts/README.md；run_all_tests.ps1 / .sh 是全量测试入口
runtime/                     本机运行产物（上传 blob、截图、临时工作目录；.gitignore 排除）
```

根目录只保留工程入口与治理文件：`README.md` / `README.en.md`、`SECURITY.md`、`CONTRIBUTING.md`、`pytest.ini`、`requirements.txt` / `requirements-base.txt`、`.env.example` / `.env.langfuse.example`、`run-demo.sh`、五套 `docker-compose*.yml` 与 `.github/workflows/ci.yml`。`backend/`、`agent/graphs/`、`agent/retriever/`、`agent/harness/`、`evals/`、`delivery/` 同时加入 `PYTHONPATH`，因此 Python 顶层 import（`webapp` / `parsing` / `agentflow` / `kgraph` / `eval` / `showcase`）保持不变。

## 测试

全量测试要求 PostgreSQL 可用（SQLite 已移除）。测试每个进程使用独立 schema `kb_test_<uuid8>`，结束后自动 `DROP`，不污染业务库。

根目录 `pytest.ini` 已列出 13 个 `tests/` 目录，一条命令跑全部：

```bash
# Windows
powershell -ExecutionPolicy Bypass -File scripts/run_all_tests.ps1
# macOS / Linux
./scripts/run_all_tests.sh

# 等价的手工写法（脚本只是替你补了 DSN 与三个环境变量）
WEBAPP_DATABASE_URL=postgresql://kb:kb_demo_only@127.0.0.1:12505/kb \
LANGFUSE_TRACING=0 PARSING_OFFLINE=1 python -m pytest
```

**2026-12-17 实测：702 passed / 5 skipped / 0 failed**（单进程，容器内 Python 3.11，22.40s；涵盖性能修复、AgentFlow、本地组合评测与结构审计后的全量回归）。
（历史快照：2026-12-14 681 passed、2026-12-08 680 passed，均为当时口径。）

单进程能跑通，靠 `pytest.ini` 里两处配置：

- `--import-mode=importlib`：`agentflow`、`backend`、`eval`、`evalbench` 四家的 `tests/` 都带 `__init__.py`，默认 `prepend` 模式下同名包互相覆盖，收集阶段就 `ModuleNotFoundError`。
- `pythonpath = . backend agent/graphs agent/retriever agent/harness evals delivery`：`backend/tests` 用 `from app.*` 导入，得把 `backend/` 也放进 sys.path；`eval` / `evalbench` / `showcase` 同理。

> 逐套件数量随迭代变化较快，不再在 README 里硬编码明细；以 `pytest -q` 实测为准。依赖安装统一走 `pip install -r requirements.txt`（运行时为 `requirements-base.txt`）。

## 评测与性能

### 公开检索基准（`evals/evalbench/`，nDCG@10）

| 配置 | nDCG@10 |
|---|---:|
| BM25 基线 | 16.29% |
| bge-m3 向量 | 33.93% |
| bge-m3 + 重排 | **36.09%** |

三个负结果（前缀、融合、弱基线对照）保留在 `evals/evalbench/iterations`，不删差数据。中文集补了 CMRC 2018，生成质量用 RAGTruth 与自建 span 级幻觉评测。

### 已落地的性能改造

| 版本 | 改造 | 实测 |
|---|---|---|
| v1.3.0 | 向量从外部库切到 pgvector + HNSW | 143 候选 69ms → **2.2ms** |
| v1.3.1 | SQLAlchemy Engine 连接池（只接池不接 ORM） | 端到端 18.59ms → **3.77ms** |
| v1.3.2 | stdout 单行 JSON + trace_id 贯穿 | 请求、任务、审计可用同一 id 还原 |
| v1.3.3 | 查询向量缓存（LRU 512 / TTL 1800s） | 同一问省 **325ms**，检索 p50 855 → 529ms |
| v1.3.4 | 自适应重排（`s1−s2 ≥ 0.05` 跳过 rerank） | 检索 mean **814 → 701ms（−14%）**，R@5 −0.75~−1.0pt；p95 本轮复跑未见稳定下降 |
| v1.3.5 | 提示词缓存修复（system 固化 + 参考前置 + usage 采集） | 同问题命中 **0 → 99.3%**，重复问 678 → 26ms；新问题 60–65%（长 prompt 7.2%） |
| v1.3.6 | 参考内容上下文预算（3 层：3000/1200/160 字符） | 超长问答 prompt **3535 → 1946（−45%）**，命中率 7.2% → 98.7%；未超限问答零裁剪 |

参数收敛结论：公开集采纳 `temperature=0.2`（A 组）；重排深度 20 仍最优。2026-11-27 的 482 项全量测试、3000/12000 双池复核与公开基准复跑见 `docs/reports/review/retrieval-param-review-2026-11-27.md`；历史方法与逐项推导见 `docs/reports/evaluation/retrieval-param-convergence.md`、`docs/reports/evaluation/cmrc-chain-evaluation.md`、`docs/reports/evaluation/cmedqa-retrieval-evaluation.md`。

## 文档导航

完整索引见 [`docs/README.md`](docs/README.md)：按“先读 / 架构 / 检索与治理 / 解析与安全 / 生产化 / 变更记录”分组，覆盖 `docs/` 下全部页面。**所有报告（验收 / 评审 / 评测 / 验证 / 就绪 / 可观测体检）统一在 [`docs/reports/README.md`](docs/reports/README.md)**。常用入口：

| 主题 | 文档 |
|---|---|
| English README | [`README.en.md`](README.en.md) |
| 版本与改动 | `docs/archive/CHANGELOG.md`、`docs/reports/change-manifest.md` |
| 结构与交付审计 | [`docs/reports/review/docs-and-repo-structure-audit-2026-12-17.md`](docs/reports/review/docs-and-repo-structure-audit-2026-12-17.md)、[`docs/reports/performance/2026-12-17-p5-performance-audit.md`](docs/reports/performance/2026-12-17-p5-performance-audit.md) |
| 架构复核 | `docs/reports/review/architecture-review.md`、`docs/reports/assessment/enterprise-readiness.md` |
| 上传与解析 | `docs/architecture/async-upload.md`、`docs/parsing/01–07`、[`mineru-local.md`](docs/parsing/mineru-local.md) |
| 权限与安全 | `docs/architecture/permission-model.md`、`docs/architecture/department-permission.md`、`docs/reports/review/rate-limit-and-security-review.md`、`docs/content-safety/01–02`、`docs/security/llm-safety-positions.md` |
| 知识治理 | `docs/knowledge/01–02`、`docs/knowledge/04-design.md` |
| 知识资产三层 | [`kg-three-layers.md`](docs/architecture/kg-three-layers.md)：本体 / 引用 / 实体图的定义、生成与更新口径 |
| 三路取证 | `docs/kb-routes/01–05` |
| 缓存与恢复 | `docs/cache-recovery/01–02` |
| 可观测与成本 | [`observability-langfuse.md`](docs/production/observability-langfuse.md)、[`prompt-caching.md`](docs/production/prompt-caching.md)、[`latency-report.md`](docs/perf/latency-report.md) |
| 生产化 | `docs/production/00–09`、`docs/runbook/deployment-guide.md`、`docs/runbook/operations.md` |
| 队列 | [`celery-queue.md`](docs/architecture/celery-queue.md) |
| 多轮与结构化 | [`conversational-context.md`](docs/retrieval/conversational-context.md)、[`docai-pipeline.md`](docs/parsing/docai-pipeline.md) |
| 工具与沙箱 | [`tool-layer.md`](docs/architecture/tool-layer.md)、[`security-hardening.md`](docs/security/security-hardening.md) |
| 设置与提示词 | [`settings-and-prompts.md`](docs/retrieval/settings-and-prompts.md)、[`llm-channel-deepseek.md`](docs/retrieval/llm-channel-deepseek.md) |
| 模型分档与检索策略 | [`model-profiles.md`](docs/architecture/model-profiles.md)：云端 / 本地四档参数、参数与提示词版本、向量回填、重排归属 |
| 本地模型评测报告 | [`model-eval-qwen4-a3b.md`](docs/reports/model-eval-qwen4-a3b.md)：18 题评测、参数收敛、融合修复前后对比、受控延迟 |
| 选型决策 | [`rbac-decision.md`](docs/security/rbac-decision.md)、[`vector-backend.md`](docs/retrieval/vector-backend.md)、[`model-recall-convergence.md`](docs/reports/evaluation/model-recall-convergence.md) |
| 评测 | `docs/quality/evaluation-plan.md`、`docs/reports/evaluation/evaluation-report.md`、[`multimodal-retrieval-strata.md`](docs/reports/evaluation/multimodal-retrieval-strata.md)、`docs/reports/evaluation/retrieval-param-convergence.md`、`docs/reports/review/retrieval-param-review-2026-11-27.md`、`docs/reports/evaluation/image-retrieval-baseline.md` |
| 测试 | 本文件 §测试（一条命令跑 13 个套件）、[`pytest.ini`](pytest.ini)、`scripts/run_all_tests.ps1` / `.sh` |
| 对外接口 | `docs/retrieval/mcp.md` |
| 排障记录 | `docs/runbook/troubleshooting.md` |
| 工程规范 | `docs/conventions/HARNESS.md`、`docs/conventions/git-conventions.md` |
| 组织模型 | `docs/architecture/org-model-change-plan.md`、`docs/architecture/multi-user-hardening.md` |

## 配置

配置全部走环境变量，模板见 `.env.example` 与 `.env.langfuse.example`（均为脱敏占位）。常用分组：

| 组 | 键 | 说明 |
|---|---|---|
| 应用 | `APP_NAME`、`ENV`、`DEBUG`、`LOG_LEVEL`、`CORS_ORIGINS` | 运行模式与日志 |
| 认证 | `JWT_SECRET_KEY`、`JWT_ALGORITHM`、`ACCESS_TOKEN_EXPIRE_MINUTES`、`REFRESH_TOKEN_EXPIRE_DAYS` | 生产环境禁止默认密钥启动 |
| 数据库 | `POSTGRES_*`、`DB_POOL_SIZE`、`DB_MAX_OVERFLOW`、`WEBAPP_DATABASE_URL`、`WEBAPP_DB_SCHEMA` | pgvector 扩展需在建库镜像中预装 |
| 缓存/队列 | `REDIS_*`、`REDIS_CACHE_DB`、`REDIS_BROKER_DB`、`REDIS_RESULT_DB`、`WEBAPP_REDIS_URL`、`WEBAPP_QUEUE_BACKEND` | 多 DB 隔离；队列后端 `auto/celery/inline` |
| 可观测 | `LANGFUSE_HOST`、`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY`、`LANGFUSE_PAYLOADS`、`LANGFUSE_TRACING` | 未配 key 全 no-op；`PAYLOADS=0` 只记计数不记正文 |
| 沙箱 | `WEBAPP_SANDBOX_ENABLED`、`WEBAPP_SANDBOX_URL`、`WEBAPP_SANDBOX_TIMEOUT_S` | 默认 off；开则 `python_interpreter` 可用，需 sandbox 容器在线 |
| 存储 | `STORAGE_BACKEND`、`MINIO_*`、`LOCAL_STORAGE_DIR` | MinIO 或本地 |
| 模型 | `DEEPSEEK_*`、`EMBEDDING_*`、`LLM_FALLBACK_TO_EXTRACTIVE` | 无 Key 时降级 |
| 上传 | `MAX_UPLOAD_SIZE_MB`、`UPLOAD_CHUNK_SIZE_MB`、`MAX_BATCH_FILES`、`MAX_CHUNK_CONCURRENCY` | 分片与并发 |
| 检索 | `WEBAPP_VECTOR_BACKEND`、`WEBAPP_RERANK_PROVIDER`、`WEBAPP_FRESHNESS_ENABLED`、`ADAPTIVE_RERANK_MARGIN` | 向量后端、重排、新鲜度开关 |
| 检索路由 | `WEBAPP_RAG_ROUTE_VECTOR/GRAPH/WIKI`、`WEBAPP_RAG_GRAPH_HOPS`、`WEBAPP_WIKI_SCENARIO` | 默认只开向量；图谱需 Neo4j `graphrag` profile |
| MCP | `MCP_ENABLED`、`MCP_SERVICE_KEY`、`MCP_TENANT_ID`、`MCP_USER_ID` | 默认关闭 |

## 已知限制

- **组织口径**：单组织 + 多用户多部门；多租户只写方向，未实现。`backend/` 的 `tenant_id` 是历史命名，改造方案在 `docs/architecture/org-model-change-plan.md`，代码尚未改。
- **没有部门级权限**：部门只用于成本/限流统计维度，授权仍靠角色与显式 ACL。
- **未做压测与容灾演练**：无 P95 首 token 基线、无主备切换 RTO/RPO、无告警通道；单机 Compose，非高可用部署。
- **解析边界**：已接入本地 MinerU（basic 档，版面/表格/公式/扫描件 OCR 可用）；但表格截图不做多模态检索、双栏复杂版式未专项调优、`standard` 档需 8 GB 显存故默认关闭，MinerU 不可用时回退 pypdf 文本层。
- **Milvus 仅作对照**：默认主链路走 pgvector，Milvus 不进默认编排。
- **图谱 / Wiki 是演示规模**：图谱是术语共现图（非语义图谱）；Wiki 任务状态在进程内存，多副本 / 重启会丢；增量重建与跨项目 Neo4j 权限未做。详见 `docs/kb-routes/01-design.md`。
- **隔离强度**：多用户隔离靠代码约束与 schema 约定，不是数据库约束；漏写过滤条件就是越权风险，生产需配越权用例集。
- **演示口令**：`admin/admin123`、`admin@demo.local/Admin@12345` 仅用于本地；默认密钥与演示数据不得用于生产。

## 版本

当前 **v1.8.0**（2026-12-17）：全链路性能专项与 AgentFlow 并发修复、本地 Strata + 硅基流动向量/重排组合评测与 P2 退避算法接入、商业交付结构审计（构建边界 / 依赖单一事实源 / CI / 目录入口文档），全量测试 **702 passed / 5 skipped**。版本坐标与逐项改动见 `docs/archive/CHANGELOG.md`；性能与参数收敛的实测记录见 `docs/reports/performance/2026-12-17-p5-performance-audit.md` 与 `docs/reports/evaluation/`。
