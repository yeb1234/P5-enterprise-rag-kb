# 项目整体改进日志

> **记录范围**：2026-11-11 ~ 2026-11-12（项目开发前两日）全部已完成的改进与修正。
>
> **版本坐标系**（本日志的标注依据，均来自仓库内可核对的文档与配置）：
> - 仓库于 **2026-11-12 19:12** 初始化（`4992bed`），首日全部成果在**同一次基线提交**中纳入版本管理。因此 §2 条目统一标 `v0.1 基线 / 4992bed`，并按各模块自带的版本标识细分，不写「待补充」。
> - 骨架与方案：`v0.1 骨架`（`README.md` §1.2、`docs/archive/next-version-messaging-and-plugins.md`）、`方案 v0.2`。
> - 评测体系：`EVAL-PLAN@0.1.0`、14 个对象 `@0.1.0`（`eval/config/registry.json`）、`cases_v0.1.0` / `fixtures_v0.1.0`、`eval-record/v0.1`。
> - 演示物料：`DEMO-KBQA-EVAL-001` 场景版本 `1.0.0`（`demo/scenario.json`）。
> - 演示切片：`webapp/main.py` 的 `version="0.2.0-demo"` → **`1.0.0`（2026-11-16 定版）**；静态资源 `v=3 → v=5 → v=9 → v=10 → v=11 → v=15`。
> - 评估工作台：`METRICS@1.0.0 → 1.1.0 → 1.2.0`、`self_built_v1`、分支 `eval/v1…v4` / `demo/v1` 与 commit。
> - **事实源**：`git log`、`.workbuddy/memory/2026-11-11.md`、`2026-11-12.md`、`MEMORY.md`、`README.md`、`webapp/README.md`、`docs/` 全部文档及各配置文件版本字段。
>
> **定位**：开发框架骨架 + 工程实现版（A/B 档），非上线交付版。
> **统一列**：版本或日期 ｜ 改进项名称 ｜ 改动说明 ｜ 影响范围 ｜ 备注。

---

## v1.8.0 · 2026-12-17 · 性能专项、本地模型评测与商业交付结构收敛

> 一句话：全链路性能与 AgentFlow 并发修复落地；本地 Strata + 硅基流动向量/重排完成 P5 组合评测并接入 P2 退避算法；按商业交付级审计补齐构建边界、依赖单一事实源、CI 与目录入口文档。

| 项 | 改动 | 影响范围 | 备注 |
|---|---|---|---|
| 性能专项（`a5e69cb`） | SSE 流式解阻与同步 DB 下放；入库预计算向量与在线 single-flight；三路检索缓存并行；前端路由懒加载/gzip/流式批量渲染/轮询条件化；连接复用与 metrics 缓存 | webapp / React | 详表见 `docs/reports/performance/2026-12-17-p5-performance-audit.md` |
| AgentFlow | 并发、tracer 与 PG checkpointer 修复，补测至 36 条 | agent/graphs | 生产骨架只做最小依赖修复 |
| 本地模型与组合评测 | 扫描本机 7800XT + Strata 本地 LLM；跑完 P5 + Strata + 硅基流动向量/重排评估；P5 引入 P2 向量/重排退避算法并补单测 | backend/webapp/retrieval | `docs/reports/evaluation/p5-strata-siliconflow-combo-2026-12-17.md`、`strata-local-model-2026-12-15.md` |
| 商业交付结构审计 | 输出 P0/P1 审计；新增三份 `.dockerignore`、Webapp 镜像显式 COPY、`npm ci`；修复真实断链与报告索引 | 构建 / 文档 | `docs/reports/review/docs-and-repo-structure-audit-2026-12-17.md` |
| 依赖与 CI | `requirements-base.txt` 作为运行时单一事实源（补齐 langgraph、pydantic-settings、minio、pymilvus）；CI 改 Python 3.11 + 前端 Node 22 + 五套 compose 校验 + `scripts/check_docs.py` | CI / 镜像 | `requirements.txt` 只追加 pytest/httpx/numpy |
| 环境样例与遗留物 | 新增 `.env.langfuse.example`，补齐 `.env.example` 的 `WEBAPP_APP_PG_PASSWORD`/`NEO4J_AUTH`；归档 mock 与根 `blobs/`，删除运行日志残留 | 部署 / 仓库 | 五套 compose 用样例 env 通过 `config -q` |
| 版本与入口文档 | 项目版本统一 v1.8.0（README / FastAPI / frontend）；补齐 `backend/`、`agent/`、`evals/`、`scripts/`、`docker/`、`frontend/`、`data/` README，新增 `SECURITY.md`/`CONTRIBUTING.md` | 文档 | 2026-12-17 全量测试 `702 passed, 5 skipped` |

---

## v1.7.3 · 2026-11-30 · 重排模型 A/B：Qwen3-Reranker-8B 比 bge 高 5.3pt H@1

> 一句话：在公平候选上重测重排，现有 bge-reranker-v2-m3 只抬 H@5、不抬 H@1；
> Qwen3-Reranker-8B 在块级 top20 上 H@1 +5.3pt、H@5 +5.9pt，是这一轮唯一正结果。

| 项 | 改动 | 影响范围 | 备注 |
|---|---|---|---|
| `eval/benchmarks/multimodal_retrieval/rerank_tag.py` | **新增**：固定候选换重排模型；`--unit {page,chunk}`、`--indices-from`、`--limit`；输出 `retrieval_strata_detail_<tag>.jsonl` + `rerank_<tag>.json` | 评测 | chunk 模式按生产口径先算块级 top20，再重排、按页去重 |
| `report/evaluation/multimodal-retrieval-strata.md` | 新增 9.6：重排单位（页级 vs 块级）、Qwen3 对比、延迟、端到端 429 未测成 | 文档 | 旧「重排 +4.9pt」作废，原因同 9.1 的基线错位 |

**关键数字（同一批 305 题、同一套 bge-m3 块级候选）**

| 配置 | H@1 | H@5 | H@10 | MRR |
|---|---|---|---|---|
| 纯向量 | 0.541 | 0.738 | 0.797 | 0.630 |
| + bge-reranker-v2-m3 | 0.531 | 0.767 | 0.810 | 0.631 |
| + Qwen3-Reranker-8B | **0.584** | **0.826** | **0.836** | **0.689** |

- 页级重排是错单位：1,000 题上 bge 页级 H@1 42.5%（比纯向量 −7.8pt），Qwen3 页级 51.4%。
- 延迟（20 候选 × 2,000 字符）：bge 0.52–0.73s，Qwen3-8B 1.28–1.45s。
- 端到端未测成：网关配额耗尽，305 题 292 个 429、p50 56s，结果作废删除；恢复后重跑
  `run_gen.py --detail-tag n305-chunk-qwen8b --tag n305-rr-qwen` 即可。

---

## v1.7.2 · 2026-11-30 · 检索/答题复测：修基线 bug，三件优化全是零结果

> 一句话：换 embedding、表级索引、证据打包/去重各跑一遍，端到端一分没涨；
> 顺带发现旧检索基线的 query 向量和语料块不在同一向量空间，40.2%/45.1% 作废。

| 项 | 改动 | 影响范围 | 备注 |
|---|---|---|---|
| `eval/benchmarks/multimodal_retrieval/embed_alt.py` | **新增**：换模型重嵌（`--model/--tag/--batch-size/--conc/--limit`），产出 `vec_<tag>_{chunks,queries}.npy` | 评测 | 冒烟时 `limit` 未截断 texts 会写坏 memmap，已修 |
| `table_index.py` | **新增**：`<table>` → 表级 chunk（表头随行、超 1,800 字符按 12 行开窗），7,454 条 / 7,385 张表 | 评测 | 支持 `--build` / `--embed <tag>` |
| `eval_table_retrieval.py` | **新增**：页级 vs 表级 vs RRF，页级口径 | 评测 | 表级 H@1 0.343 vs 页级 0.402，负结果 |
| `eval_retrieval.py` | 加 `--tag`；非 bge 不读旧重排缓存；输出带 tag 文件名 | 评测 | 基线必须 `np.memmap(shape=(done,dim))`，`np.load(mmap_mode)` 会报 pickled object |
| `run_gen.py` | 加 `--pack {plain,table}`、`--detail-tag`、`--system {base,multi,cautious,audit}`；页级去重后补位；`page_label` 带 `page=N/M` | 评测 | table 模式按预算保整表、截断时留表头并注「余 N 行」 |
| `compare_retrieval.py` / `compare_gen.py` | **新增**：配对比较 + McNemar；后者剔除任一侧 429 | 评测 | McNemar 的 `max(0, |b-c|-1)` 修正，否则小差异会输出 p>1 |
| `report/evaluation/multimodal-retrieval-strata.md` | 新增第九节：基线错位、Qwen A/B、表级负结果、打包/去重零结果、多选瓶颈；顶部旧结论加更正提示 | 文档 | 旧 40.2%/45.1%、125 题 56% 口径停止引用 |
| 向量产物（gitignore） | `vec_bge-m3-cloud_*`（公平基线）、`vec_qwen3-8b_*`（4096 维 / 369 MB） | 本地数据 | 均不入库 |

**关键数字**

- 基线对齐：同端点重嵌 bge-m3，块 cos 0.9994–0.9999（对齐），旧 query cos 0.775–0.841（错位）；
  公平基线 H@1 **0.503** / H@10 0.758 / MRR 0.590。
- 换模型：Qwen3-Embedding-8B H@1 0.544（+4.1pt，p=0.022）/ H@10 0.882（+12.4pt）；
  但 305 题端到端 0.502 vs bge+重排 0.472，配对 −0.4pt（p=1.0），证据命中 78.0% → 86.9%。
- 表级检索：H@1 0.343 / H@10 0.678（页级 0.402 / 0.789），RRF H@1 0.234。
- 打包：305 题 plain 0.485 / table 0.459（配对 +1.5pt，p=0.45）；页去重 0.472（+1.1pt，p=0.55）。
- 多选瓶颈：命中题里单选 63.3% / 多选 38.9%；三版提示词总体 0.472–0.511，全不显著；
  113 道多选题 107 道题干无任何多选提示。

---

## v1.7.1 · 2026-11-30 · 测试入口收敛：一条命令跑全量，CI 跟上

> 一句话：13 个 `tests/` 目录原本要靠 `for` 循环逐目录跑（四家都有 `__init__.py`，同进程会重名冲突），
> 现在根 `pytest.ini` 一处声明即可 `pytest` 一条命令跑完，667 条全绿。

| 项 | 改动 | 影响范围 | 备注 |
|---|---|---|---|
| `pytest.ini` | **新增**：`testpaths` 列 13 个目录，`pythonpath = . backend`，`--import-mode=importlib` | 测试 | importlib 模式解决 `agentflow/backend/eval/evalbench` 四家 `tests` 包互相覆盖；`backend` 进 pythonpath 供 `from app.*` |
| `scripts/run_all_tests.ps1` / `.sh` | **新增**：自动从 `.env` 取 DSN，补 `PYTHONPATH/LANGFUSE_TRACING=0/PARSING_OFFLINE=1`，`-k` 可过滤 | 测试 | 不设 `PYTHONPATH` 时根模块 import 会失败 |
| `.github/workflows/ci.yml` | 测试步从三个目录改为 `pytest` 全量，补 `PARSING_OFFLINE=1` | CI | 目录列表写死在 CI 里会跟代码脱节 |
| `kgraph/tests/test_kgraph.py` | 修 `test_match_entities_longest_first_and_capped` | 测试 | `match_entities` 默认上限在 `384b16a` 由 3 改 5（docstring 写明原因），用例仍按 3 断言属陈旧；改为显式传 `limit=3` 验截断语义，另加一条断言默认值下四条全留 |
| `README.md` / `README.en.md` / `docs/README.md` | 测试段改单命令口径与 667 实测；结构段补 `eval/benchmarks/`、`pytest.ini`、脚本入口；索引补多模态分层检索 | 文档 | 原「必须逐目录跑」的说明已失效 |
| `README.md` / `README.en.md` | 补齐 v1.5–v1.7 的能力表（多轮指代、DocAI 四段、工具层、沙箱、提示词版本化、Celery 队列）；新增「Langfuse 实时运行页面」章节与三张真实截图；快速开始补 Langfuse / sandbox 起法 | 文档 | 截图分别是 trace 页、指代改写 chip、DocAI 表格还原，均来自本地实跑 |

**实测**：`pytest`（单进程）= **667 passed / 0 failed，35.84s**。分套件：webapp 346、kgraph 60、backend 38、agentflow 36、guardrails 34、llmwiki 25、knowledge 23、parsing 22、evalfmt 22、cache 19、evalbench 16、eval 14、showcase 12。

---

## v1.7.0 · 2026-11-30 · 解析队列换 Celery + Redis（多副本下的状态正确性）

> 一句话：把 `webapp/queue.py` 的「线程 + Semaphore」演示替身换成 Celery worker 消费 Redis，
> 前提是「一个公司多人大量使用」。`documents` 仍是唯一事实源，`/api/system/busy` 字段一个没改。

