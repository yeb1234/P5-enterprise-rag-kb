# P5F 文档与代码目录结构审计（商业交付级）

- 日期：2026-12-17
- 范围：`P5F 企业级知识库项目` 工作区（含 docs、代码目录、配置样例、构建上下文、CI、评测资产）
- 性质：只读审计；本轮不改业务代码、不移动/删除现有文件（仅新增本报告并登记索引）
- 基线状态：审计开始时工作区有 **64 项未提交改动**（40 修改 + 24 未跟踪）。任何目录调整前先提交一次基线，避免移动文件时与未提交改动混在一起

## 0. 结论

**三层骨架（`frontend / backend / agent`）和文档/报告分层已经成立，不需要推倒重排；当前距离“商业交付级”主要差在交付卫生、可复现构建、文档单一事实源和目录入口清晰度。**

| 级别 | 数量 | 判断 |
|---|---:|---|
| P0（对外交付前必须修） | 4 | 构建不可复现、CI 依赖漂移、配置样例缺件、版本/测试数/目录口径互相打架 |
| P1（交付前应修） | 7 | 文档索引漏项与 1 条真实断链、根目录遗留物料、评测大文件入库、缺商业元文件、目录 README 缺失、应用包混脚本、演示语料重复 |
| P2（可选收敛） | 5 | docs 细目录合并、报告命名/截图归档策略、旧截图刷新、前端工程化、Windows 一键入口 |

**已经做对、不要动的地方：**

- 根目录按 `frontend / backend / agent` 分层，支撑目录 `evals / docs / delivery / scripts / runtime / docker` 职责清楚。
- 根 `pytest.ini` 统一 13 个 `tests/` 目录与 `PYTHONPATH`；`.github/workflows/ci.yml` 已有 PostgreSQL 16 单测流水线。
- `docs/README.md` + `docs/reports/README.md` 双入口是正确形态；实测 172 篇 Markdown、259 条相对链接，仅 **1 条真实断链**（其余 6 条是文档内代码/占位符示例）。
- 5 套 compose 配置（含本地 `.env.langfuse`）均通过 `docker compose config -q`。
- 密钥与个人材料边界基本正确：`.env`、`.env.langfuse`、`.data/`、`runtime/`、`delivery/career/`、`docs/reports/ui/**/*.png` 均已被 `.gitignore` 排除；前端有 `package-lock.json`。
- `docs/reports` 的“报告=某时点实测结论”的定位，以及 `delivery/README.md` 的外发边界说明，方向正确，应保留。

## 1. P0：对外交付前必须修

### P0-1 Docker 构建上下文没有边界，镜像依赖本机脏目录（可复现性缺陷）

**证据**

- 根目录没有 `.dockerignore`。
- `docker-compose.showcase.yml` 有 4 个 `build.context: .`；`docker-compose.yml` 也有 1 个 `context: .`。
- 当前工作区体量：`.data` **2407.2 MB**、`evals` **590.4 MB**、`.mineru-env` **569.2 MB**、`.venv` **312.8 MB**、`frontend/node_modules` **143.2 MB**、`runtime` **68.7 MB**、`docs` **49.1 MB**。没有 `.dockerignore` 时，这些都会进入 Docker 构建上下文（还会把 `.env` 发给 daemon）。
- `backend/webapp/Dockerfile` 有 `COPY backend/webapp/ ./backend/webapp/`。`backend/webapp/out/` 有 **96 个文件且被 `.gitignore` 排除**——本机构建会把本地评测产物打进镜像，干净克隆构建则没有，镜像内容随机器变化；且镜像里会带 `tests/`。

**影响**：构建慢、镜像体积与内容不可复现、存在把本机配置/评测产物带入交付镜像的风险；面试或客户现场从干净克隆重建时行为不一致。

**建议**

