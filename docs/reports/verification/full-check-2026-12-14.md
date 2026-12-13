# 全量检查与小样本抽测（2026-12-14）

> 一句话：三层结构 + 三视图/部门权限这批改动，代码、测试、容器、文档四项全量过了一遍；**681 用例全过、200 条文档链接 0 断链、5 题抽测 5/5**，顺手修掉 4 处「新人照 README 跑不起来」的文档错误。
> 这次不做全量评测：只按 5 题抽测确认真实链路没断，参数扫描仍以 [`../model-eval-qwen4-a3b.md`](../model-eval-qwen4-a3b.md) 为准。

## 一、检查口径

| 类别 | 做法 | 不做什么 |
|---|---|---|
| 结构 | 逐个核对一级目录、`pytest.ini` 的 13 个 `testpaths`、5 套 compose、CI、`.gitignore` 与磁盘是否一致 | 不重排目录、不搬文件 |
| 测试 | 一条命令跑全量单测（`scripts/run_all_tests.ps1`） | 不跑 lint（仓库无 ruff 配置） |
| 服务 | 容器健康 + 8 个 URL 探活 + 镜像新鲜度 | 不做压测（`scripts/loadtest.py` 另开） |
| 效果 | 只抽 5 题走真实 HTTP 链路（检索 → 重排 → 本地 Qwen → 引用） | **不做全量评测/参数扫描** |
| 文档 | 相对链接全量校验 + 死路径扫描 | 不改写 `archive/`、`pr/` 里的历史路径 |

## 二、结构与配置

| 项 | 命令 / 依据 | 结果 |
|---|---|---|
| 三层代码目录 | `frontend/` `backend/` `agent/` | 23 / 338 / 43 个源文件，均在位 |
| 交付与支撑 | `delivery/` `evals/` `docker/` `scripts/` | 72 / 540 / 4 / 27 个文件 |
| 旧目录残留 | `Test-Path src, webapp, showcase, demo, eval, infra, nginx, agentflow, kgraph, parsing, guardrails` | 全部不存在，无半截迁移 |
| 测试配置 | `pytest.ini` 13 个 `testpaths` | 与磁盘一致，收集到 681 条 |
| 编排 | `docker compose -f <f> config -q` × 5 | 5/5 通过；`docker-compose.langfuse.yml` 必须带 `--env-file .env.langfuse`，不带会因变量未定义报错（预期行为，文档已写明） |
| CI | `.github/workflows/ci.yml` | `PYTHONPATH` 与 `pytest.ini` 的 6 个根一致，PG service 单库可跑 |
| 敏感文件 | `git check-ignore` | `.env`、`.env.langfuse`、`runtime/blobs/`、`frontend/dist`、`node_modules/` 均已忽略 |
| 前端构建 | `npm run build`（`tsc --noEmit && vite build`） | 通过，5.73s；`antd` chunk 876KB > 500KB 警告属既有告警 |

### 本轮修掉的 4 处问题

1. **README 的启动命令直接跑不起来**（中英各一处）：写的是 `python -m uvicorn --app-dir src webapp.main:app`，`src` 早在 12-08 重排时就不存在了。实测报 `ModuleNotFoundError: No module named 'guardrails'`——`webapp/main.py` 直接 import 了 `guardrails`（在 `agent/harness/` 下），只加 `--app-dir backend` 不够。已改为显式 `PYTHONPATH` + `uvicorn webapp.main:app`，并给出 Windows / macOS 两种写法，实测 `import` 通过（25 条路由注册）。
2. **测试数字三处不一致**：README 徽章 670、`README.en.md` 徽章 680、分套件表合计 680。实测 681（`backend/webapp` 由 349 涨到 350），三处统一为 681 并重写表格。
3. **CI 注释里的用例数**同步为 681，避免下一个人拿旧数字对不上。
4. **`docs/` 里 858 处 `src/...` 死路径**：`src/backend` → `backend/`、`src/webapp` → `backend/webapp/`、`src/agentflow` → `agent/graphs/agentflow/` 等 16 条映射，改写 49 篇（`archive/`、`pr/`、结构重排验收报告按约定保留历史原貌）。改完复扫，活跃文档里 `src/` 命中 0。