| 项 | 改动 | 影响范围 | 备注 |
|---|---|---|---|
| `webapp/celery_app.py` | **新增**：Celery 实例，broker=Redis，无 result backend | 队列 | `imports=("webapp.tasks",)` 必须显式声明，否则 worker 启动后 `[tasks]` 为空、任务被判 NotRegistered **直接丢弃** |
| `webapp/tasks.py` | **新增**：`kb.ingest_document`，3 次指数退避，耗尽后标 error | 队列 | 业务失败在 `analyze_document` 里已落 error，不会进重试分支 |
| `webapp/queue.py` | **重写**：`auto/celery/inline` 三后端；Redis ZSET 登记活跃与排队；`SET NX EX` 幂等锁；投递失败当场降级 | 队列 | `get_busy_state()` 原 6 字段不动，新增 `backend` |
| `docker-compose.showcase.yml` | 新增 `worker` 服务（`-c 4 --max-tasks-per-child=50`），共用 `kb-webapp-data` 卷；webapp 补 `WEBAPP_REDIS_URL` + `WEBAPP_QUEUE_BACKEND` | 部署 | worker 必须用 `python -m celery` 启动并设 `PYTHONPATH=/app`，否则任务一接到就 `No module named 'pgkit'` |
| `requirements.txt` / `webapp/Dockerfile` | 加 `celery>=5.4,<5.6` | 依赖 | 锁 `<5.6`：5.6+ 的 kombu 要求 redis-py ≥ 6.1，本项目是 5.3.1 |
| `webapp/tests/conftest.py` | 钉 `WEBAPP_QUEUE_BACKEND=inline` | 测试 | 不钉的话，本机有 Redis 时单测会真投 Celery，行为随机器变化 |
| `webapp/tests/test_queue_backend.py` | **新增** 12 用例 | 测试 | 后端切换 / 契约 / 幂等 / 失败兜底 / Redis 状态 / 幽灵成员清理（有 Redis 才跑） |
| `docs/architecture/celery-queue.md` | **新增** | 文档 | 三后端、ZSET 结构、幂等三重保障、重试边界、部署要点 |

**实测**（Windows + 隔离 Redis 库 + `--pool=solo -c 1`）：单任务 2.07s / 1.81s（与 `ANALYZE_SIM_SECONDS=1.8` 吻合）；
4 任务连投，0.6s 后 `active=1 / queued=3`（active 是第一个、排队依次是后三个），10s 后全部归零。
**容器端到端**（`kb-worker` prefork 4 并发）：上传前 `0/0`，上传后 0.5s `active=1`，9.5s 后归零且文档 `status=ready, chunk_count=1`。

**测试**：全仓 **362 passed**（webapp+guardrails+agentflow，含新增 12 条）。

**没做**：Flower 图形化监控、result backend（会制造第二个事实源）、队列优先级、worker 自动扩缩。

---

## v1.6.0 · 2026-11-30 · 业务工具层（MCP 从「检索出口」扩成「能查也能做」）

> 一句话：把硬编码的 4 个检索工具改成注册表，补齐权限 / 超时 / 副作用 / 审计四件事，
> 并加三个「做」的工具。改动只落在工具层，主链路 `/api/chat` 一行未动。

| 项 | 改动 | 影响范围 | 备注 |
|---|---|---|---|
| `webapp/toolregistry.py` | **新增**：`ToolSpec` 四声明、参数校验（JSON Schema 子集）、`ThreadPoolExecutor` 超时、`tool_calls` 审计、`stats()` | 工具层 | 新增工具只写 handler + `register`，不改路由 |
| `webapp/tools_business.py` | **新增**：`create_ticket` / `get_ticket_status` / `trigger_reparse` | 工具层 | 覆盖写 / 读 / 异步写三种语义 |
| `webapp/routers_mcp.py` | 4 个检索工具迁入注册表；`tools/list`、`tools/call` 走注册表；新增 `GET /api/mcp/tools`、`GET /api/mcp/stats` | 工具层 | 检索返回形状（`routes_requested` / `hits` / `meta`）保持不变 |
| `scripts/pg_init.sql` | 追加 `tool_calls` / `agent_tickets` / `reparse_requests` | 数据层 | `tool_calls` 结构上就没有装原文的列 |
| `webapp/tests/test_toolregistry.py` | **新增** 18 用例 | 测试 | 声明 / 权限 / 参数 / 超时 / 建单-查单闭环 / 审计 / 指标 |
| `.github/workflows/ci.yml` | 补跑 `agentflow/tests` | CI | 之前 25 个用例在 CI 里没跑，是覆盖缺口 |
| `docs/architecture/tool-layer.md` | **新增** | 文档 | 含边界：超时杀不掉线程、无自动重试、未接 MES/ERP |

**测试**：全仓 **601 passed**（webapp+guardrails+agentflow 350、knowledge/cache/kgraph/llmwiki/parsing/showcase 161、eval 14、evalbench 16、evalfmt 22、backend 38）。

**没做的**（明确写在 `docs/architecture/tool-layer.md` §6）：工具级限流、线程池按类型隔离、真接 MES/ERP 连接器、超时后的协作式取消。

---

## v1.5.0 · 2026-11-30 · 文档结构化、多轮指代与型号召回收敛

> 这一轮三件事的共同点是：都不是"加功能"，而是**把已经在做的事做到可核对**。
> 文档结构化把中间产物摊开给人看；多轮指代把"模型看不见的历史"变成 prompt 里的一块；
> 型号收敛把判据从"能跑通"换成"搜得到"。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-30 | **文档结构化四段流水线** | 新增 `/api/docai/analyze` + `/api/docai/methods`，把业界 Document Intelligence 的版面/识别/结构/语义四段摊开，每段带 `status`/`ms`/`detail`；前端双栏对照 + SVG 版面坐标（bbox 原生 0~1，换分辨率不偏） | `webapp/routers_docai.py`、`static/docai.js` + `docai.css` | ①③ 是规则级实现，不跑版面模型；PDF 页面图用 pypdfium2 渲，避开 AGPL 与 poppler |
| 2026-11-30 | **多轮上下文与指代消解** | 历史进 prompt（最近 3 轮、标注"不是知识依据"）+ 按需问句改写（检索命中 <2 才触发、只有真多捞到才采用）；顺带修 `_persist` 按会话去重导致多轮丢失的幂等 bug | `webapp/conversational.py`、`providers.py`、`rag.py`、`routers_chat.py` | badcase「对，就是那个鼠标」**零额外延迟**答对；改写结果通过 `meta.rewrite` 下发，前端挂提示条，不静默篡改 |
| 2026-11-30 | **型号召回收敛** | 三份公开厂家手册 + 两份政府采购合同做硬样本，gold 全部人工读图；文本层 0%→100%（加跨行拼接）、MinerU 把 `□` 吞成空导致 10%；落地 `modelstring.py` 与 `models` 字段 | `webapp/modelstring.py`、`evalfmt/industrial/model_recall_eval.py`、`routers_docai.py` | 结论是"两条路互补"而非"选一条"；线上实测 `only_in_layer=18`，全部是带 `□` 的型号 |
| 2026-11-30 | **补 CI** | 新增 `.github/workflows/ci.yml`（PostgreSQL service + Python 3.13 + pytest）与根 `requirements.txt` | `.github/workflows/`、`requirements.txt` | 仓库此前零 CI，271 条单测只能靠人记得跑；本地复跑 305 passed |

---

## v1.0.0 · 2026-11-16 · 真基础设施全链路跑通与定版

> **1.0 的含义**：**「开发框架骨架 + 工程实现版」的 1.0**，不是「可上线产品 1.0」。
> 判据是「真 PG + 真 Redis + 真 Milvus + 真外部模型四件都实跑过、数字可复现、未做的部分明确标注」，
> 而不是「功能齐全」。未做清单见 `docs/production/07-remaining-work.md`（20 项，逐项三态）。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **版本号定版 `1.0.0`** | `webapp/main.py` 的 FastAPI `version` 由 `0.2.0-demo` → `1.0.0`；`frontend/package.json` 由 `0.1.0` → `1.0.0`；打 annotated tag `v1.0.0` | `webapp/main.py`、`frontend/package.json` | 无测试断言该字符串；`/api-docs` 显示版本随之更新 |
| 2026-11-16 | **部署文档去 SQLite 残留** | `docs/runbook/deployment-guide.md` 三处仍写「`webapp` 用 SQLite、无 Dockerfile、容器内多副本状态冲突」——均已过期。改为「有 `webapp/Dockerfile`、跑真 PG、走 `run-demo.sh` 的 build+run 路线」，并把多副本冲突点更正为**进程内队列与进程内限流闸** | `docs/runbook/deployment-guide.md` §2 项①、§2.1 说明、§5 解析服务边界 | 这三处会直接误导腾讯云上线步骤，不是文风问题 |
| 2026-11-16 | **新增剩余工作清单** | `docs/production/07-remaining-work.md`：20 项缺口逐项标「未做 / 只设计 / 半成品」，附阻塞原因、做完的判断标准、建议顺序（本周 / 演示前 / 生产前）与新环境启动陷阱 | `docs/production/`、`00-overview.md` §3/§8 | 逐项回代码核过（如 `rag.py:154` 仍读 PG 文本列），非凭印象 |

**1.0 定版的实测证据（2026-11-16 本机全量重跑，无任何预设环境变量，全部走 `.env` + `docker-compose.infra.yml`）**

| 项 | 结果 |
|---|---|
| 单测（webapp + parsing + knowledge + cache + guardrails + showcase） | **231 passed**（44.34s） |
| `backend/` 单测 | **26 passed** |
| `eval/` 单测 | **14 passed** |
| `evalbench/` 单测 | **16 passed** |
| 端到端自测（打容器里的真服务） | **33/33 `DEMO_READY`** |
| showcase 集成校验 | **31/31 `INTEGRATION_READY`** |
| demo 物料自检 | **16/16** |
| 基础设施自检 `verify_infra.py` | **`INFRA_READY`**（3.93s）：PG 20 表 / 限流种子无偏差；Redis `limit=3` 内存 6 次 vs Redis 3 次 = **放大 2.0×**；Milvus 存活 83 条 / 覆盖 46 文档 / 错 tenant 命中 0 |
| 前端 | `node --check` ×3 通过；`npm run build` 通过 |
| 冻结区 | `git diff main..HEAD -- eval/ demo/` **零 diff** |
| **真外部模型链路**（LLM `deepseek-v4.1-flash-1017` + 硅基流动 bge-m3 嵌入 + bge-reranker 重排） | 冷启首字 **23.84s** / 200 tokens / 4 sources / `degraded=False`；**热态首字 1.56s**，两次总时长 3.50s、5.64s |
| 容器 | `kb-pg` `kb-redis` `kb-etcd` `kb-minio` `kb-milvus` `kb-webapp` `kb-showcase` **七个全 healthy** |

> 冷启 23.84s vs 热态 1.56s 是 DeepSeek 推理模型的固有抖动（此前实测 13–58s）。
> 上线若要改善首字体验，只能换非推理档或预热，**不是本次能修的 bug**。
>
> 本版**没有**改变 `eval/` `demo/` 任何冻结口径；`__TBC__` / `NOT_COMPARABLE` / `real_api` 阻断语义保持原样。

---

## v1.2.0 · 2026-11-16 · 公开检索基准（`evalfmt/publicbench`）与三个参数的收敛过程

> **为什么加这一层**：v1.1.0 的自建多格式评估回答「管道通不通」，回答不了「检索算法选得对不对」。
> 后者需要公认数据集 + 同数据基线 + 调参/测试切分，三者缺一，数字就只能自说自话。
> 数据集：**CmedqaRetrieval**（C-MTEB / MTEB 收录的中文医疗问答检索集），
> 100,001 passage / 3,999 query / 7,449 相关性对，全量计算不抽样。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **新增公开基准 `evalfmt/publicbench.py`** | 国内源（`hf-mirror.com`）下载 3 个 parquet → 全量向量化（磁盘缓存、断点续跑）→ BM25 词法基线 → Recall@k / nDCG@10 / MRR | `evalfmt/`（与冻结的 `eval/`、`evalbench/` 平级） | 10 万条嵌入约 60 分钟一次，之后走缓存秒级 |
| 2026-11-16 | **新增执行与报告 `publicbench_run.py`** | 按 query-id 哈希切 **调参集 2429 / 测试集 1570**；三步扫参（BM25 词项预算 → 融合权重 → 重排深度）；五组配置对比；出单文件 HTML（内联 SVG，零 CDN） | `evalfmt/out/publicbench.{html,json}` | 参数只在调参集选，最终数字报测试集 |
| 2026-11-16 | **修 BM25 三处工程缺陷** | ① 倒排项 `list[tuple]` → `array('i')` 平铺（1800 万项 1GB → 120MB）；② 每条 query 只取 df 最小的 N 项计分（全扫要几十亿次迭代，跑不完）；③ 排序键由「仅 df」改为 **(df, 词项) 全序** | `evalfmt/publicbench.py::BM25` | ③ 是真 bug：`set()` 迭代顺序随 Python 哈希种子变，同一份数据跑出 0.1098 / 0.1105 两个 nDCG |
| 2026-11-16 | **修嵌入与重排的限流处理** | 429 与 5xx 分开：429 给 13 次重试、退避封顶 30s（跨限速窗口），5xx 只给 8s；并发从 4 降到 2（4 路只快 1.4 倍却把重试打满）；检查点改按时间（15s）落盘 | `evalfmt/publicbench.py::_post/embed` | 之前「重试 4 次即抛异常」会让 20 分钟的任务在第 80% 判死刑 |
| 2026-11-16 | **新增重排分数磁盘缓存** | 按（query 原文 + 候选原文）哈希缓存 cross-encoder 分数；候选变了自然 miss，不会拿旧分数糊弄新候选 | `evalfmt/publicbench_run.py::RerankCache` | 600 次调用约 10 分钟；改一行 HTML 重跑不该重烧 |
| 2026-11-16 | **`rrf_fuse` 支持加权** | 加 `weights` 参数。等权融合在本数据上是**负收益**（见下），加权扫描后结论仍是「不融合」 | `evalfmt/publicbench.py` | 兼容原调用，旧单测不变 |