1. 新增根 `.dockerignore`，至少排除：`.git`、`.env*`、`.data`、`.venv`、`.mineru-env`、`node_modules`、`frontend/dist`（按各栈实际需要决定是否保留）、`runtime`、`work`、`blobs`、`docs/reports/ui`、测试缓存、`.pytest_cache`、`**/__pycache__`、`evals/evalfmt/.cache`、`evals/evalbench/runs` 等。
2. `backend/webapp/Dockerfile` 改为显式 COPY 运行所需内容（`*.py`、`static/`、`kg/`、`perm/`、`eval_datasets/` 等），不要把 `out/`、`tests/` 带进镜像；若 `out/` 有运行期必需的只读事实源，应迁到受版本管理的 fixtures 路径并在 Dockerfile 明确 COPY。
3. 在干净临时目录 clone 后跑一次镜像构建 + 启动冒烟，作为交付验收步骤。

### P0-2 依赖清单与 CI 漂移：当前 CI 在新环境大概率红

**证据**

- `backend/webapp/Dockerfile` 安装 `langgraph>=1.2.0`、`langgraph-checkpoint-postgres>=2.0.0`；根 `requirements.txt` **没有这两项**。
- `agent/graphs/agentflow/tests/test_graph.py` 在模块顶层直接 `from langgraph... import ...`，没有 `pytest.importorskip`。
- `.github/workflows/ci.yml` 只执行 `pip install -r requirements.txt` 后 `pytest`，因此全新 CI 环境缺 `langgraph` 会在收集阶段失败。
- CI 用 Python **3.13**；`backend/webapp/Dockerfile` 与 `backend/Dockerfile` 的运行镜像是 Python **3.11**，测试版本与交付运行时不是同一版本。
- CI 没有前端 `npm ci && npm run build`，也没有 5 套 compose 的 `config -q` 校验（本轮人工验证 5 套均通过）。

**建议**

1. 依赖单一事实源：根 `requirements.txt` 覆盖全量测试环境（补 `langgraph`、`langgraph-checkpoint-postgres`）；镜像若只需运行依赖，用 `requirements.runtime.txt` 或 `requirements.in` + 编译/约束文件生成，禁止 Dockerfile 与 requirements 各写一份。
2. 对齐 Python 版本：要么镜像升到 3.13，要么 CI 测 3.11（或两版本矩阵），并把 README 徽章 `Python 3.11+` 一起改准。
3. CI 增补：`npm ci && npm run build`（`frontend/`）、5 套 `docker compose -f ... config -q`（用各自样例 env）；如成本允许加一个最小构建冒烟。

### P0-3 配置样例不完整：干净克隆拉不起 Langfuse / dual / graphrag

**证据**

- `.env.langfuse` 已被 `.gitignore` 排除，仓库没有 `.env.langfuse.example`；直接执行 `docker compose -f docker-compose.langfuse.yml config -q` **退出码 1**，大量变量为空（`MINIO_IMAGE`、`MINIO_ROOT_USER` 等）。
- `.env.example` 缺少无默认值的必需变量：
  - `docker-compose.dual.yml` 缺 `WEBAPP_APP_PG_PASSWORD`
  - `docker-compose.infra.yml` 缺 `NEO4J_AUTH`
  - `docker-compose.langfuse.yml` 缺整套 Langfuse/MinIO/ClickHouse 变量
  - `docker-compose.yml`、`docker-compose.showcase.yml` 通过

**建议**

1. 新增脱敏 `.env.langfuse.example`，覆盖 Langfuse 栈所有必需变量。
2. 在 `.env.example` 补齐 `WEBAPP_APP_PG_PASSWORD`、`NEO4J_AUTH` 等无默认值变量；或把“main/showcase 通用”和“dual/infra-graphrag/langfuse 专用”分文件写清。
3. 文档增加 **5 套 compose 矩阵**（用途、启动命令、所需 env 文件、端口、数据卷），CI 使用样例 env 做 `config -q`。

### P0-4 版本号、测试数、文档口径互相冲突（商业交付最显眼的问题）

**证据**