## 三、测试

`pwsh -File scripts/run_all_tests.ps1` → **681 passed / 0 failed，48.48s**（单进程，本机 PG `12505`）。

| 套件 | 通过 |
|---|---:|
| `backend/webapp/tests` | 350 |
| `agent/retriever/kgraph/tests` | 60 |
| `backend/tests` | 38 |
| `agent/graphs/agentflow/tests` | 36 |
| `agent/harness/guardrails/tests` | 34 |
| `backend/parsing/tests` | 32 |
| `agent/retriever/llmwiki/tests` | 25 |
| `agent/retriever/knowledge/tests` | 23 |
| `evals/evalfmt/tests` | 22 |
| `backend/cache/tests` | 19 |
| `evals/evalbench/tests` | 16 |
| `evals/eval/tests` | 14 |
| `delivery/showcase/tests` | 12 |
| **合计** | **681** |

## 四、服务与容器

| 入口 | 状态 |
|---|---|
| `http://127.0.0.1:12305/`（webapp 主站） | 200，76.8 KB |
| `http://127.0.0.1:12705/api-docs` | 200 |
| `http://127.0.0.1:12405/`（解析工作台） | 200，16.0 KB |
| `http://127.0.0.1:12905/`（React 新版控制台） | 200 |
| `http://127.0.0.1:12105/` 与 `/docs`（backend/app API） | 200；`/health/live` → `{"status":"alive"}`，`/health/ready` → postgres ok、redis ok、milvus `degraded: MilvusException`（Milvus 未启，属可选后端缺失） |
| `http://127.0.0.1:12305/kg.html`（三层视图） | 200，46.5 KB |
| `http://127.0.0.1:12305/perm.html`（部门权限） | 200，33.0 KB |

容器：`kb-webapp`、`kb-showcase`、`kb-api` 均 `healthy`，`kb-fe` 运行中；PG/Redis/Neo4j（`p5-kb-infra-*`）均 healthy。

镜像新鲜度：`kb-webapp:dev`、`kb-showcase:dev` 本日构建；`kb-sandbox:dev` 本轮按 `docker/Dockerfile.sandbox` 重建成功（此前镜像还是重排前的，构建路径未复验）；`kb-parse:dev` 为 12-09 构建，晚于重排但本轮未重建。

## 五、小样本抽测（5 题，不做参数扫描）

链路：`POST /api/auth/login` → `POST /api/chat/stream`（SSE），真实走检索 → `bge-reranker-v2-m3` 重排 → 本地 Qwen 生成 → 引用回填。脚本：`scripts/probe_kg_sample.py`。

生效档案：`rp-local-a3b@2026.12.13c`，`top_k=3`、`rerank_depth=12`、上下文 1800/800 字符、`max_tokens=300`、`temperature=0`、`prompt=qa.answer.system.compact@v2`、重排走外部 `BAAI/bge-reranker-v2-m3`。

| # | 形态 | 问题 | 期望文档 | 首字 | 总耗时 | 判定 |
|---|---|---|---:|---:|---:|---|
| 1 | 事实题 | 混凝土供应商评估报告评了哪几家、结论给哪家 | 混凝土供应商评估报告 | 6.58s | 10.83s | PASS（top2 命中） |
| 2 | 规范数值 | GB 50204-2015 受力钢筋保护层允许偏差 | GB 50204 | 5.90s | 11.56s | PASS（top1 命中） |
| 3 | 合同要素 | HD-2024-018 签约金额与工期 | 施工总承包合同 | 6.53s | 14.01s | PASS（top1 命中） |
| 4 | 跨文档 | HD-2024-015 之后签的施工合同编号 | 中标通知书 | 6.44s | 10.64s | PASS（top1 命中 + 补充协议） |
| 5 | 域外拒答 | 公司 2027 年海外并购计划 | —（应拒答） | 9.47s | 13.10s | PASS（拒答，未编造） |