**实测（2026-11-16，测试集 1570 条 query，bge-m3 + bge-reranker-v2-m3，走硅基流动）**

| 配置 | nDCG@10 | Recall@1 | Recall@10 | Recall@20 | MRR@10 |
|---|---|---|---|---|---|
| BM25（词法基线，词项预算 100） | 16.29% | 9.23% | 19.73% | 24.78% | 0.1956 |
| **向量 bge-m3** | **33.93%** | **18.96%** | **42.93%** | **50.86%** | **0.3675** |
| 向量 + 查询前缀 | 31.05% | 17.04% | 38.85% | 47.35% | 0.3417 |
| 向量 + BM25 加权融合 w=0.85 | 31.98% | 16.72% | 41.84% | 50.66% | 0.3416 |

**三个参数的收敛过程（结论都不好看，但都是数据说的）**

| 参数 | 扫描结果 | 结论 |
|---|---|---|
| BM25 词项预算 | 12 项 11.13% / 30 项 14.95% / 100 项 15.18% | 取 **100**。原实现只取 12 项，等于把基线砍弱 4 个点——**基线越弱，向量增益越好看，那是自欺欺人** |
| 融合权重 | w=0.5 → 24.73% / 0.7 → 28.28% / 0.85 → 30.46%，单调升，再往上即纯向量 33.93% | **不融合**。hybrid 是行业标配，但配置由数据决定；这份数据上 BM25 只贡献噪声 |
| 重排深度 | top20 36.09% / top50 36.02%（同子集基线 32.79%） | 取 **top20**，但两档只差 **0.06 个点属噪声**——正确说法是「并列，按成本取浅的」，不是「调出了最优深度」 |

> 报告：`evalfmt/out/publicbench.html`（结论先行 + 三张调参表 + 测试集指标 + 口径局限 + 复现步骤）与 `publicbench.json`。
> 回归：`evalfmt` 单测 **22 passed**（指标 9 + 公开集 13）。
> **换 key 后的链路复验（2026-11-16 深夜）**：`.env` 的嵌入/重排 key 换成用户提供的新 key 后，
> 用 `evalfmt.run_eval` 起隔离实例重跑两个模式，数字与换 key 前完全一致——
> 向量模式 Recall@1 100% / MRR 1.000 / 引用@1 100% / 正确率 100% / 幻觉 0% / 拒答 100% / 陷阱 0%，保真率 100%；
> 词法模式 Recall@1 66.7% / @3 77.8% / MRR 0.704。即**换 key 只影响配额不影响行为**。
> **版本号一致性**：`webapp/main.py` 升 `1.2.0` 时同步把 `frontend/package.json` 由 `1.0.0` → `1.2.0`（否则两处版本各说各话）。
> **口径边界**：绝对分数与 C-MTEB 榜首**不可比**（嵌入走第三方 API、重排只对候选 top-k、无官方 corpus 清洗流程），
> 能讲的只有「同一套数据、同一套指标下的相对差异」。

---

## v1.2.1 · 2026-11-16 · 三阶段延迟探针与重排增益口径修正

> 补丁版本，不引新子系统，只补两处会让结论失真的地方。
> ① 报告里重排耗时曾显示 `0.0s`——因为分数全部命中磁盘缓存；**缓存命中记成 0，会让「重排免费」这种假结论进报告**。
> ② 重排增益的分子分母来自不同批 query（见本节末条）。
> `webapp/main.py` 与 `frontend/package.json` 版本号由 `1.2.0` → `1.2.1`。
>
> 做法：扫参之后补一段现场真调 API 的探针（`--latency-probes`，默认 20 次），三个阶段各自单独计时。

| 阶段 | 单条 query | 说明 |
|---|---|---|
| BM25 检索（词法，纯 Python 倒排） | **110.31 ms** | 词项预算 100 |
| 向量检索（bge-m3，10 万 × 1024 余弦） | **2.57 ms** | 批量 GEMM 摊薄后；单条单独算要 12.6 ms |
| 重排（cross-encoder） | **357.37 ms** | 1 次 HTTP 调用含网络往返，接 top20 候选 |

> **反直觉结论：词法基线比向量检索慢 40 倍**（110.31 ms vs 2.57 ms）。BM25 要在 Python 里扫倒排项逐个累加分数，
> 向量检索是一次 BLAS 矩阵乘。所以「用词法兜底更省资源」这句话在 10 万文档规模上**不成立——它既更不准，又更慢**。
> 唯一在数量级上明显的成本项是**重排**（357 ms 换 +3.30 个点）；要压成本先压它（减候选深度 / 蒸馏 / 本地 ONNX）。
> 本机单线程、不含服务端排队；换机器绝对值会变，**相对量级不会变**。
> 同段也顺手修了口径：重排增益必须与**同一批子集**的不重排基线比（32.79%）。拿 400 条的重排分数减 2429 条全量基线，分子分母不同批，增益会算成 +2.3（正确 +3.30）。

---

## v1.3.0 · 2026-11-16 · 向量层切到 pgvector，Milvus 移出默认启动

> **这一版动的是主链路**：检索不再是「取 JSON 文本 + Python 逐条算余弦」，而是
> `chunk_embeddings.embedding vector(1024)` 上的一条 SQL（过滤 + 排序 + 打分）。
> 决策依据与规模算术见 `production/08-vector-store-decision.md`。
> Milvus 保留代码与文档，但**默认不再启动**——它变成对照实验，不是主链路的一环。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **PG 镜像换带 pgvector 的版本** | `postgres:16-alpine` → `pgvector/pgvector:pg16`（同为 PG 16.16）。旧卷 `kb-infra_pgdata` 保留为回滚快照，新数据在 `kb-infra_pgdata_v2`；迁移走 `pg_dump` + restore，**顺带做了一次恢复演练** | `docker-compose.infra.yml`、`scripts/pg_init.sql` | 核对：20 表 / 105 docs / 143 chunks / 174 向量 / 21 用户 全部一致 |
| 2026-11-16 | **DDL：向量列 + HNSW 索引** | `CREATE EXTENSION vector`（实测 0.8.7）+ `embedding vector(1024)` + `USING hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64)`；174 条向量回填 + 建索引共 **0.39 秒** | `scripts/pg_init.sql`（唯一事实源） | `vec` 文本列保留：回滚路径 + 对拍基准 |
| 2026-11-16 | **检索改一条 SQL，双写两列** | `rag.py` 新增 `_semantic_rank_pg()`：`WHERE model=? AND chunk_id = ANY(?) ORDER BY embedding <=> ?::vector`；写入时同时写 `vec` 与 `embedding`（同一个参数传两遍，省一次往返）；`WEBAPP_VECTOR_BACKEND=pgvector\|python` 可回滚 | `webapp/rag.py`、`.env.example` | 降级**必须留痕**：`mode` 会写成 `pgvector_fallback_python:XXX`，不静默变慢 |
| 2026-11-16 | **Milvus 三件套移入 `profiles: ["milvus"]`** | etcd / minio / milvus 默认 `up` 不再启动；需要对照实验时 `--profile milvus up -d`。`verify_infra.py` 默认跳过 Milvus 并**打印跳过原因**，要验加 `--with-milvus` | `docker-compose.infra.yml`、`scripts/verify_infra.py` | 默认服务从 5 个降到 **2 个**（postgres + redis） |
| 2026-11-16 | **新增 4 项 pgvector 单测** | 语义路径在 `embedding_provider=offline` 时根本不会执行，等于没测：用定长假向量 + 真表把 SQL 路径钉住。覆盖「与纯 Python 排序一致」「分数就是余弦相似度」「开关与降级留痕」「拼错的开关值不得当 python」 | `webapp/tests/test_rag_pgvector.py` | 单测总数 255 → **259** |

**实测（143 候选、1024 维、同一 query、同一模型）**

| 路径 | 耗时 |
|---|---|
| 旧：取 JSON 文本 + 纯 Python 余弦 | **69.45 ms**（取向量 56.98 + 余弦 12.47） |
| 新：pgvector 一条 SQL（复用连接，10 次取中位） | **2.18 ms**（min 1.73 / max 3.92） |
| 加速 | **约 32×** |

> 口径必须说清：143 个候选时 planner 仍选 Seq Scan + Sort，**这 32 倍不是 HNSW 的功劳**，
> 是「把计算搬进 PG + 二进制列（4KB vs 22.2KB）」的功劳。HNSW 要等数据量上去才显效。

**A13 对拍（单次抽样）**：分数最大绝对差 **8e-08**、top-10 集合重合 **10/10**、top-4 **3/4**、顺序**不完全一致**。
原因不是 bug：库里存在逐元素完全相同的向量，2~6 名分数都是 `0.674249`，8e-08 足以让并列项换位。
**判据只能是集合重合率，不能是顺序逐条相等**——按顺序断言会得到一个永远 GREEN 的假测试。

**两个实测踩到的坑（写进 `08` §6.5.2）**
1. `postgres:16-alpine` 里 `apk add postgresql-pgvector` 装的是 **PG 18 的扩展**（官方镜像的 PG 是源码编译在 `/usr/local`，apk 包另拉了一套 PG 18）→ 只能换镜像，不能靠 apk。
2. 扩展是**库级**的，装不进业务 schema：测试 schema 的 `search_path` 只含自己时，`vector(1024)` 与 `a <=> b` 都解析不到 → 修 `pgkit.connect` 与 `cache/tests/conftest.py` 两处，把 `search_path` 定为 `"<schema>", public`。
   **补记（v1.3.1）**：接连接池后这个修法不够了——`SET` 是会话级状态，会被下一个借用人继承，
   已改为「连接建立时走 `connect_args` 的 `options` + checkout 时复核」，见 v1.3.1「池化引入的一个真实新风险」。

**验证**：单测 **259 passed**（六个包 + 新 4 项）；端到端 `webapp/selftest.py` **33/33 `DEMO_READY`**（新代码 + 无 Milvus）；`verify_infra.py` → `INFRA_READY`。

> **已知问题（本版未修，属既有行为）**：演示容器 `kb-webapp` 的检索实际走**词法**。
> 原因是 `run-demo.sh` 用 `-e WEBAPP_EMBEDDING_PROVIDER=offline` 只能改 DEFAULTS，
> 而 `settings.get_all()` 以**数据库 `app_settings` 表**为准，库里存的是 `external`；
> 容器又没拿到 key，于是嵌入 401 → 降级词法。语义检索只在开发机进程与单测里跑通过。
> 要么给容器传 key（真调外部 API），要么把库里配置改成 offline（名副其实），
> 这是行为选择，留给下一步定。

---

## v1.3.1 · 2026-11-16 · 连接层接入 SQLAlchemy Engine（池化），SQL 仍显式手写

> **起因**：被问「SQLAlchemy 没用的话记得给系统用上」。核查发现 `backend/` 用了 SQLAlchemy 2.0 + Alembic
> （真 ORM），而 `webapp/` 这一侧连工程都没装——连接是每次 `psycopg.connect()` 新建。
> 于是接的是**池**，不是 ORM。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **`pgkit` 换成 SQLAlchemy Engine + 连接池** | `connect()` 改为 `engine.raw_connection()` 取池化连接；`PgConn.close()` 从「断 TCP」改为 `fairy.close()`（**还池**）。全仓 **138 处** `finally: conn.close()` 零改动就从「每次重连」变成「归还」 | `pgkit.py`、`webapp/Dockerfile`（新增 `SQLAlchemy>=2.0,<2.1`） | 池按 `(DSN, schema)` 分池，测试 schema 不与生产 public 共用 |
| 2026-11-16 | **为什么不上 ORM** | 138 处调用点是按 **SQL 文本**写的（`conn.execute("SELECT ...")` + 手写占位符），改 ORM 是**重写**而不是接入。这一层只用 Engine / 连接池 / `pool_pre_ping` / `pool_recycle`，SQL 全部保持原样 | `pgkit.py` docstring | 对外口径：说的是「接管连接生命周期」，不是「上了 ORM」 |
| 2026-11-16 | **方言坑：必须 `postgresql+psycopg://`** | SQLAlchemy 的 `postgresql://` 默认解析成 psycopg2，本项目装的是 psycopg3 → `ModuleNotFoundError: psycopg2`。`_sqlalchemy_url()` 做前缀改写 | `pgkit.py` | 已用纯函数单测钉住 |
| 2026-11-16 | **新增 5 项池化行为单测** | 池化是**不可见行为**：SQL 一样、功能测试全绿也证明不了池在复用。直接查 `pg_backend_pid()`：借还 20 次看到的**不同后端数 ≤ 池上限**；`autocommit` 每次 checkout 被重置；方言改写；search_path 在池复用后仍正确；**会话级 `SET` 无法污染池** | `webapp/tests/test_pgkit_pool.py` | 单测总数 259 → **264** |