| 位置 | 说法 | 与实际/彼此冲突 |
|---|---|---|
| `README.md` / `README.en.md` 徽章 | v1.7.1 / 681 passed | 与下方版本节“680 passed”不一致 |
| `README.md` 版本节 | 当前 v1.7.1（2026-11-30），680 passed | `docs/archive/CHANGELOG.md` 顶部已写到 **v1.7.3** |
| `docs/archive/CHANGELOG.md` | 顶部 v1.7.3（2026-11-30），但文首写“记录范围 2026-11-11 ~ 2026-11-12” | 日志已停在 11-30，12-15/12-17 改动未入账 |
| `docs/README.md` | 2026-12-15 复核 682 passed / 688 passed 两处；目录“共 82 篇” | 表内数字合计 83；实际 tracked docs Markdown 111（含 reports 27）；`architecture/` 小节标题写（8）但表内 9 行、实际 11 篇 |
| `delivery/README.md` | “三个子包”“三套 compose”“预期 670 passed” | 实际有 `showcase/demo/career/mock` 四项；compose 共 5 套；测试数早已不是 670 |
| `README.md` 项目结构 | “四套 `docker-compose*.yml`” | 实际 5 套（缺 `.dual.yml` 的口径） |
| `frontend/package.json` | version 1.3.0 | 若它独立于项目版本需注明；否则与项目 v1.7.x 不同步 |
| `docs/reports/README.md` | 报告索引 | 没有“性能”“UI”章节；12-15 后新增的 `strata-local-model`、`p5-strata-siliconflow-combo-2026-12-17`、`performance/2026-12-17-p5-performance-audit.md`、4 篇 UI 报告未登记 |

**建议**

1. 建立唯一发布事实源（如根 `CHANGELOG.md` + `docs/releases.md`，或统一的版本头），明确“项目版本 / 前端包版本 / 评测集版本”三者的关系。
2. 统一刷新 README 中英文、delivery README、docs/README、reports/README；测试数以最近一次真实全量运行为准，不要手写多个来源。
3. 在 docs 下新增或约定“文档口径检查”脚本：统计 docs 篇数、索引覆盖、断链、README 版本号，每次交付前跑。

## 2. P1：商业交付前应修

### P1-1 文档索引漏项与 1 条真实断链

- 真实断链：`evals/evalfmt/industrial/README.md:5` 指向 `../../docs/industrial-instruction-benchmark.md`，实际文件在 `docs/quality/industrial-instruction-benchmark.md`，应改为 `../../../docs/quality/industrial-instruction-benchmark.md`。
- 全工作区 118 篇 docs Markdown 中，未被 `README.md` / `docs/README.md` / `docs/reports/README.md` 索引的共 **8 篇**：
  - `docs/architecture/department-permission.md`
  - `docs/reports/review/security-check-2026-11-30.md`
  - `docs/reports/performance/2026-12-17-p5-performance-audit.md`
  - `docs/reports/evaluation/p5-strata-siliconflow-combo-2026-12-17.md`
  - `docs/reports/ui/UI-SPEC.md`、`UI-UPGRADE-REPORT.md`、`mock-refresh-2026-12-15.md`、`viewas-three-tier-2026-12-15.md`
- `docs/reports/README.md` 需新增“性能”“UI/交互验收”分节并补最新报告行。
- `docs/perf/latency-report.md` 与 `docs/quality/industrial-instruction-benchmark.md` 被评测脚本读取，**不要移动**；在 `reports/README.md` 保留登记并补指向新性能报告的交叉引用即可。

### P1-2 根目录与工作区遗留物料

