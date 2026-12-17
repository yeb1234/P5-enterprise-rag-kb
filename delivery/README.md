# 交付包索引

本目录只放**能拿给对方看、能按步骤复跑**的交付物料；设计文档在 `docs/`，运行代码按三层放在 `frontend/` / `backend/` / `agent/`，部署物料在 `docker/`，评测在 `evals/`。

## 一、交付子包与归档

| 子包 | 用途 | 入口 |
|---|---|---|
| `showcase/` | 解析工作台：左侧解析、右侧入库 JSON、参数可调、LLM 路由快照 | `showcase/README.md`；页面 `http://127.0.0.1:12405/` |
| `demo/` | 冻结演示场景：9 步台本、逐用例查看器、两端对齐自测 | `demo/README.md`；`python delivery/demo/demo_runner.py` |
| `career/` | 个人面试材料与历史 mock 归档，**不随项目发布**，已被 `.gitignore` 排除 | 仅本机使用 |

`showcase.html` 是主站到解析工作台的跳转页，不是独立交付物。

## 二、验收前按顺序跑

```powershell
# 1. 结构可构建：五套 compose 配置必须能解析（只读样例 env，不依赖本机真实密钥）
docker compose --env-file .env.example -f docker-compose.showcase.yml config -q
docker compose --env-file .env.example -f docker-compose.yml config -q
docker compose --env-file .env.example -f docker-compose.dual.yml config -q
docker compose --env-file .env.example -f docker-compose.infra.yml config -q
docker compose --env-file .env.langfuse.example -f docker-compose.langfuse.yml config -q

# 2. 全量测试（需要本机 PostgreSQL 与 Python 3.11 测试环境；依赖见根 requirements.txt）
powershell -ExecutionPolicy Bypass -File scripts/run_all_tests.ps1

# 3. 演示物料自测：文档、话术、工具、演示侧/验证侧逐字段对齐
.\.venv\Scripts\python.exe delivery\demo\selftest.py

# 4. 重建并启动两个演示页（Git Bash）
./run-demo.sh
```

预期结果：`702 passed / 5 skipped / 0 failed`（2026-12-17 实测）；演示自测 `16/16`；`12305`、`12705`、`12405` 均返回 HTTP 200。文档链接与索引额外用 `python scripts/check_docs.py` 检查。

## 三、给评审看的证据

| 问题 | 看哪里 |
|---|---|
| 架构边界、已实现/只设计/未做 | `docs/reports/review/architecture-review.md` |
| 验收范围与未完成项 | `docs/reports/acceptance/acceptance-report.md` |
| 企业级就绪差距 | `docs/reports/assessment/enterprise-readiness.md` |
| 检索与多模态评测 | `docs/reports/evaluation/` |
| 演示物料与话术 | `docs/demo/README.md` |
| 解析工作台范围与验收 | `docs/showcase/01-scope.md`、`docs/showcase/04-acceptance.md` |

## 四、不要外发的内容

真实的 `.env`、`.env.langfuse`（含密钥/口令）以及 `delivery/career/`、`runtime/`、`docs/reports/ui/` 下本机截图、`.data/`、`.venv/`、`.mineru-env/`、迁移备份 `_backups/` 均为本机配置、个人材料或运行产物，不属于交付包；仓库内 `.env.example` 与 `.env.langfuse.example` 是脱敏占位样例，可随项目分发。