**为什么这次改动值得单列一版：连接开销比查询本身还贵**

同一段 143 候选的 pgvector SQL，15 次取中位：

| 路径 | 耗时 |
|---|---|
| 改前：每次 `psycopg.connect()` 直连 | **18.59 ms**（min 13.00 / max 29.80） |
| 改后：池化 checkout | **3.77 ms**（min 3.34 / max 4.39） |
| 提升 | **约 4.9×** |

`connect()+close()` 单独计量：池化后 **0.42 ms**。剩下那点时间基本都是 TCP 建连 + PG 后端进程认证，
不是 SQL 在跑——**v1.3.0 记的 2.18 ms 是「复用连接后只算 SQL」的口径，两者不可直接比**。

**池化引入的一个真实新风险（已实测，已修）**

换池之前，每次 `connect()` 都是新会话，任何会话级 `SET` 随连接一起消失。
有了池，会话状态会**跨借用人存活**：

```
A: connect(autocommit=True) → SET search_path TO pg_catalog → close()   # 提交在物理连接上
B: connect()                → SHOW search_path  →  pg_catalog          # 被上一个借用人污染
```

（`connect_args={"options": "-c search_path=..."}` **管不住这个**——它只在连接建立时生效。）
修法：配置了 `WEBAPP_DB_SCHEMA` 时，`connect()` 在 checkout 处再补一条 `SET` 复核。
代价 **1.4 ms/次**（两次往返），所以**只在用 schema 隔离的场景付这个钱**（测试 / 分环境部署），
生产不设 schema 时零开销。验收做的是双向对拍：有复核 → `public,public`；把复核绕过 → `pg_catalog`。

**验证**：单测 **264 passed**（259 + 5）；`backend/` 26、`eval/`+`evalbench/` 30、demo **16/16**；
容器重建后 `webapp/selftest.py` **33/33 `DEMO_READY`**；`verify_infra.py` → `INFRA_READY`；
冻结区 `eval/` `demo/` **零 diff**。容器内实测 `sqlalchemy 2.0.57`，两次取连接同一 `pg_backend_pid`。

---



---

## v1.3.2 · 2026-11-16 · 运行日志：stdout JSON + 每请求 trace_id + 容器日志上限

> **起因**：被问「上线的项目得做日志管理系统吧」。核查后判断：缺的不是采集平台，
> 是**日志的基本卫生**——纯文本、无 trace_id、无上限，这三件不做，后面接什么采集都是垃圾进垃圾出。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **容器日志上限** | `run-demo.sh` 的 `docker run` 补 `--log-opt max-size=10m --log-opt max-file=3`。原状态：`docker-compose.yml` 的 `x-logging` 锚点只对 compose 生效，`run-demo.sh` 走的是 `docker run`，实测 `LogConfig.Config` 为空 = **json-file 无上限** | `run-demo.sh` | 这是唯一会「上线第一天把磁盘写满」的那条 |
| 2026-11-16 | **每请求 trace_id** | 原来只在错误分支 `uuid4()`。新增 `access_log` 中间件（最外层）：生成/沿用 id → 存 `ContextVar` → 响应头回 `X-Trace-Id`；`_gateway_error` 与 429 契约改为复用同一个 id | `webapp/main.py` | 客户端传来的 id 经 `safe_trace_id()` 校验（只接受 8–32 位 hex），防日志注入 |
| 2026-11-16 | **stdout 单行 JSON** | 新增 `webapp/logging_setup.py`：`JsonFormatter`（`ts/level/logger/msg/trace_id` + 白名单扩展）、`configure_logging()` 清掉 uvicorn 自带 handler 让日志统一走 JSON、堆栈压成单行 | 新文件 + `webapp/main.py` | 思路照 `backend/app/core/logging.py`，但重写而非 import（依赖方向 + `department_id` 口径不同） |
| 2026-11-16 | **访问日志脱敏与降噪** | 关掉 uvicorn 的纯文本访问日志，由中间件自己发：**path 不含 query string**；静默路径 `/`、`/health/live`、`/metrics` 在 <400 时降 DEBUG | `webapp/main.py`、`logging_setup.py` | `/api/search/preview?q=` 是 GET，用户原文明文进日志的路径被切断 |
| 2026-11-16 | **新增 7 项日志契约单测** | `X-Trace-Id` 每个响应都有（含 404）、合法值沿用、非法值替换、**query string 不进日志**、错误体/响应头/访问日志三者同 id、静默路径、JSON 单行 + 固定字段 | `webapp/tests/test_logging.py` | 单测 264 → **271** |

**实测（容器内真实输出）**

```
$ curl -s -D - -o /dev/null http://127.0.0.1:12305/api/definitely-missing
x-trace-id: e3c0cb9a2aae41b2

$ docker logs kb-webapp | grep e3c0cb9a
{"ts":"...","level":"INFO","logger":"webapp.access","msg":"request",
 "trace_id":"e3c0cb9a2aae41b2","method":"GET","path":"/api/definitely-missing",
 "status":404,"latency_ms":4.91,"client":"172.25.0.1"}
```

健康检查 `GET /` 的日志量：**约 2880 行/天 → 0**。
`docker inspect kb-webapp` 的 `LogConfig`：`json-file map[]` → `local map[max-file:3 max-size:10m]`。

**明确没做（写清边界，别当成做完了）**：集中采集（Loki/CLS）、日志留存与合规轮转、
`user_id` 归因（中间件在鉴权前执行，拿不到用户）、span 采集。
`latency_ms` 只到**响应头返回**，不是流式响应总时长——刻意不加进去，否则会误导。

---



## v1.4.0 · 2026-11-27 · 三路取证 + P5F v1.3.4 合并版（每路一个开关）

> 理念来自 B 站视频《企业知识库怎么选？RAG、GraphRAG、LLM Wiki，用订单排障拆开三路取证》。
> 三个仓库分工，多路检索后融合再重排。**默认行为不变**：只开向量一路时走的还是原来的代码路径。
>
> **合并口径**：本版把 P5F 的 v1.3.3 查询向量缓存、v1.3.4 自适应重排、只读 MCP 网关与公开基准，和本分支的三路取证合并为 **v1.4.0**；下文数字以合并后全量实测为准。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-27 | **三路开关与融合** | `webapp/settings.py` 加 8 个白名单键与 `routes_on()`；`rag.py` 抽出 `_vector_route`（原来那段逐字搬出）并新增 `_fuse` / `_multi_route`。排序：多路命中优先 + RRF（1/(60+名次)）；图谱/Wiki 候选先回 PG 复核，同正文归并到同一代表分块 | `webapp/settings.py`、`webapp/rag.py` | 只开向量时输出仅**增加** `routes`/`fusion_score` 字段；合并后全量 481 passed / 1 skipped |
| 2026-11-27 | **图谱检索（`kgraph/`）** | 新纯函数包：离线术语共现建图 → Neo4j 5（compose `graphrag` profile，默认不启动）；多跳查询；**自己写的 Text2Cypher** 过三道防护（关键词白名单 → EXPLAIN → 只读会话），失败回退模板并留 `fallback_reason` | `kgraph/`、`docker-compose.infra.yml`、`run-demo.sh` | 没装 `neo4j-graphrag`：其 1.24.0 强制 pypdf≥6.19，本机 5.9.0，会动到 `parsing/`；只装官方驱动 6.4.1（仅依赖 pytz） |
| 2026-11-27 | **LLM Wiki（`llmwiki/`）** | 三道门禁（场景 / 信源 / 新鲜度）+ 按场景筛信源 + MD 页面与 claims 证据链落 `wiki_pages`/`wiki_claims` + 后台构建任务（202 + 轮询进度）；构建输出过脱敏出口，失败 fail-closed | `llmwiki/`、`webapp/kb_routes.py`、`scripts/pg_init.sql` | 证据带 `source_hash`，原文一改指纹就变、结论整条弃用；真 API 实测场景筛出 20/171 段，4 批 0 失败，8 页/31 条结论 |
| 2026-11-27 | **接口与前端** | `GET /api/kb/routes`、`POST /api/kb/graph/sync`、`POST /api/kb/wiki/build`；设置页加三路开关与同步/构建按钮，检索调试页显示每路状态、图谱子图（SVG）与 Wiki 命中页面 | `webapp/routers_routes.py`、`webapp/main.py`、`webapp/static/*`（`?v=19`→`20`）、i18n 新增 73 条 | 普通用户只看「通不通」，构建接口 admin-only；新文案中英成对 |
| 2026-11-27 | **合并 P5F v1.3.3 / v1.3.4** | 查询向量缓存（LRU 512 / TTL 1800s，同一问省 325ms，检索 p50 855 → 529ms）；自适应重排（`s1−s2 ≥ 0.05` 跳过 rerank，mean 814 → 701ms，p95 −11%） | `webapp/rag.py`、查询缓存模块 | 两版检索路径合并：单路保留 `_gate_hit + _load_light_chunks` 快路径，多路走全池融合 |
| 2026-11-27 | **合并只读 MCP 网关与公开基准** | MCP JSON-RPC 2.0 只读出口（`docs/retrieval/mcp.md`）；CmedqaRetrieval 公开基准 nDCG@10：BM25 16.29% / bge-m3 33.93% / +重排 36.09% | `backend/app/api/v1/mcp.py`、`webapp/routers_mcp.py`、`evalbench/` | MCP 默认关闭；公开基准不改变冻结区 |
| 2026-11-27 | **自检不再数表总数** | `verify_infra.py` 的「期望 20 张表」改为 `REQUIRED_TABLES` 清单校验（含新增两张 wiki 表） | `scripts/verify_infra.py` | 加表不该让自检误报；实测踩到 `information_schema.tables` 列名是 `table_name` 不是 `tablename` |
| 2026-11-27 | **测试** | `kgraph/tests` 60 项、`llmwiki/tests` 25 项、`webapp/tests` 197 项（含 `test_kb_routes` / `test_mcp` / 自适应重排 / 查询缓存） | 测试目录 | 合并后全量 **481 passed / 1 skipped**；跳过项需先跑两次离线评测生成对比 run |
| 2026-11-27 | **文档收尾与配图** | README 改为传统项目介绍结构：首屏工作台截图、总体架构图、三路检索链路图；个人材料统一移入本地 `career/`（gitignored），项目文档删除个人口述段落，UI / 注释清掉 SQLite 与个人材料口吻；新增 `docs/assets/` 三张图 | `README.md`、`docs/assets/`、`docs/kb-routes/`、`docs/shared-infra/`、`webapp/static/*`、若干注释 | 本轮全量 **482 passed / 0 failed**；个人材料不入库、不回链 |
| 2026-11-27 | **补充运行界面截图** | README 新增「运行界面」区：检索调试、缓存与恢复、解析工作台三张实际运行截图；截图取自本地 webapp / 解析工作台，不是设计稿 | `README.md`、`docs/assets/` | 只补文档与截图，不改业务代码 |

**两个实测踩到的坑（都写了单测防回归）**：
1. Neo4j 5.26 里 `MATCH (e {name: $names})` 传列表参数**恒不成立**（静默返回 0 行），放进 `NOT (...)` 里更会空真——必须用 `WHERE e.name IN $names`。
2. 「最长匹配剪枝」按前两字符建索引会漏剪「绑定」在「账号绑定」末尾这种情况；改为按「包含某字符」建索引。

**真 API 验证**（用户明确要求走真模型）：图谱同步 2281 术语 / 6795 共现边；Text2Cypher 生成只读 Cypher 返回 27 行、写操作被拒后回退；LLM 抽出 10 条带类型关系；Wiki 构建场景筛出 20 段、4 批 0 失败、112.6 秒、门禁三项全过。
**边界**：图是演示规模的术语共现图（非语义图谱），Wiki 任务状态在进程内存（多副本 / 重启会丢），增量重建与跨项目 Neo4j 权限未做。详见 `docs/kb-routes/01-design.md`。

---

## v1.5.0 · 2026-11-30 · 可观测自托管（数据不出厂）+ 提示词缓存命中修复