| 项 | 现状 | 建议 |
|---|---|---|
| `runtimeworkjunit_all_2026-12-15.xml` | 根目录 83.8KB，是 2026-12-15 的 pytest JUnit 结果（682 tests）；未跟踪也未被忽略 | 删除或移到 `runtime/test-reports/`，`.gitignore` 加 `runtimeworkjunit*.xml` / `*.xml` 输出规则 |
| `blobs/` | 根目录 8 个小文件（约 0.1MB），是上传 blob 遗留；`.gitignore` 没忽略它 | 内容并入 `runtime/blobs/`（或确认无引用后删除），`.gitignore` 加 `/blobs/`；核对代码默认 blob 路径，避免默认落根目录 |
| `delivery/mock/mock-build-20261216/` | 17 个未跟踪文件，含写死 `C:\tmp\p5src`、`~/docker/new-macbook-lan`、147 服务器的个人静态 Mock 构建说明 | 属于个人演示物料，不属于产品交付包：移到 `delivery/career/` 或仓库外归档；不要留在 `delivery/` |
| `config/` | 空目录 | 删除，或放非密钥模板并写 README；空目录在 git 中不可追踪 |
| `backend/.data/` | 空目录 | 删除 |
| `work/` | 1.5MB，旧概念图与一次性种子脚本，已忽略 | 可归档到仓库外或删除，避免本地工作区误导 |
| `docs/reports/ui/` | 本地 308 文件 / 45.5MB，其中 279 张 PNG（已忽略），tracked 仅 27 个 MD/JSON，迭代目录 `base/g1/g2/g3/live/final/` 大量重复截图 | 本地只保留 `final/`、`assets/` 等最新验收图；历史迭代打包移出或归档到 `runtime/`；在 `docs/reports/ui/README.md` 写清证据留存策略 |

### P1-3 评测资产入库体量偏大（不符合仓库自己的 Harness 规则）

- `evals/` 被 git 跟踪 **44.8 MB / 480 文件**：
  - `evals/evalbench/datasets`：23 文件，22.6MB（`squad_v2_full.jsonl` 16.0MB、RAGTruth parquet 3.8MB、CMRC parquet 1.1MB…）
  - `evals/eval/benchmarks`：75 文件，12.7MB（原始 JSONL 与多组 detail 结果）
  - `evals/evalbench/runs`：230 文件，8.7MB（`RUN-*` 逐轮记录）
- `docs/conventions/HARNESS.md` 所依据的项目布局规范要求评测目录“不跟踪大文件”。
- **建议**：公开原始数据集改为 `scripts/download_eval_data.py` + sha256 校验（或 Git LFS）；`runs/`、`out/` 作为可再生产物加入 `.gitignore`；保留小型自建集与冻结契约；新增 `evals/README.md` 写清数据来源、下载命令、哪些结果属于交付证据。

### P1-4 缺商业交付工程元文件与依赖锁定

- 根目录缺少：`LICENSE`（或专有许可声明）、`SECURITY.md`、`CONTRIBUTING.md`、根 `CHANGELOG.md`、`pyproject.toml`（lint/format/测试配置）、`.dockerignore`。
- Python 依赖只有宽范围约束，且根 `requirements.txt` 与 `backend/requirements.txt` 并行维护、内容不同；`backend/requirements.txt` 注释也写着“交付前应 pip freeze 固化”。
- 前端有 `package-lock.json`（好），但 `package.json` 只有 `dev/build/preview`，没有 lint/test 脚本与 ESLint 配置。
- **建议**：先确定许可类型（商业专有 / 开源）再补 LICENSE 与 SECURITY；增加 `requirements.lock.txt`（或 `uv.lock`）；补 `.editorconfig`、ruff（仅对新增/改动文件生效，避免一次性全仓标红）；在 `CONTRIBUTING.md` 写清分支、提交、测试与文档索引规则。

### P1-5 一级目录缺入口 README，两套后端/两套前端的主次不清楚

- 缺 README 的目录：`backend/`、`agent/`、`evals/`、`scripts/`、`docker/`、`frontend/`、`data/`。
- 现状存在两套可服务入口：
  - `backend/app`（`docker-compose.dual.yml` 的 kb-api，端口 12105）
  - `backend/webapp`（主站演示切片 / `docker-compose.showcase.yml`，12305；含 `static/` 旧零构建页面）
  - `frontend/`（React 管理端，12905） vs `backend/webapp/static/`（静态页面切片）
  - `delivery/showcase`（解析工作台 12405）
