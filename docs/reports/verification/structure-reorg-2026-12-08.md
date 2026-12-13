# 目录结构重排验收：frontend / backend / agent 三层（2026-12-08）

> 目的：按 `yeb-agent-harness` 的三层架构，把运行代码从 `src/` 一级源码根拆成根目录可见的 `frontend / backend / agent`，部署物料收进 `docker/`，让打开项目就能分辨前端、后端与 Agent 层。
> 结论：物理目录迁移、路径适配、全量测试、四套镜像构建与两个演示端口均已完成；`backend` 与 `agent` 之间的跨层 import 仍是过渡状态，未宣称已实现 HTTP 隔离。

## 一、前后对比

| 层级 | 上一版（商业交付结构） | 当前（harness 三层结构） |
|---|---|---|
| 根目录代码入口 | `src/` 一个源码根 | **`frontend/`、`backend/`、`agent/` 三个一级目录** |
| 前端 | `src/frontend/` | `frontend/` |
| 后端 | `src/backend/`、`src/webapp/`、`src/parsing/`、`src/cache/`、`src/sandbox/` | `backend/app/`、`backend/webapp/`、`backend/parsing/`、`backend/cache/`、`backend/sandbox/` |
| Agent 编排 | `src/agentflow/` | `agent/graphs/agentflow/` |
| 检索与知识 | `src/kgraph/`、`src/llmwiki/`、`src/knowledge/` | `agent/retriever/kgraph/`、`agent/retriever/llmwiki/`、`agent/retriever/knowledge/` |
| 安全层 | `src/guardrails/` | `agent/harness/guardrails/` |
| 部署与网关 | `infra/nginx/`、`infra/docker/` | `docker/nginx/`、`docker/Dockerfile.parse`、`docker/Dockerfile.sandbox` |
| 支撑目录 | `evals / docs / delivery / scripts / runtime` | 保留，不塞进三层代码目录 |

根目录只保留工程入口文件：`README.md` / `README.en.md`、`pytest.ini`、`requirements.txt`、`run-demo.sh`、四套 `docker-compose*.yml` 与 `.env*`。

## 二、路径适配

- `pytest.ini`：13 个 `tests/` 目录改到 `backend/...`、`agent/...`、`evals/...`、`delivery/showcase/tests`；`pythonpath` 改为 `.`、`backend`、`agent/graphs`、`agent/retriever`、`agent/harness`、`evals`、`delivery`。
- `scripts/run_all_tests.ps1` / `.sh`、`.github/workflows/ci.yml`：`PYTHONPATH` 同步为上述根路径。
- `backend/webapp/Dockerfile`、`delivery/showcase/Dockerfile`、`docker/Dockerfile.parse`、`docker/Dockerfile.sandbox`：COPY 路径与容器内 `PYTHONPATH` 同步。
- `docker-compose.yml`、`docker-compose.showcase.yml`：build context / dockerfile / volume / nginx 配置路径同步。
- `run-demo.sh`：两个演示镜像的 Dockerfile 路径同步。
- 代码内 `ROOT`：`backend/pgkit.py` 的 `.env` 查找改为 `parent.parent`；`agent/graphs/agentflow/tracing.py` 的 trace 目录改为 `parents[3]`。
- `.gitignore`：`frontend/tsconfig.tsbuildinfo`、`backend/webapp/out/`、`backend/celerybeat-schedule` 同步到新路径。
- 文档：`README.md`、`README.en.md` 的“项目结构”换为三层树；`docs/README.md` 的交付结构说明同步；`delivery/README.md` 的代码位置改为 `frontend/ backend/ agent/`。

## 三、验证结果

| 检查 | 命令 | 结果 |
|---|---|---|
| 全量测试 | `powershell -File scripts/run_all_tests.ps1` | **670 passed / 0 failed**（35.32s） |
| 演示自测 | `.\.venv\Scripts\python.exe delivery\demo\selftest.py` | **16 / 16**，`run_id=RUN-10b534c124e1` |
| 演示栈配置 | `docker compose -f docker-compose.showcase.yml config -q` | 退出码 0 |
| 主栈配置 | `docker compose -f docker-compose.yml config -q` | 退出码 0 |
| 基础设施配置 | `docker compose -f docker-compose.infra.yml config -q` | 退出码 0 |
| webapp 镜像 | `docker build -f backend/webapp/Dockerfile -t kb-webapp:dev .` | 构建成功 |
| showcase 镜像 | `docker build -f delivery/showcase/Dockerfile -t kb-showcase:dev .` | 构建成功 |
| parse 镜像 | `docker build -f docker/Dockerfile.parse -t kb-parse:dev .` | 构建成功 |
| sandbox 镜像 | `docker build -f docker/Dockerfile.sandbox -t kb-sandbox:dev .` | 构建成功 |
| 演示栈 | `docker compose -f docker-compose.showcase.yml up -d --build webapp showcase worker sandbox` | 四个容器全部 healthy |
| 主站 | `http://127.0.0.1:12305/` | HTTP 200 |
| API 直连 | `http://127.0.0.1:12705/`、`/api-docs` | HTTP 200 |
| 解析工作台 | `http://127.0.0.1:12405/` | HTTP 200 |
| 文档链接 | `runtime/work/check_doc_links.py` | 194 条，**0 断链** |

## 四、回滚

本轮迁移前独立备份：`C:\FinalProjectYeb\_backups\P5F-harness-20261208`（约 91.8 MB，含 `src`、`docs`、`evals`、`delivery`、`scripts`；排除 `node_modules`、`__pycache__`、`.pytest_cache`、`.cache`、`results`、`out`、`.venv`、`.mineru-env`）。备份内含 `.env` 等本机配置，仅作本地回滚，不外发。

上一版 7 层结构的备份仍在：`C:\FinalProjectYeb\_backups\P5F-structure-20261208-1245`（约 0.63 GB）。

## 五、边界与未完成

- **跨层 import 尚未拆开**：`backend/webapp` 仍直接 import `agentflow`、`kgraph`、`llmwiki`、`knowledge`、`guardrails`，`agent/graphs/agentflow/runner.py` 仍 import `webapp.rag`、`webapp.providers`、`webapp.tracer`。本轮完成的是目录层分开，不是 harness 要求的“backend 与 agent 只通过 HTTP 通信”。
- **严格目标树还差一层**：harness 参考树写的是 `agent/src/graphs`、`agent/src/retriever`、`agent/src/harness`，当前落的是 `agent/graphs`、`agent/retriever`、`agent/harness`；`backend` 也没有 `backend/src/api`、`src/core`、`src/db` 的标准分层，当前是 `backend/app`、`backend/webapp` 等按原包迁移。
- **`configs/` 尚未创建**：Skill 目标树要求 `configs/llm.yaml`、`retriever.yaml`、`limits.yaml`、`retry.yaml`，当前仍以 `.env` / 代码默认值 / JSON registry 为主。
- **历史文档未批量改写**：`docs/archive/`、`docs/pr/`、`docs/reports/change-manifest.md` 等历史材料中的 `src/...` 是当时路径，保留原样；当前入口文档与验收文档已同步。
- `frontend/node_modules` 保留（构建依赖，不是交付物）；`backend/celerybeat-schedule` 仍在本机。