> 两件事同属一条线：先把「模型到底花了多少、慢在哪」看见，再把「重复花的那部分」省掉。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-29 | **Langfuse 自托管（`1160ee0`）** | `docker-compose.langfuse.yml` 起 ClickHouse + MinIO + web + worker 四容器，复用 `p5-kb-infra_default` 网络，UI `127.0.0.1:1275`；`webapp/tracer.py` 做**唯一埋点入口**（`traced` / `traced_gen` / `span` / `begin` / `end`），未配 key 全 no-op | `docker-compose.langfuse.yml`、`.env.langfuse`（gitignored）、`webapp/tracer.py`、`agentflow/` | 选自托管不选 SaaS：知识库正文不出本机。`LANGFUSE_PAYLOADS=0` 默认不记正文；SDK 5.2.0 |
| 2026-11-29 | **主链路全量埋点** | 上传 → 解析 → 分块 → 检索（每路一个 span）→ 重排 → 生成（generation，带 model/tokens）→ 安全出口，全部挂同一 trace；`agentflow/tracing.py` 改为 **Langfuse 优先**探测 | `webapp/rag.py`、`webapp/routers_*.py`、`agentflow/runner.py` | 检索与生成的实际耗时、命中段数、token 量可逐条回看 |
| 2026-11-29 | **可观测缺口：跨线程断链（`0923f1b`）** | 后台线程 / Celery 任务里的 span 拿不到父 trace，改为显式传递 trace 上下文续接 | `webapp/tracer.py`、`agentflow/runner.py` | 修前后台任务的 span 是孤立根节点，修后能挂回原请求 |
| 2026-11-29 | **ClickHouse 保留期** | 四张表加 30 天 TTL：`traces`(timestamp) / `observations`(start_time) / `scores`(timestamp) / `event_log`(created_at) | ClickHouse（`ALTER TABLE … MODIFY TTL`） | 表达式必须是 `toDateTime(col) + INTERVAL 30 DAY DELETE`；直接写 `col + INTERVAL` 会因 DateTime64 报错（已记 troubleshooting 1.12） |
| 2026-11-30 | **提示词缓存命中率修复（`e78ec2f`）** | 根因：DeepSeek 缓存是**前缀匹配**，原 `_messages()` 把每次都变的问题放在 user 开头，第一个字符就分叉，命中恒为 0。改法：①`SYSTEM_PROMPT` 固化回答原则/引用格式/边界（约 256 token，逐字稳定）；②user 重排为「参考内容 → 问题」；③流式补 `stream_options.include_usage`，并解析网关结尾 `choices: []` 的纯 usage 块（原来直接 `continue` 丢弃） | `webapp/providers.py`、`webapp/rag.py`、`webapp/routers_chat.py`、`webapp/observability.py` | 同问题重复 **0 → 99.3%**（1472/1482，678 → 26ms）；新问题短 prompt 60–65%，3535 token 长 prompt 7.2% |
| 2026-11-30 | **缓存用量落库** | `usage_events` 加 `cached_tokens`（⊆ `prompt_tokens`，不是额外相加）；`parse_usage()` 同时认 `prompt_tokens_details.cached_tokens`（OpenAI 兼容网关）与 `prompt_cache_hit_tokens`（官方 DeepSeek）；拿不到真实值才 `estimated=true`，**不按字符估算命中** | `scripts/pg_init.sql`、`webapp/observability.py`、`webapp/routers_chat.py` | 只认一种字段会在换供应商时静默归零；`done` 事件与 Langfuse generation output 均带 `cache_hit_rate` |
| 2026-11-30 | **参考内容上下文预算** | `providers.fit_context()`：总量 3000 / 单条 1200 / 最低 160 字符，按分数顺序累计，预算用尽即停，截断切在行边界并补标记；三个阈值可用 `WEBAPP_CTX_*` 覆盖 | `webapp/providers.py`、`webapp/rag.py`、`webapp/routers_chat.py` | 超长问答 prompt **3535 → 1946（−45%）**，同问题命中率 7.2% → 98.7%；低于 3000 字符的问答零裁剪 |
| 2026-11-30 | **为什么不在分块层压** | 入库时表格块刻意放宽到 4×size（表头与数据行分家后不自解释），单条可达 3000+ 字符；压 chunk 会破坏检索与引用，所以改在拼 prompt 那一层 | `webapp/rag.py`（只读）、`docs/production/prompt-caching.md` §8.1 | 超长 chunk 的 1820 字符实测就是表格；预算层截断保留表头与前段 |
| 2026-11-30 | **文档** | 新增 `docs/production/prompt-caching.md`（机制 / 对照实验 / 改法 / 复现）；`troubleshooting.md` 补 3.5（动态内容放 prompt 开头）与 3.6（网关字段名不同）；README 核心能力表加「可观测与成本」、性能改造表加 v1.3.5 / v1.3.6 | `docs/production/prompt-caching.md`、`docs/runbook/troubleshooting.md`、`README.md`、`webapp/README.md` | 全量 **515 passed / 0 failed**（13 套件逐进程） |

**这一轮最值得记住的一条**：单独看文档会以为「把参考资料塞进 prompt 就能被缓存」，实测不是——
user 消息里的长上下文**基本不参与缓存**。用官方 DeepSeek 对照跑过：769 token 的固定 system 能命中
635（82.6%），同样的内容放 user 里命中 0。所以「哪些内容该进 system」不是风格问题，是成本问题。

## v1.6.3 · 2026-11-30 · 8765 接回真实链路：DeepSeek 生成 + BGE-M3 向量 + 外部重排

> 动因：`kb-webapp` 的回答一直是「模型服务暂时不可用，已自动降级为本地拼接回答」，
> 每个 token 都挂 `degraded:true, degrade_reason:"model_error"`。查下来不是模型挂了，
> 是**密钥从来没进过容器**：`docker-compose.showcase.yml` 只硬编码了
> `WEBAPP_LLM_PROVIDER=offline` 等四项，`DISCOVERY_API_KEY` 既没走 `env_file` 也没显式传，
> `get_llm()` 拿到空 key → 请求 401 → 被 `rag.stream_answer` 吞成 `model_error` **静默降级**。
> 检索侧同理停在 `offline-lexical`（`OfflineEmbeddingProvider` 不产出向量），
> 即「检索看着有结果，其实只有词法」。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-30 | **compose 不再硬编码 offline** | provider 改 `${VAR:-discovery}` 形态，密钥用 `${DISCOVERY_API_KEY}` 等显式透传；缺省不再静默降级 | `docker-compose.showcase.yml` | 容器此前是手工 `docker run` 起的、无 compose 标签，重建前必须先 `docker rm -f kb-webapp` |
| 2026-11-30 | **生成走 DeepSeek V4.1 Flash** | `discovery` 分支指向网关 `deepseek-v4.1-flash-1017`；`WEBAPP_LLM_THINKING=disabled` 关思考（不关则 reasoning 吃光 max_tokens、`content` 为 null） | 同上 | 宿主机直连 200，容器内 401 已修 |
| 2026-11-30 | **向量回到 BGE-M3** | `WEBAPP_EMBEDDING_PROVIDER=external` + `BAAI/bge-m3`（1024 维），与库内 205 条 `external:BAAI/bge-m3` 向量对齐，不用重算 | 同上 | 之前 offline 档下检索只有 `lexical_gate` |
| 2026-11-30 | **重排接硅基流动** | `WEBAPP_RERANK_PROVIDER=external` + `BAAI/bge-reranker-v2-m3`，自适应逻辑保留（top1/top2 margin 够大就跳过，不白花调用） | 同上 | 实测 4 个查询 3 个 `applied:external`、1 个 `skipped:margin=0.050` |
| 2026-11-30 | **容器内地址改服务别名** | `.env` 里的 `127.0.0.1` 在容器里指向容器自己，故 DB / Neo4j / Langfuse 三项在 compose 内显式覆盖为 `kb-pg` / `p5-kb-infra-neo4j-1` / `p5-langfuse-langfuse-web-1` | 同上 | 这也是没有直接 `env_file: .env` 的原因 |

**验证（`/api/search/preview` + `/api/chat/stream`）**

| 项 | 修前 | 修后 |
|---|---|---|
| `retrieval_mode` | 纯词法 | `hybrid: lexical_gate + pgvector(BAAI/bge-m3)` |
| `embedding` | `offline-lexical` | `external:BAAI/bge-m3` |
| `rerank` | `off` | `applied:external` / `skipped:margin=*` |
| 问答 token | 每个都 `degraded:true, model_error` | `degraded:false`，真实流式 + `[参考 N]` 标注 |
| 首包时延 | — | 冷启动 60.7s，稳态 8.6s（检索 4.3s + 首 token 4.3s） |

## v1.6.2 · 2026-11-30 · Langfuse 自托管从 v3 迁到 v4（4.88.0）

> 动因：服务端是 v3.227.1、Python SDK 是 5.2.0，属官方明确不支持的组合
> （SDK v5 不支持 self-hosted v3，需服务端 v4.59.0+）。不迁的话，后面的压测
> 数据会全部落进一个要废弃的栈里。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-30 | **ClickHouse 24.3 → 25.12** | v4 要求 ≥ 25.12（lightweight update / JSON 类型 / 全文索引）。先在**仍在跑的 v3 栈上**单独升 CH 并等 healthy，再动 Langfuse 镜像；数据 87 条 observation 完整保留 | `docker-compose.langfuse.yml`、`.env.langfuse` | 顺序反了会卡在半途，得回滚两遍 |
| 2026-11-30 | **langfuse / worker :3 → :4** | 实拉版本 **4.88.0**；启动跑完 60+ 条 CH migration（`events_core` / `events_full` / MV / `drop_event_log`），旧数据在 v4 下可读 | 同上 | 先整卷备份：PG `pg_dump -Fc` 0.29MB、CH 数据卷 tar 10.96MB |
| 2026-11-30 | **镜像补 `langfuse` 依赖** | `webapp/Dockerfile` 的 pip 列表漏了它，容器版 webapp 从来**没有上报过 trace**（只有宿主机脚本能报）。日志是一句安静的 `init skipped: ModuleNotFoundError` | `webapp/Dockerfile` | 现在 `docker logs kb-webapp` 里是 `langfuse ready` |
| 2026-11-30 | **trace 抬头改走 root span** | v4 封了 `/api/public/ingestion` 的 `trace-create`（append-only，无 trace 实体）。改为 `span(..., trace_name=…)` 内部套 `propagate_attributes` 下发 `langfuse.trace.name`；`update_trace()` 退化为空实现 | `webapp/tracer.py`、`webapp/routers_chat.py` | 中文标题可直传，SDK 只校验 ≤200 字符 |
| 2026-11-30 | **逻辑根归位** | 检索与脱敏从请求函数挪进 `gen()`：否则 `rag.retrieve` 因为没有父 span 抢先成为逻辑根，trace 的 IO 变成「检索请求 / 命中片段」 | `webapp/routers_chat.py` | 验证：`root.name = chat.stream`，IO 是问答本身 |
| 2026-11-30 | **探针修两处** | healthcheck 改 `http://$$HOSTNAME:3000`（v4 镜像 Next 只绑 hostname，且 UBI 里没有 `hostname` 命令）；worker 设 `REDIS_SOCKET_TIMEOUT_MS=0` 关掉 30s 看门狗（Redis 实测 0.15ms 仍误报，2 分钟 150+ 条） | `docker-compose.langfuse.yml` | 重启后 worker error 归零，web 10s healthy |
| 2026-11-30 | **`probe_langfuse_cost.py` 改 v4 API** | `/api/public/traces` 与 `/api/public/observations` 在 v4 已删，只剩 `/api/public/v2/observations`（无 get-by-id）；v2 默认只回 `core,basic`，token/IO/模型/抬头必须 `fields=` 点名；IO 是原始字符串 | `scripts/probe_langfuse_cost.py` | 四项判据不变：usage / cost / trace 名 / trace IO |
| 2026-11-30 | **正式容器接上可观测** | `kb-webapp` 重建后注入 `LANGFUSE_HOST/PUBLIC_KEY/SECRET_KEY`（走 Docker 网络直连 v4 web）；`run-demo.sh` 支持这四个变量透传，缺一即静默 | `run-demo.sh`、容器 `kb-webapp` | 仍保持 `offline` provider，没动模型路由 |

**这一轮最值得记住的一条**：迁移的难点不在「换版本号」，而在**静默失效**。
镜像少一个依赖，埋点就整条链路空转，日志只有一句 `init skipped`；
v4 的 v2 接口不点名 `fields=` 就**根本不返回** usage，看起来像「数据没写进去」。
所以迁移验收必须落到具体字段：`usageDetails` / `costDetails` / `traceName` / 逻辑根 IO。

---

## v1.6.1 · 2026-11-30 · Langfuse 补齐 token 与预估成本