- 商业评审看到 `backend/app` 与 `backend/webapp` 很容易误判“重复实现”。**建议**根 README 增加“运行单元矩阵”（服务名、代码目录、compose、端口、角色：主线/演示切片/独立工作台），并为上述目录各补 1 页 README：职责、入口文件、依赖方向、不要放什么。

### P1-6 应用包内混入批量脚本与评测采集脚本

- `backend/webapp/` 根目录混有 9 个 `scripts_*.py`：`scripts_backfill_embeddings.py`、`scripts_eval_latency.py`、`scripts_eval_local_llm.py`、`scripts_eval_stack_combo.py`、`scripts_eval_summary.py`、`scripts_loadtest_combo.py`、`scripts_rerank_relay.py`、`scripts_tune_local_profile.py` 等，以及 5 个 `eval_*.py`。
- 后果：运行包（还会被 Docker COPY）混入运维/评测/压测脚本；审阅者难分主链路与工具。
- **建议**：先把 `scripts_*.py` 迁到 `scripts/eval/`（或 `evals/` 对应子包），同步修正文档引用（`model-profiles.md`、`model-eval-qwen4-a3b.md` 等）；`eval_report.py`、`selftest.py` 被接口/演示当事实源，可留在原位或抽到 `services/eval/`。迁移后跑全量 pytest 与容器 import 冒烟。

### P1-7 演示语料 `data/kg_demo/` 的定位重复且未进 README 结构

- 根目录 `data/kg_demo/` 有 26 个文件；`docs/architecture/kg-three-layers.md` 写明事实源是 `backend/webapp/kg/demo_corpus.py`，运行期写入 `/app/.data/kg_demo`，根目录这份是落盘副本。
- 根 README 的“项目结构”没有列出 `data/`，评审会疑惑它和 `.data/`、`runtime/` 的关系。
- **建议**：明确三类数据的规则——`data/`（只读演示种子）、`.data/`（本机运行数据，不入库）、`runtime/`（本机 blob/临时产物，不入库）；把 `data/kg_demo/` 移到 `delivery/demo/samples/kg_demo/` 或保留并在 README/目录 README 解释“由 `demo_corpus.py` 生成，仅作演示语料快照”。

## 3. P2：可选结构收敛

1. **docs 细目录收敛**：`docs/` 下除 reports 外已有 19 个目录，其中 `shared-infra` 1 篇、`perf` 1 篇、`cache-recovery` 2 篇、`content-safety` 3 篇、`knowledge` 3 篇。商业文档 IA 可以收敛为 6–8 个顶层主题（如 `architecture`、`design`（retrieval/parsing/knowledge）、`operations`、`quality`、`security`、`reports`、`archive`），但改动会牵动大量链接与评测读取路径；**优先级低，建议先修索引与口径，暂不物理搬迁**。
2. **报告命名规则**：`docs/reports/README.md` 约定 `<主题>-<YYYY-MM-DD>.md`，但新报告出现日期前置 `2026-12-17-p5-performance-audit.md`，早期报告多数无日期。建议二选一固化（推荐 `<主题>-<YYYY-MM-DD>.md`），旧文件不改名只在新报告执行。
3. **README 视觉资产过旧**：`docs/assets` 主截图多为 2026-11-27/11-30，产品在 12-15 已增加角色切换、view-as、Mock 等工作；对外展示前更新一张总览图即可，不必重拍所有页面。
4. **前端工程化**：`frontend/package.json` 只有 `dev/build/preview`；可补 ESLint + Vitest（至少覆盖 API client/关键组件），CI 加 `npm run build`（已经在 P0-2 提）。
5. **Windows 交付入口**：根目录只有 `run-demo.sh`；现有 PowerShell 测试脚本在 `scripts/run_all_tests.ps1`。建议文档写清 Windows 下 compose 命令，或补 `scripts/dev_up.ps1`，避免 Windows 交付现场临时找命令。