结果：**5/5 通过，中位总耗时 11.56s**，首字 5.9–9.5s，与档案里「3B 激活、6–9 tok/s」的预期一致。

两点观察：

- 第 5 题 sources 里仍返回了 `中小企业知识库项目 · 全景设计…` 这类无关文档，但模型照旧拒答。说明**拒答不依赖召回为空**，兜底在生成侧；同时也暴露库里有测试残留（见第六节）。
- 4 道有效题全部命中期望文档，重排没有把正确答案挤出 top3；这批改动的检索侧没有回归。

复跑：

```bash
python scripts/probe_kg_sample.py --json runtime/work/sample.json
```

## 六、演示数据状态（发现，未处置）

`/api/docs` 共 **196 份**文档，其中 **127 份是测试残留（65%）**：

| 标题 | 份数 | 备注 |
|---|---:|---|
| `batch-a.txt` / `batch-b.txt` / `batch-c.txt` | 各 31 | 分批上传测试反复写入，从未清理 |
| `unsupported.pdf` | 31 | 状态 `error`，失败样本残留 |
| `trace_probe.txt` / `troubleshooting` | 各 1 | 探针与排障样本 |
| `中小企业知识库项目 · 全景设计…md` | 1 | 与建筑工程语料无关，却会被域外问题召回 |

影响：主站文档列表与检索池被这批文件撑满（去重后实际只有 46 个不同标题），`/kg` 三层视图与文件夹树也会把它们画进目录。**属数据变更，本轮只记录不删**；清理入口是 `DELETE /api/docs/{id}`，需要一次批量删除。

**决策（2026-12-14）**：项目当前以演示为主，这批残留**保留原样**，上线前再统一清；本条不作为待办阻塞项，后续复核不必重复确认。

## 七、文档

- 相对链接：**200 条，0 断链**（`runtime/work/check_doc_links.py`）。
- 路径改写：49 篇 / 858 处（见第二节第 4 条）。
- 行尾：60 篇在历史 PowerShell 写入中混进了 CRLF，已按索引状态归一为 LF（另有 7 篇索引本身是 CRLF，保留原样），避免整文件假 diff。
- 索引：`reports/README.md` 补本报告一行；`docs/README.md` 的 `architecture/` 篇数与新增文档同步。

## 八、未做与边界

- **未做全量评测**：按要求只抽 5 题。公开基准、参数扫描、分层多模态评测沿用既有报告，不再复跑。
- **未手工点浏览器**：`kg.html` / `perm.html` / 概念页已在 12-13、12-14 轮做过浏览器验收，本轮只验 HTTP 200 与体积。
- **`kb-parse:dev` 未重建**：镜像 12-09 构建，晚于重排但早于 BOM/XLSX 那批改动，如需演示解析链路建议重建一次。
- **跨层 import 仍是过渡态**：`backend/webapp` 直接 import `agentflow` / `kgraph` / `llmwiki` / `guardrails`，与 harness 要求的「backend 与 agent 只走 HTTP」还有距离。
- **`config/` 是空目录**：harness 目标树的 `configs/llm.yaml`、`retriever.yaml` 仍未落地，参数目前靠档案 + `.env`。
- **存量 CRLF 396 个文件**（多在 `out/`、数据集、`pr/`），本轮只处理被改写的文档，未做全仓归一。

## 九、复跑清单

```powershell
# 全量单测
pwsh -File scripts/run_all_tests.ps1

# 前端构建（tsc + vite）
cd frontend; npm run build

# 编排解析
docker compose -f docker-compose.yml config -q
docker compose -f docker-compose.showcase.yml config -q
docker compose -f docker-compose.infra.yml config -q
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml config -q

# 抽测（5 题，约 1 分钟）
python scripts/probe_kg_sample.py --json runtime/work/sample.json

# 文档链接
python runtime/work/check_doc_links.py
```