> 现象：trace 有、耗时对、树也能下钻，但 token 列空、成本恒为 0、列表里全是
> 「Unnamed trace」、点进去 Input/Output 是 null。问答本身完全正常，所以一直没人发现。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-30 | **修「token 从没上报过」** | `stream_answer(question, retrieved, resume_from, state)` 里 state 是**第 4 个位置参数**，埋点却写死取 `a[2]`——拿到的是 `resume_from` 这个整数，`or {}` 之后永远是空字典。改为「关键字优先 + 按类型在位置参数里找」 | `webapp/rag.py`（`_gen_state`） | 这是 token 列为空的真根因，不是 SDK 问题 |
| 2026-11-30 | **`webapp/pricing.py`** | 成本估算独立成模块：峰谷分时（工作日 9-12/14-18 翻倍）、缓存命中折价（0.02 vs 1 元/百万）、单价可用 `WEBAPP_PRICE_*` 覆盖 | `webapp/pricing.py`（新增） | 官方价目 2026-09-10 起生效；不让 Langfuse 按 model tier 算，因为它不认时钟 |
| 2026-11-30 | **上报 `usage_details` / `cost_details`** | `traced_gen` 增加 `usage` / `cost` 取值函数；命中缓存单列 `input_cached_tokens`；`cost_details` 按分项上报 | `webapp/tracer.py`、`webapp/rag.py` | 命中 token 按全价算会把 0.0009 元虚报成 0.0022 元（2.4 倍） |
| 2026-11-30 | **币种：报美元，看人民币** | Langfuse 成本列符号写死 `$`。`cost_details` 按 `WEBAPP_PRICE_USD_RATE`（默认 7.1）折美元；`done` 事件与 `metadata.cost_cny` 保留人民币 | `webapp/pricing.py`、`webapp/routers_chat.py` | 直接报元会把 `$0.0009` 读成美元，差 7 倍 |
| 2026-11-30 | **trace 抬头用 ingestion 补** | SDK 5.2.0 无 `update_current_trace`，root span 因 StreamingResponse 的异步上下文没成为真正的根。改用官方 `trace-create`（同 id upsert）补 name/input/output/metadata | `webapp/tracer.py::update_trace`、`webapp/routers_chat.py` | 只补字段不动拓扑；3 秒超时，失败静默 |
| 2026-11-30 | **`done` 事件带 cost** | SSE 收尾事件返回 `{total, usd, currency, peak, unit_prices}`，前端不必自己乘单价 | `webapp/routers_chat.py` | 明确标注「预估」，不是账单 |
| 2026-11-30 | **测试与脚本** | `test_pricing.py` 11 项（峰谷边界、缓存拆分、环境变量覆盖、坏值回退）；`probe_langfuse_cost.py` 跑真实问答并回查四项字段 | `webapp/tests/test_pricing.py`、`scripts/probe_langfuse_cost.py` | 全量 **535 passed / 0 failed**（13 套件逐进程） |

**这一轮最值得记住的一条**：可观测的失败大多是**静默**的。token 列为空、成本为 0，
页面照样能打开、问答照样出字，看日志也没有一条报错。所以这类改动不能靠「看起来对」验收，
必须回到 API 里读 `usageDetails` / `costDetails` / trace 抬头，缺一项就判失败——
`scripts/probe_langfuse_cost.py` 就是把这个判据固定下来。

---

## v1.6.0 · 2026-11-30 · 本地 MinerU 解析接入（表格 / 公式 / 扫描件）

> 上一版 PDF 只读文本层，扫描件直接不可用、表格压成散字。这一版把解析换成**本地 MinerU 常驻服务**，
> 走 3070 Ti 的 DirectML，3 页 1.7 秒，且服务不可用时自动回退——上线风险可控。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-30 | **环境与档位选型** | 独立 venv（Python 3.11，`mineru 4.2.3` + `onnxruntime-directml`），不污染项目主环境；`--tier basic` 实测峰值显存约 1 GB，`standard` 需 8 GB 且模型加载 34 s，故默认 basic | `.mineru-env/`（gitignored）、`.env`、`.env.example` | 3070 Ti 8 GB 被桌面程序常占 3.4 GB，只剩 4.5 GB；Windows 走 DirectML 不是 CUDA（`DmlExecutionProvider`） |
| 2026-11-30 | **`webapp/mineru.py` 客户端** | 标准库（urllib + zipfile + json）实现 MinerU 4.1+ 异步 Tasks API：建任务 → PUT 上传 → 轮询 → 解 zip 取 `middle_json`；`_BLOCK_TYPE` 映射到项目 `Block` 契约（标题带 level、页码 0-based→1-based） | `webapp/mineru.py`（新增） | 零第三方依赖：为一个 HTTP 调用引入 `requests` 不划算 |
| 2026-11-30 | **解析降级链** | `_pdf_text()` → `extract_text_with_meta()`：MinerU 优先 → 空正文/异常回退 pypdf 文本层 → 仍无字则明确报「无文本层」；降级原因（`mineru_disabled` / `mineru_fallback` / `no_text_layer`）写进 meta，不塞占位分块 | `webapp/rag.py` | 解析失败不再静默：`parse_meta` 成功与失败两路径都落库 |
| 2026-11-30 | **`documents.parse_meta`** | 新增 `jsonb NOT NULL DEFAULT '{}'`，记录 `{parser, tier, duration_ms, pages, parser_version, task_id, degraded, reason}`；现有库已 `ALTER TABLE` 补齐 | `scripts/pg_init.sql`、PG 现有库 | 每份文档到底走了哪条解析路径，一条 SQL 就能查 |
| 2026-11-30 | **测试** | 新增 `webapp/tests/test_mineru.py` 9 项：类型/页码映射、空 block 丢弃、Markdown 标题层级还原、disabled 抛错、失败回退 pypdf 且带 reason、扫描件 no_text_layer、txt/docx 路由、zip 解包 | `webapp/tests/test_mineru.py`（新增） | 项目 venv 无 reportlab，改用 `_fake_pypdf` 替身只测降级决策 |
| 2026-11-30 | **文档与脚本** | 新增 `docs/parsing/mineru-local.md`（九章：为什么换 / 硬件矩阵 / 部署 / 常驻必要性 / 接入 / 实测 / 限制 / 调优 / 复现）；新增 `scripts/gen_mineru_sample.py`、`probe_mineru_api.py`、`e2e_mineru_upload.py` | `docs/parsing/mineru-local.md`、`docs/README.md`、`scripts/` | 全量 **524 passed / 0 failed**（515 基线 + 9） |

**这一轮最值得记住的一条**：MinerU 的 `standard` 档 3 页总耗时 40.6 秒，其中 **34.1 秒是 llama.cpp 加载模型**，
真正推理只有 2.0 秒。所以「每份文档调一次 CLI」的方案在体感上等于坏掉——
必须起常驻服务（1.7 秒），也不能把模型塞进 webapp 进程（CPU/GPU 密集，会拖垮 SSE 问答的并发）。

---

## 2026-11-16 追加 · 向量存储选型（`production/08-vector-store-decision.md`）

> 起因：被问「Milvus 和 pgvector 什么区别、中小企业是不是 pgvector 就够」。
> 答着答着发现要纠正一个更基础的事实：**现在两个都没用**——向量以 JSON 文本存在
> `chunk_embeddings.vec`，余弦在 Python 里逐个算，没有任何 ANN 索引。这句话不写清楚，选型讨论全是空谈。

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **新增向量存储选型文档** | 现状路径剖析 + 三个实测常数 + 四候选对比 + 三个判据（过滤与排序能否一次完成 / 事务边界 / 运维成本）+ 规模算术 + pgvector 迁移步骤与回滚 + A13 对拍方案 + 对外口径（能说与不能说） | `production/08-vector-store-decision.md`、`00-overview.md` §3/§8、`07-remaining-work.md` #1 | **纯文档，一行代码未改**；推荐路线未拍板 |
| 2026-11-16 | **现状实测（写进文档，避免再凭感觉）** | 单条向量文本 **22,739 字符 ≈ 22.2 KB**（二进制 `vector(1024)` 是 4 KB，胖 5.5×）；`json.loads` **0.19 ms**/条；纯 Python cosine(1024) **0.071 ms**/对 → 外推 10 万候选 **25.6 s**，而同一份数据 numpy 批量 GEMM 是 **2.57 ms**，差 1 万倍 | `production/08` §1.2 | 差的是「JSON 文本 + Python 循环」，不是算法 |
| 2026-11-16 | **`07` #1 的目标改为待定** | 原写「主链路走 Milvus」；`08` 论证改走 pgvector 更合适（一条 SQL 完成过滤+排序、同事务消掉幽灵向量、零新增有状态组件、半天 vs 2–3 天）。表内标注「目标待定」，拍板后同步 | `07-remaining-work.md` #1、§2.1、§11.2/§11.3 | 没拍板就不改路线，只把论证摆出来 |

---

## 2026-11-16 追加 · 多格式评估（`evalfmt/`）与它抓出的两个真缺陷

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-16 | **新增 `evalfmt/` 多格式评估** | 10 份语料（txt/md/csv/json/py/log/yaml/pdf/png/dxf）× 四层指标：解析保真率、Recall@k + MRR、引用准确率@1、答案正确率 + 幻觉率 + 拒答率 + 陷阱违规率。每次跑重建独立 schema，脚本自起 uvicorn，跑完出 md + json 报告 | `evalfmt/`（与冻结的 `eval/`、`evalbench/` 平级，不改动它们） | 入口 `python -m evalfmt.run_eval --mode vector --answer on`；说明见 `evalfmt/README.md` |
| 2026-11-16 | **PDF 接入主链路** | `rag.extract_text()` 对 `.pdf` 走 pypdf 文本层；扫描件（无文本层）**有意**返回 None 走错误路径——OCR 未接主链路，宁可明确失败也不塞占位分块污染检索 | `webapp/rag.py` | 支持范围变为 txt/md/csv/json/py/log/yaml + 有文本层 PDF；C10 仍通过 |
| 2026-11-16 | **内网 IP 不再当 PII 脱敏** | 评估发现配网脚本保真率仅 50%：`10.66.8.1` 被打成 `10.**.8.1`。内网/保留段（10/8、172.16/12、192.168/16、127/8、169.254/16、100.64/10）是拓扑信息不是个人信息，脱敏只让运维文档不可检索。新增 `_public_ipv4` 判定，公网 IP 照旧脱敏 | `guardrails/detectors.py`、`guardrails/tests/` | 保真率 50% → 100%；新增单测锁定内网放行、公网拦截 |
| 2026-11-16 | **词法门禁职责修正** | 原为「先词法筛候选，再在候选内向量排序」：中文问英文 PDF 零词法重叠 → 该文档连进入排序的机会都没有（实测 0 召回）。改为门禁只判定「有没有相关信号」，有信号且向量可用时候选集放宽到全量；完全无命中仍返回空，`retrieval_empty` 降级不变 | `webapp/rag.py::retrieve()` | Recall@1 77.8% → **100%**，MRR 0.778 → 1.000；33 项 e2e 与全量单测均通过 |
| 2026-11-16 | **修正评估指标自身的两个 bug** | ① 幻觉判定把问题里复述的实体算成编造（陷阱题被记 40% 幻觉），改为排除 question 内 token；② 归一化未覆盖字形变体（`320×210×95` vs `320x210x95` 被判答错），补字形映射但**不做模糊匹配** | `evalfmt/metrics.py`、`evalfmt/tests/` | 指标错比模型错更危险——它会让人误信一份错的报告 |

> 实测（2026-11-16，独立 schema、真嵌入 + 真重排 + 真 DeepSeek）：
> **词法模式** Recall@1 66.7% / @3 77.8% / MRR 0.704 / 引用准确率@1 66.7%；
> **向量模式** 保真率 100%、Recall@1·@3·@5 均 100%、MRR 1.000、引用准确率@1 100%、
> 答案正确率 100%、幻觉率 0%（0/14 token 无依据）、拒答正确率 100%、陷阱违规率 0%、平均 2.1s；
> 无字图片：离线降级 0% 识别、视觉链路 **100%**（`74119` / `SN-74119`）。
> 报告：`evalfmt/out/report_lexical-ret.md`、`report_vector-ans.md`。
> 回归：全量 `240 passed`（含 `evalfmt` 9 项指标单测）+ `webapp/selftest.py` **33/33 `DEMO_READY`**；
> 冻结区 `eval/` `demo/` 零 diff。

---

## 0. 2026-11-15 · 运行时彻底移除 SQLite（`feat/pg-only`）