## 4. 建议落地后的目录形态（最小改动版）

```text
P5F 企业级知识库项目/
├─ README.md / README.en.md          # 同步：版本、测试数、5 套 compose 矩阵、运行单元图
├─ CHANGELOG.md                      # 或 docs/releases.md 作为唯一版本事实源
├─ LICENSE / SECURITY.md / CONTRIBUTING.md
├─ .env.example / .env.langfuse.example
├─ .dockerignore / .gitignore
├─ docker-compose.yml / .showcase.yml / .dual.yml / .infra.yml / .langfuse.yml
├─ pytest.ini / requirements.txt（+ requirements.lock.txt）
├─ frontend/                         # 补 README、lint/test
├─ backend/
│  ├─ README.md                      # 解释 app（kb-api）vs webapp（演示切片/静态页）
│  ├─ app/  webapp/  parsing/  cache/  sandbox/  migrations/  tests/
├─ agent/
│  ├─ README.md
│  └─ graphs/agentflow/  retriever/{kgraph,llmwiki,knowledge}/  harness/guardrails/
├─ evals/
│  ├─ README.md                      # 数据集来源/下载/证据边界
│  ├─ eval/  evalbench/  evalfmt/  bom/   # 大文件移出或 LFS，runs/ 不入库
├─ delivery/
│  ├─ README.md
│  ├─ showcase/  demo/
│  └─ （career/、mock/ 不入库，留本机或仓库外）
├─ scripts/
│  ├─ README.md
│  ├─ eval/                          # 从 backend/webapp/scripts_*.py 迁来
│  └─ legacy/
├─ data/（或 delivery/demo/samples/kg_demo）  # 只读演示种子，写清与 .data/runtime 的区别
├─ docs/
│  ├─ README.md / reports/README.md  # 计数准确、8 篇漏项补齐、断链修正
│  ├─ architecture/ runbook/ conventions/ quality/ security/ parsing/
│  ├─ retrieval/ production/ kb-routes/ knowledge/ content-safety/ ...
│  ├─ reports/{acceptance,review,evaluation,verification,assessment,performance,observability,ui}/
│  ├─ archive/  assets/
└─ runtime/ .data/                    # 本机运行产物，已忽略；文档说明存储与清理策略
```

## 5. 建议执行顺序

1. **先提交当前 64 项改动作为检查点**（性能修复、AgentFlow 补测、新报告已混在工作区），再做任何移动/删除。
2. **P0 快速修复**：`.dockerignore` → 依赖清单与 CI 对齐 → `.env.langfuse.example` + `.env.example` 补必需项 → README/docs/version 口径同步 + 断链修复。
3. **P1 交付卫生**：根目录 leftover 清理与 `.gitignore` 补齐 → 评测大文件移出/LFS + `evals/README.md` → 补商业元文件与目录 README → `backend/webapp/scripts_*.py` 迁移 → 文档索引补齐与 UI 证据归档策略。
4. **P2 打磨**：docs 目录收敛评估、报告命名统一、README 截图刷新、前端 lint/test、Windows 启动脚本。
5. **验收闸门**：全量 `pytest`；`frontend npm run build`；5 套 compose `config -q`（仅样例 env）；Markdown 相对链接扫描 0 真实断链；`git status` 不出现 `runtimeworkjunit*.xml`、`blobs/`、`delivery/mock/`；干净克隆构建 `kb-webapp` 镜像并启动冒烟。

## 6. 审计方法与边界