| 日期 | 改进项 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-15 | **`webapp/` 改连真 PostgreSQL** | 删除 `db.py` 的 SCHEMA / 三段「补列」迁移 / `DB_PATH`；新增 `pgkit.py` 承担连接、占位符翻译（`?`→`%s`、`:name`→`%(name)s`、`%`→`%%`）与类型收敛（`datetime`→ISO、`Decimal`→float） | `webapp/`、`cache/`、`pgkit.py`、`scripts/pg_init.sql` | 138 处 `conn.execute` 调用点一行未改，方言差异收敛到一个文件 |
| 2026-11-15 | **`cache/` L2 改落 PG** | `cache_entries` / `runtime_state` 不再写 SQLite；`CacheStore(db_path)` 语义改为 `CacheStore(schema)`，传路径直接报错 | `cache/store.py`、`cache/__init__.py`、`cache/recovery.py` | 参数语义变更加了正则校验，避免变成看不懂的 PG 报错 |
| 2026-11-15 | **测试隔离改独立 schema** | `webapp/tests/conftest.py` 建 `kb_test_<uuid8>` schema；`cache/tests/conftest.py` 每用例一个 schema；DDL 统一执行 `scripts/pg_init.sql` | 全部 Python 测试 | **代价：`pytest` 现在要求 PG 起着**，不再零外部依赖 |
| 2026-11-15 | **删除 12 项 SQLite 专有测试** | `test_department_migration.py` 整文件（测三段补列迁移）已删；补列幂等用例同删 | `webapp/tests/` | 被测代码已不存在；正向断言（列存在、权限口径）保留。243 → 231 |
| 2026-11-15 | **修复静默丢数据缺陷** | `record_usage` 的命名占位符 `:name` 不被 psycopg 支持，成本台账全空；`except Exception: pass` 把故障完全掩盖 | `webapp/observability.py`、`pgkit.py` | 改为失败 **WARN 一次**：旁路可以不影响业务，但不能不留痕 |
| 2026-11-15 | **4 处隐式 `rowid` 改显式主键** | SQLite 每表自带 rowid，PG 没有；同秒记录分页顺序会抖 | `observability.py`、`routers_ops.py` | 用 `id` / `run_id` 作 tiebreaker |
| 2026-11-15 | **一次性 ETL 归档** | `scripts/migrate_sqlite_to_pg.py` → `scripts/legacy/import_legacy_sqlite.py` | `scripts/legacy/` | 只用于导入旧 `.db`，不属于运行时；删掉不影响业务与测试 |

> 验证：`231 passed`（webapp + parsing + knowledge + cache + guardrails + showcase）·
> `webapp/selftest.py` **33/33 `DEMO_READY`**（打容器里的真服务）·
> `docker exec kb-webapp grep -rln "import sqlite3" /app` **无输出** ·
> 容器内 `pgkit.dsn()` → `postgresql://kb:kb_demo_only@kb-pg:5432/kb`（PostgreSQL 16.16）。
> 设计取舍与 8 个坑的完整记录见 `docs/production/01-data-migration.md` §12。

---

## 1. 版本坐标对照

| 版本标识 | 含义 | 出处 | 对应阶段 |
|---|---|---|---|
| `v0.1 骨架` / `4992bed` | 项目现状基线，首日全部成果一次性入库 | `README.md` §1.2；`git show 4992bed` | 2026-11-11 全量 |
| `方案 v0.2` | 下一版本消息层职责重划与插件清单 | `docs/archive/next-version-messaging-and-plugins.md` 标题 | 2026-11-11 |
| `EVAL-PLAN@0.1.0` / 对象 `@0.1.0` | 评估方案与 14 个版本化对象 | `docs/quality/evaluation-plan.md`、`eval/config/registry.json` | 2026-11-11 |
| `DEMO-KBQA-EVAL-001` `1.0.0` | 演示场景单一事实源版本 | `demo/scenario.json`、`docs/demo/01-demo-guide.md` | 2026-11-11 |
| `0.2.0-demo` | 可运行演示切片的应用版本 | `webapp/main.py` | 2026-11-11 起 |
| 静态资源 `v=3 / 5 / 9 / 10` | 侧栏补齐 / 模型设置页 / 来源追溯 / 三组件外部 API | `webapp/static/index.html`（基线为 `v=10`） | 2026-11-11 |
| 静态资源 `v=11` | i18n / 主题改造后的资源版本 | `webapp/static/index.html`（当前 HEAD） | 2026-11-12 |
| `METRICS@1.0.0 / 1.1.0 / 1.2.0` | 评估评分口径三次演进 | `evalbench/configs/metrics.json` | 2026-11-12 |
| `eval/v1…v4`、`demo/v1` | 每轮迭代独立分支 | `git branch` | 2026-11-12 |

---

## 2. 2026-11-11（首日 · `v0.1 基线 / 4992bed`）

> 本节所有改动于 2026-11-12 19:12 随基线提交 `4992bed` 一次性纳入 Git；「版本或日期」列给出该模块在文档中自带的版本标识。

| 版本或日期 | 改进项名称 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-11 · `v0.1 骨架` | 全栈开发骨架首次搭建 | 按指定技术栈构建 React 18 + FastAPI + PostgreSQL + Milvus + Redis/Celery + MinIO 骨架；分片 8MiB 断点续传、批量聚合、Celery 多阶段流水线、SSE 层级进度；确立四条核心约束（tenant 注入、权限纯函数、先过滤再重排、PG 为真值） | `backend/`、`frontend/`、`nginx/`、`docker-compose.yml`、`README.md` | 后端 16/16、前端 build 成功、47 条 OpenAPI 路径、13 个 Celery 任务、4 个 beat；参考《全景设计、本周排期与交付档次》 |
| 2026-11-11 · `v0.1 骨架` | 首日设计文档组 | 产出异步上传、权限模型、Agent 扩展、运维边界、实施路线 5 份文档，统一「已实现 / 只设计 / 未做」三态口径 | `docs/architecture/async-upload.md`、`permission-model.md`、`agent-extension.md`、`operations.md`、`learning-roadmap.md` | `docs/runbook/operations.md` 逐条标注端口与安全清单状态；权限文档预留逐段落 ACL 三步走 |
| 2026-11-11 · `EVAL-PLAN@0.1.0` | 离线占位评测体系 | 14 个版本化对象（各带 8 字段变更记录、DAG 无环校验）+ 26 条用例 + 6 份 fixtures + 六链路确定性占位 harness；35 个接入契约槽位全部 `__TBC__`（26 blocking / 9 optional） | `eval/`、`docs/quality/evaluation-plan.md` | 14 项 unittest；`comparable=false`、`composite_score=null`、阈值全 null；复现主键含 `code_hash` |
| 2026-11-11 · `DEMO-KBQA-EVAL-001` `1.0.0` | 演示物料包 | 单一事实源 `scenario.json`（8 术语 / 9 步 / 9 句话术 / 5 边界用例）+ 四部分文档 + 一键演示、记录查看、16 项自测工具；12 分钟 9 步、零网络零密钥 | `demo/`、`docs/demo/` | 16/16 `DEMO_READY`、9/9 步对齐、42/42 逐项；7 字段与 `RUN-095a2a4a40c6` 全一致 |
| 2026-11-11 · `方案 v0.2` | 消息层职责重划与插件清单 | 按「数据能不能丢」重划 RabbitMQ / Redis / Celery / PG 职责；9 项插件按 P0–P2 排序；同步修正 3 处「换 RabbitMQ 只改一处配置」过时结论 | `docs/archive/next-version-messaging-and-plugins.md`、`README.md` §1.2、`backend/app/tasks/celery_app.py` 注释、`docs/runbook/operations.md` | 仅文档/注释改动；demo 16/16 复跑通过，`run_id` 不变 |
| 2026-11-11 · `0.2.0-demo` | 可运行演示切片 `webapp/` | 新增零依赖 FastAPI + SQLite + 无构建静态前端；注册登录（pbkdf2 + HMAC JWT）、上传管理、SSE 流式问答、badcase 采集、admin 完成度与导出；全链路降级与断线恢复 | `webapp/`、`README.md`、`.gitignore` | 26/26 `DEMO_READY`（后续扩至 33/33）；SQLite/进程内队列为 PG/Celery 演示替身 |
| 2026-11-11 · 静态资源 `v=3` | 侧栏补齐 9 项 / 3 组 | 新增概览、检索调试、任务中心、评测中心、审计日志视图与 5 条 API；`audit_logs` 只追加台账 + 8 类动作埋点 | `webapp/routers_ops.py`、`db.py`、`static/` | API 14→19；确立「不查而非隐藏」权限分离；33/33 |
| 2026-11-11 · `0.2.0-demo` | 真实 LLM 接入 | 接入 Sensenova 代理 DeepSeek；新增 `LLMProvider` / `EmbeddingProvider` 适配器 seam，离线实现保留兜底；模型报错优雅降级 | `webapp/providers.py`、`rag.py`、`tests/`、`.env` | 密钥仅进 `.env`（gitignore）；pytest 13/13、selftest 33/33；`eval/` 冻结口径未破 |
| 2026-11-11 · 静态资源 `v=5` | 本地模型与模型设置页 | LM Studio Bge M3 嵌入（1024 维）、hybrid 检索（词法门禁 + 向量排序）、`app_settings` 运行时配置与 admin 设置页 | `webapp/settings.py`、`routers_settings.py`、`providers.py`、`rag.py`、`static/` | 配置即时生效；pytest 21/21；本地向量仍是 Milvus 替身 |
| 2026-11-11 · `0.2.0-demo` | Rerank 三档重构 | 确认 LM Studio 无 `/v1/rerank`，移除 `local` 档；改为 `off` / `llm`（LLM-as-reranker） / `external`（Cohere 风格，兼容 TEI） | `webapp/providers.py`、`rag.py`、`routers_settings.py`、`static/` | 实测 LLM 打分 9.0 / 2.0；pytest 24/24；不可用时优雅跳过并留痕 |
| 2026-11-11 · `0.2.0-demo` | 硅基流动真 cross-encoder 接入 | 外部 rerank 实测跑通并对比区分度；空 key / 错 key 返回 `None` 走跳过 | `.env`、`webapp/providers.py`、设置页 | 真相关 0.9316 vs 干扰 0.0160；24/24、33/33 |
| 2026-11-11 · `0.2.0-demo` | 本地 Qwen3-VL 8B 实测 | 文本链路可用（36.5s / 131 chunks、带引用）；视觉能力在本机 LM Studio 不可用，保持纯文本问答 | `webapp/providers.py`、`rag.py`、`tests/` | 对比基准：coder 7B 11.9–15.2s（快约 2.5 倍）；pytest 25/25 |
| 2026-11-11 · `0.2.0-demo` | Intern-AI Discovery 网关 | 新增第四档 LLM（14 个模型可切），与 Sensenova 互为备份；同上下文横向延迟基准 | `webapp/settings.py`、`providers.py`、`routers_settings.py`、`static/` | pytest 31/31；网关延迟抖动大，演示建议 `minimax-m3` |
| 2026-11-11 · `0.2.0-demo` | 429 分类与退避改造 | 区分 `rate_limit_exceeded`（1/2/4s + 抖动退避、尊重 `Retry-After`、上限 30s）与 `quota_exceeded`（不重试）；流式吐字后不再重试 | `webapp/providers.py`、`rag.py`、`static/app.js`、`webapp/README.md` | pytest 36/36；明确未做全局并发闸/令牌桶 |
| 2026-11-11 · 静态资源 `v=9` | 智能问答来源追溯 | 新增 `chat_sources` 表；SSE `meta`/`done` 携来源；三个回放接口；前端来源卡片、原文弹窗、历史会话回放 | `webapp/db.py`、`routers_chat.py`、`static/` | pytest 37/37；API 19→24；逐句 grounding 高亮仍属设计 |
| 2026-11-11 · 静态资源 `v=10` | 三组件全切外部 API + 评估报告 | 嵌入与重排切硅基流动、LLM 切 Discovery DeepSeek；新增 `effective_embedding()` 唯一事实源与缓存命名空间隔离；`WEBAPP_` 前缀隔离配置；产出评审向评估报告 | `webapp/settings.py`、`providers.py`、`rag.py`、`eval_report.py`、`.env`、`report/evaluation/evaluation-report.md` | pytest 41/41、e2e 33/33、backend 16/16；报告日期 2026-11-11，明确「非质量基线」 |

---

## 3. 2026-11-12（次日 · Git 纳入版本管理）