- 全量盘点根目录、二级/三级目录、`docs/` 118 篇 Markdown、`git ls-files` 跟踪清单与体量、`.gitignore`、5 套 compose、`backend/webapp/Dockerfile`、`.github/workflows/ci.yml`、根 `requirements.txt`、前端 `package.json` 与锁文件。
- Markdown 链接扫描覆盖 172 篇（排除 `.git/.venv/.mineru-env/.data/node_modules/dist`），相对链接 259 条，7 条告警中 1 条真实断链、6 条为代码/占位符文本。
- `docker compose config -q` 验证：5 套在各自所需 env 下均通过；`.env.langfuse` 缺失时 langfuse 栈失败。
- 未读取或输出任何 `.env` / `.env.langfuse` 密钥值；未改动任何业务代码、配置或既有文档。

## 7. 落地状态（2026-12-17 续轮）

| 项 | 状态 | 落地内容 |
|---|---|---|
| P0-1 构建边界 | 已完成 | 新增根 / `backend/` / `frontend/` 三份 `.dockerignore`；webapp 镜像显式 COPY 运行目录，不再带入 `out/`、`tests/`；前端改 `npm ci` |
| P0-2 依赖与 CI | 已完成 | 新增 `requirements-base.txt`（补齐 langgraph、pydantic-settings、minio、pymilvus），`requirements.txt` 仅追加测试依赖（pytest/httpx/numpy）；CI 改 Python 3.11 + Node 22 前端构建 + 五套 compose 校验 + `scripts/check_docs.py` |
| P0-3 配置样例 | 已完成 | 新增脱敏 `.env.langfuse.example`（覆盖 Langfuse 栈全量变量），`.env.example` 补 `WEBAPP_APP_PG_PASSWORD`、`NEO4J_AUTH`；五套 compose 用样例 env 全部通过 `config -q` |
| P0-4 版本/口径 | 已完成 | 统一发布版本 **v1.8.0**（README 中英文 / FastAPI / frontend 包与锁文件）；README 测试数改为 2026-12-17 实测 `702 passed, 5 skipped`；补 `CHANGELOG` v1.8.0；docs 计数与索引刷新 |
| P1-1 断链与漏索引 | 已完成 | 修正 industrial README 断链；`docs/reports/README.md` 增性能/UI 分节并登记 12-15 后新报告；`docs/README.md` 补 3 篇架构文档并更新目录口径 |
| P1-2 遗留物 | 大部分完成 | 删除根 JUnit 日志；根 `blobs/` 并入 `runtime/blobs/`；`delivery/mock` 归档到被忽略的 `delivery/career/`；删除空 `config/` 与 `backend/.data/`；`.gitignore` 补规则。仍保留：`docs/reports/ui/` 本地截图策略（已不入库，未清理历史迭代） |
| P1-3 评测大文件 | 待后续 | 已新增 `evals/README.md` 说明数据边界；历史 44.8MB 跟踪文件未迁出，未引入 LFS |
| P1-4 商业元文件 | 部分完成 | 新增 `SECURITY.md`、`CONTRIBUTING.md`、`.dockerignore`；**`LICENSE` 待确认许可类型**，依赖锁文件与 ruff/ESLint 未加 |
| P1-5 目录 README | 已完成 | 新增 `backend/`、`agent/`、`evals/`、`scripts/`、`docker/`、`frontend/`、`data/` 七份 README；根 README 结构同步 |
| P1-6 应用包脚本 | 待后续 | `backend/webapp/scripts_*.py` 仍在原位，迁移前保持引用可用 |
| P1-7 演示语料 | 已完成 | 新增 `data/README.md` 说明只读种子 / `.data/` / `runtime/` 三类数据边界，未移动 `data/kg_demo/` |

**本轮验收**：全量 pytest `702 passed / 5 skipped`（容器内 Python 3.11，源码副本）；`npm run build` 通过；五套 compose 样例 env `config -q` 通过；`python scripts/check_docs.py` 通过（170 篇 Markdown，断链 0、索引完整）；`backend/webapp/Dockerfile` 按新依赖与显式 COPY 边界构建成功并完成 `import webapp.main` 冒烟（临时镜像标签已清理）。