| 版本或日期 | 改进项名称 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-12 19:12 · `4992bed` | Git 仓库初始化 | `git init` + `main` 基线提交，收纳首日全部 187 个文件；`.gitignore` 排除密钥、依赖与产物 | 仓库根（`.env` 未入库） | 分支 `main`；`git grep` 校验无原始密钥 |
| 2026-11-12 19:25 · `b66d116` | 真实 API 评估工作台骨架 | 新增平行体系 `evalbench/`：公开基准调研、12 条自建样本、3 版提示词、3 组参数、`METRICS@1.0.0`、执行器、模型探测、展示页；不改 `eval/` 冻结对象 | `evalbench/`（29 文件 / 1890 行） | 样本依据 RGB / SQuAD 2.0 口径自建，非官方抽样；RGB 许可仅非商业 |
| 2026-11-12 19:35 · `2361ece` · `eval/v1-baseline` | 第 1 轮基线评估 | 3 模型 × 12 样本；评分口径由 `METRICS@1.0.0` 定稿至 `1.2.0`，前后对照留痕 | `evalbench/runs/`、`iterations/comparisons/` | 质量主指标饱和（全 1.0）；新增 `answer_economy` 作为收敛对照维度 |
| 2026-11-12 19:39 · `3a7dc41` · `eval/v2-prompts` | 第 2 轮提示词收敛 | 三版提示词对比，收敛到 `v2_grounded`；修复聚合延迟字段被末类别覆盖 | 分支 `eval/v2-prompts` | `answer_economy` 0.25→1.00、延迟 −42%；v3 无可判定增益且慢 19%，否决 |
| 2026-11-12 19:41 · `466a5cc` · `eval/v3-params` | 第 3 轮参数收敛 | A/B/C 三组对比，采纳 B（`temp=0`） | 分支 `eval/v3-params` | 主要依据为评估可复现性而非单次延迟差；C 否决 |
| 2026-11-12 19:49 · `5c0efc7` · `eval/v4-models` | 第 4 轮模型适配与选型 | 最终配置 × 3 模型分别记录；kimi 兼容性三步适配实证 | 分支 `eval/v4-models` | 最终配置 `v2_grounded` + B + `minimax-m3`；最终 run `RUN-a48c08c0b721` |
| 2026-11-12 19:57 · `a089a7f` · `demo/v1` | Demo 版本交付 | 展示页、逐轮迭代结论与项目记忆；每个 run 的快照回写 branch/commit | `evalbench/out/`、`iterations/iteration_log.md` | 6 个分支、7 个提交线性可追溯 |
| 2026-11-12 21:21 · `60720aa` | 评估测试可观测子页与治理层 | 新增 6 面板子页、12 个 API、7 张台账表、四维限流中间件、成本/预算引擎、权限矩阵与 11 项插件清单 | `webapp/observability.py`、`routers_evaltest.py`、`main.py`、`db.py`、`routers_chat.py`、`static/index.html` | 只读真实数据，写接口仅 admin；默认限流阈值宽松不误伤自测 |
| 2026-11-12 21:21 · `60720aa` · 静态资源 `v=11` | 前端 i18n / 多主题色 / 明暗模式 | 632 条字典的全量中英切换；6 套主题色 × 明/暗正交组合；三份独立持久化；样式变量全量化与响应式/可访问性优化 | `webapp/static/i18n.js`、`theme.js`、`style.css`、`index.html`、`app.js` | 无刷新、可逆、防闪烁；13 组对比度实测全部 ≥4.76（WCAG AA 正文） |
| 2026-11-12 21:21 · `60720aa` | 规则与能力清单文档 | 模块化改动清单、限流/权限/成本规则、验收标准；中型公司知识库能力清单（网络调研） | `report/assessment/enterprise-readiness.md`、`report/assessment/kb-capability-checklist.md`、`README.md`、`webapp/README.md` | 能力清单含 6 个可核对来源、50 条对照、Top10 建议 |
| 2026-11-12 21:21 · `60720aa` | 新增验收测试 | 10 项 pytest 覆盖表结构、权限边界、成本规则、预算拒绝、429 反馈、资源完整性等 | `webapp/tests/test_evaltest.py` | pytest 由 41 项增至 51 项 |
| 2026-11-12 21:32 · 静态资源 `v=11` | 前端缓存版本对齐 | `index.html` 中 `app.js?v=10` 与 `style.css?v=11` 不一致，会命中旧缓存；统一为 `v=11` | `webapp/static/index.html` | 本次日志核对时发现的遗留不一致 |

---

## 4. 缺陷修正清单（按发现阶段）

> 首日修正同样随 `4992bed` 基线入库；次日用 commit 标注。

| 版本或日期 | 改进项名称 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-11 · `0.2.0-demo` | Python 3.13 流式读取失效 | 已移除的 `HTTPResponse.makefile` 改为 `resp.fp.readline()` | `webapp/providers.py` | 仅接真实模型才暴露 |
| 2026-11-11 · `0.2.0-demo` | 中文检索整句当 token | 改为英文整词 + 中文相邻二元组，使「配网」可命中 | `webapp/rag.py` | 修复前永远空检 |
| 2026-11-11 · `0.2.0-demo` | 网关空 `choices` 误判 | 跳过流末尾 `choices: []` 的纯 usage 块；新增 `stream_interrupted` 不拼接兜底文案 | `webapp/providers.py` | 原会把正常回答判成 `model_error` |
| 2026-11-11 · `0.2.0-demo` | 零正文静默空白 | `empty_model_output` 标记 + 检索片段兜底 | `webapp/rag.py`、`tests/` | 推理模型只吐 `reasoning_content` 时触发 |
| 2026-11-11 · `0.2.0-demo` | 内联思考标签外露 | 新增 `_filter_inline_think()` 流式安全过滤（跨 chunk 切分可处理） | `webapp/providers.py` | `minimax-m3` 的 `<mm:think>` |
| 2026-11-11 · `0.2.0-demo` | 连接测试误报可用 | `test_llm` token 24→256，返回 `reasoning_only` 标记 | `webapp/providers.py` | 推理模型曾「正文空却报可用」 |
| 2026-11-11 · `0.2.0-demo` | 自测客户端超时过短 | 40s→180s | `webapp/selftest.py` | 网关冷启动可达 58s |
| 2026-11-11 · 静态资源 `v=9` | 来源接口双重前缀 | router 已有 `/api/chat` 前缀，装饰器改为 `/sources` 等 | `webapp/routers_chat.py` | 修复前历史/来源接口全部 404 |
| 2026-11-11 · 静态资源 `v=10` | 共享 `.env` 命名空间污染 | webapp provider 开关统一加 `WEBAPP_` 前缀，backend 零改动 | `webapp/settings.py`、`.env`、`tests/conftest.py`、`live_smoke.py` | 两边 `EMBEDDING_PROVIDER` 枚举互斥曾致 backend 启动失败 |
| 2026-11-11 · 静态资源 `v=10` | 向量缓存未隔离模型 | `cache_key` 带 provider + 模型名 | `webapp/settings.py`、`rag.py` | 否则切模型复用旧向量，余弦静默归零 |
| 2026-11-11 · 静态资源 `v=10` | 检索为空用例脆弱 | C12 查询改为随机无意义探针 | `webapp/selftest.py` | 原查询含通用二元组，累积文档后误命中 |
| 2026-11-11 · `v0.1 骨架` | backend 依赖缺失 | 按 `backend/requirements.txt` 补齐 | `backend/`（运行环境） | 此前「没报错只是没跑到」，补齐后 16/16 |
| 2026-11-11 · 静态资源 `v=10` | 脚本遮蔽标准库 | 修正 `sys.path` 顺序，`webapp/queue.py` 不再遮蔽 `queue` | `webapp/eval_report.py` | TestClient 曾无法启动 |
| 2026-11-12 · `2361ece` · `METRICS@1.1.0` | 评分器假阴性 | 拒答判定由固定关键词表改为「否定词 × 资料指代」组合 | `evalbench/core/scoring.py`、`configs/metrics.json` | 正确拒答曾被判 0 分；用 `rescore.py` 生成新 run，旧 run 保留对照 |
| 2026-11-12 · `2361ece` · `METRICS@1.2.0` | 指标饱和 | 新增 `answer_economy`，不参与主指标 | `evalbench/configs/metrics.json`、`core/scoring.py` | 使提示词/参数收敛有可判定依据 |
| 2026-11-12 · `3a7dc41` | 聚合延迟字段被覆盖 | `by_model.avg_latency_ms` 改为汇总全部记录 | `evalbench/core/scoring.py` | 用 `rebuild_summaries.py` 只重建派生 summary，records 未动 |
| 2026-11-12 · `5c0efc7` | 模型探测归因错误 | `max_tokens=24` 空正文改判为网关侧共性而非推理模型专属 | `evalbench/probe_models.py`、`out/models_probe.json` | `--recompute` 只改解释，不改原始测量值 |
| 2026-11-12 · `5c0efc7` | 展示页参数形式不一致 | `report.py --final-run` 同时支持空格与 `=` 形式 | `evalbench/report.py` | README 写的是空格形式 |
| 2026-11-12 · `60720aa` | 完成率超过 100% | 完成度与整体完成率钳制在 `[0,1]`；C16 断言同步 | `webapp/routers_admin.py`、`selftest.py` | 累积 badcase 超目标数时曾显示 105% |
| 2026-11-12 · `60720aa` | 无 value 选项翻译改值 | 翻译前固化中文原文到 `value` | `webapp/static/i18n.js` | 保证 badcase 判定提交值不变 |
| 2026-11-12 · `60720aa` | 动态文案切换不可逆 | 增加 `data-i18n` 精确重设 | `webapp/static/i18n.js`、`app.js` | 语言切换可逆、无刷新 |
| 2026-11-12 · `60720aa` | 测试污染评估运行目录 | router 统一引用可注入的 `obs.EVALBENCH_RUNS`，测试隔离到临时目录 | `webapp/routers_evaltest.py`、`tests/test_evaltest.py` | 避免 pytest 写入 `evalbench/runs/` |
| 2026-11-12 · `60720aa` | 写接口权限口径不一致 | `/ratelimit/probe` 收紧为 admin-only | `webapp/routers_evaltest.py` | 保持「所有写接口仅 admin」 |
| 2026-11-12 21:32 · `v=11` | 静态资源版本不一致 | `app.js?v=10` 统一为 `v=11` | `webapp/static/index.html` | 防止浏览器命中旧 JS 缓存 |

---

## 5. 验证结果快照（2026-11-12 最终态）

| 检查项 | 命令 | 结果 |
|---|---|---|
| webapp 单元测试 | `python -m pytest webapp/tests -q` | 51 passed |
| webapp 端到端自测 | `python webapp/selftest.py` | 33/33 `DEMO_READY` |
| 演示物料自测 | `python demo/selftest.py` | 16/16，`run_id=RUN-095a2a4a40c6` 未变 |
| 评测 harness | `python -m unittest discover -s eval/tests -t .` | 14 OK |
| 评估工作台 | `python -m unittest discover -s evalbench/tests -t .` | 16 OK |
| 生产骨架 | `cd backend && python -m pytest -q tests` | 16 passed |
| 前端语法 | `node --check` × 3（app.js / i18n.js / theme.js） | 全部通过 |
| 冻结边界 | `git diff main..HEAD -- eval/` | 为空；`__TBC__` / `NOT_COMPARABLE` 口径未改 |
| 密钥检查 | `git grep -E 'sk-[A-Za-z0-9]{20,}'` | 无命中；`.env` 未入库 |

---

## 6. 待补充事项与已确认边界

**仍待补充**（仓库与文档中确无记录，不推断）：

| 项目 | 说明 |
|---|---|
| 正式发布版本号（如 `v1.0.0`）、发版说明与变更人 | 项目至今只有基线 / 分支 / commit 与模块内部版本标识 |
| 首日各改进项的精确时刻 | 日志按「同日追加」记录，无时间戳 |
| 真实供应商计费单价与账单校准 | 当前 `PRICES` 为演示估算值，非报价 |
| 质量基线冻结与阈值 | `eval/` 仍 `comparable=false` / `NOT_COMPARABLE`，`real_api` 仍被契约门禁阻断 |
| 视觉对比度的屏幕阅读器实测 | 已做 13 组数值计算（均 ≥4.76），未做辅助技术实测 |

**已确认未落地**（有明确记录，不是信息缺失，故不标「待补充」）：

| 项目 | 状态 |
|---|---|
| 多租户行级隔离、部门树、逐段落 ACL | 架构预留；`webapp/` 仅单租户 `default` + admin 门禁 + owner 过滤 |
| 全局并发闸 / 令牌桶、压测、容灾演练、监控告警、灰度回滚 | 未做；限流为进程内滑动窗口，单实例有效 |
| 内容安全 / PII 脱敏、SSO/OIDC、审计留存合规 | 未做（`docs/runbook/operations.md` 标 C 档） |
| 逐句 grounding 高亮、Milvus 真实向量库 | 未做 / 组件替身 |

---

## 7. 本日志修订记录

| 版本或日期 | 改进项名称 | 改动说明 | 影响范围 | 备注 |
|---|---|---|---|---|
| 2026-11-12 21:32 | 改进日志补全 | 首日 15 项改进与 13 项修正由「待补充」改为真实版本标识（`v0.1 骨架 / 4992bed`、`EVAL-PLAN@0.1.0`、场景 `1.0.0`、`0.2.0-demo`、静态资源 `v=3/5/9/10`）；新增版本坐标对照、首日设计文档组、资源版本对齐两处条目；「待补充」收敛至 5 项确无记录的信息，另列 4 项已确认未落地边界 | `docs/archive/CHANGELOG.md` | 依据 `git show 4992bed`、`docs/` 各文档头部版本字段与两日工作日志；Git 于 11-12 才初始化，首日成果全在基线提交中 |
| 2026-11-12 21:32 · `v=11` | 前端缓存版本对齐 | `app.js?v=10` → `v=11` | `webapp/static/index.html` | 与 `style.css?v=11` 一致 |

> 说明：本日志只记录已发生的改动，不把「设计中」「建议」「计划」写成已完成；已确认未落地的项单独列在 §6，不用「待补充」掩盖。
