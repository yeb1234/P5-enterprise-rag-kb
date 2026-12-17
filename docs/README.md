# P5 文档索引

<p align="center">
  <a href="../README.md">中文</a> · <a href="../README.en.md">English</a> · <a href="reports/review/architecture-review.md">架构说明</a> · <a href="README.md">文档索引</a>
</p>

> 项目总览看 [`../README.md`](../README.md)；英文总览看 [`../README.en.md`](../README.en.md)。
>
> **2026-12-08 结构重排**：原根目录平铺的 33 篇已按主题归入 9 个子目录，`docs/` 根目录除本文件外无散落文档；
> 全部相对链接已重算。新增文档请按第六节「目录归属规则」放进对应子目录，并在本页补一行。
>
> **2026-12-08 交付结构收敛**：项目根目录按 `yeb-agent-harness` 三层架构重排为 `frontend / backend / agent` 三个一级代码目录，
> 部署物料收进 `docker/`；`evals / docs / delivery / scripts / runtime` 作为支撑目录保留。
> 原 `report/` 整体并入 [`reports/`](reports/)，设计文档中的报告引用已同步为 `docs/reports/...`；本页新增第一节「按商业交付阶段进入」。
>
> 报告类产物（验收、评审、评测、验证、就绪清单、可观测体检）统一在 [`reports/README.md`](reports/README.md)，
> 本页只保留设计、指南与编号系列。
>
> **2026-12-14 路径口径收口**：活跃文档里 858 处 `src/...` 旧路径已按 16 条映射改写为现行位置
> （`src/webapp/` → `backend/webapp/`、`src/agentflow/` → `agent/graphs/agentflow/` 等），
> `archive/`、`pr/`、`reports/verification/structure-reorg-2026-12-08.md` 保留历史原貌不改。
> 复核结论见 [`reports/verification/full-check-2026-12-14.md`](reports/verification/full-check-2026-12-14.md)。
>
> **2026-12-15 换推理引擎后复核**：本地模型从 LM Studio 切到 Strata 桌面端（`local-a3b-strata` 档案），
> 质量仍 18/18；后端 **682 passed / 45.59s**、前端构建通过、5 套 compose OK、6 个入口 200、
> Langfuse v4 自托管栈有真实事件入库。
> 复核记录见 [`reports/verification/full-check-2026-12-15.md`](reports/verification/full-check-2026-12-15.md)，
> 模型容量结论见 [`reports/evaluation/strata-local-model-2026-12-15.md`](reports/evaluation/strata-local-model-2026-12-15.md)。
>
> **2026-12-17 商业交付结构同步**：补齐性能/UI 报告索引、目录篇数口径、断链与
> `reports/performance/`、`reports/ui/` 分节；新增目录审计见
> [`reports/review/docs-and-repo-structure-audit-2026-12-17.md`](reports/review/docs-and-repo-structure-audit-2026-12-17.md)。
>
> **2026-12-15 端到端补验**：MinerU `flash` 档真实解析 6 份 PDF 全部 ready，
> 3 轮独立「上传→解析→问答」6/6 命中原文事实，流式完整性修复后 5/5；
> 期间修掉档位不协商、RFC 2047 文件名、输出闸尾部未下发三个缺陷，全量 **688 passed / 45.76s**。
> 记录见 [`reports/verification/e2e-upload-parse-2026-12-15.md`](reports/verification/e2e-upload-parse-2026-12-15.md)。
>
> **关于历史路径**：`archive/CHANGELOG.md`、`pr/PR-*.md`、`reports/change-manifest.md`、`reports/git-pr-log.md`
> 里出现的 `docs/xxx.md` 是**当时的路径**，未随本次重排改写。其中指向案例集、能力优先级、学习路线的引用，
> 对应文件已迁至 `delivery/career/`（个人材料，不随项目发布），按路径找不到属正常。

## 一、按商业交付阶段进入

| 阶段 | 你要回答的问题 | 文档入口 |
|---|---|---|
| 1. 方案与范围 | 这个系统解决什么、边界在哪、为什么这么设计 | [`architecture/`](architecture/)、[`retrieval/`](retrieval/)、[`parsing/`](parsing/)、[`security/`](security/) |
| 2. 研发与规范 | 代码怎么组织、接口怎么定、改动怎么留痕 | [`conventions/`](conventions/)、[`kb-routes/`](kb-routes/)、[`knowledge/`](knowledge/)、[`content-safety/`](content-safety/)、[`cache-recovery/`](cache-recovery/) |
| 3. 质量与评测 | 效果怎么量、成本怎么算、结论能不能复跑 | [`quality/`](quality/)、[`perf/`](perf/)、[`reports/evaluation/`](reports/evaluation/)、[`reports/verification/`](reports/verification/) |
| 4. 交付与验收 | 演示怎么讲、验收看什么、哪些没做 | [`showcase/`](showcase/)、[`demo/`](demo/)、[`pr/`](pr/)、[`reports/acceptance/`](reports/acceptance/)、[`reports/review/`](reports/review/)、[`reports/assessment/`](reports/assessment/) |
| 5. 上线与运维 | 怎么部署、怎么排障、容量和灾备够不够 | [`runbook/`](runbook/)、[`production/`](production/)、[`reports/observability/`](reports/observability/) |
| 6. 归档与留痕 | 当时为什么这么选、哪些结论已作废 | [`archive/`](archive/) |

## 二、先从你要干什么开始

| 你想…… | 去哪 |
|---|---|
| 把服务跑起来、查端口、排障 | [`runbook/`](runbook/) |
| 搞清权限、上传、队列、工具体系 | [`architecture/`](architecture/) |
| 搞清检索怎么召回、提示词怎么版本化 | [`retrieval/`](retrieval/) |
| 看评测怎么做、成本怎么算 | [`quality/`](quality/) + [`reports/evaluation/`](reports/evaluation/) |
| 看安全边界、PII、RBAC 选型 | [`security/`](security/) |
| 看解析子系统（PDF / OCR / 表格 / MinerU） | [`parsing/`](parsing/) |
| 看上线还差什么 | [`production/`](production/) + [`reports/assessment/`](reports/assessment/) |
| 查历史变更与已被替代的方案 | [`archive/`](archive/) |
| 看 PR、能力演示、演示物料 | [`pr/`](pr/)、[`showcase/`](showcase/)、[`demo/`](demo/) |

## 三、目录总览（18 个主题/专题目录，共 83 篇；另有 `reports/` 35 篇）

| 目录 | 篇数 | 解决什么问题 |
|---|---|---|
| [`runbook/`](runbook/) | 4 | 起服务、端口矩阵、部署上线、运维边界、26 个坑的排障记录 |
| [`conventions/`](conventions/) | 2 | YEBSPEC Harness 规约、Git 分支与提交规范 |
| [`architecture/`](architecture/) | 11 | 权限模型、分片上传、队列选型、工具层、编排扩展点、组织模型改造、知识资产三层视图、部门权限落地、检索档案与参数版本 |
| [`retrieval/`](retrieval/) | 5 | 三路取证、向量后端适配、配置与提示词、多轮指代、只读 MCP 网关 |
| [`quality/`](quality/) | 3 | 评估方案、成本指标口径、工业语料基准 |
| [`security/`](security/) | 3 | 沙箱与资源闸、LLM 安全前中后置、RBAC 选型否决理由 |
| [`parsing/`](parsing/) | 10 | 解析子系统七篇 + 文档结构化流水线 + 本地 MinerU + 四路收敛 |
| [`production/`](production/) | 12 | 迁移、压测、限流、监控、灾备、合规、可观测、提示词缓存、上线差距 |
| [`archive/`](archive/) | 3 | 变更日志、下一版本方案、插件选型（历史决策留痕） |
| [`kb-routes/`](kb-routes/) | 4 | 三路取证的设计、任务落库、命名空间隔离、MCP 端点 |
| [`knowledge/`](knowledge/) | 3 | 入库新鲜度与事实冲突检测：调研、候选、设计 |
| [`content-safety/`](content-safety/) | 3 | PII 防护：调研、设计、运行时实测 |
| [`cache-recovery/`](cache-recovery/) | 2 | 通用缓存层与重启恢复 |
| [`shared-infra/`](shared-infra/) | 1 | 接入共享基础设施的设计与边界 |
| [`perf/`](perf/) | 1 | 链路耗时与容量实测（附原始 JSON） |
| [`showcase/`](showcase/) | 4 | 解析工作台 Phase 1–3 的范围、架构、spec、验收（另有两份云厂商指导页） |
| [`demo/`](demo/) | 5 | 演示物料包：演示文档、话术、工具、自测 |
| [`pr/`](pr/) | 7 | 6 个 PR 的说明与索引 |
| [`assets/`](assets/) | — | README 引用的架构图、截图、示例 PDF |

## 四、建议阅读顺序

1. [`../README.md`](../README.md) — 项目定位、能力边界、运行方式与已知限制。
2. [`reports/review/architecture-review.md`](reports/review/architecture-review.md) — 当前架构边界、三套运行时和多用户多部门口径。
3. [`runbook/port-matrix.md`](runbook/port-matrix.md) → [`runbook/deployment-guide.md`](runbook/deployment-guide.md) — 先能跑起来。
4. [`architecture/permission-model.md`](architecture/permission-model.md) — 一切检索的前置条件。
5. [`kb-routes/01-design.md`](kb-routes/01-design.md) — 三路取证怎么合。
6. [`reports/acceptance/acceptance-report.md`](reports/acceptance/acceptance-report.md) — 验收范围与未完成项。
7. 之后按主题进入对应目录。

---

## 五、分目录清单

### `runbook/` · 运行手册（4）

| 文档 | 内容 |
|---|---|
| [`port-matrix.md`](runbook/port-matrix.md) | P5 端口矩阵（宿主统一 1XX05）：哪个服务开哪个口、容器内口不动 |
| [`deployment-guide.md`](runbook/deployment-guide.md) | 部署与上线指引：开发骨架 / 演示切片、不可逆操作清单 |
| [`operations.md`](runbook/operations.md) | 运维、安全与高可用：设计与边界（哪些只有方案没有实测） |
| [`troubleshooting.md`](runbook/troubleshooting.md) | 调试记录：埋点接了却看不见、端口错配、限流写脏数据、缓存命中恒零等 26 个坑 |

### `conventions/` · 开发规范（2）

| 文档 | 内容 |
|---|---|
| [`HARNESS.md`](conventions/HARNESS.md) | YEBSPEC 通用 Harness 开发规约（规则只增不改编号） |
| [`git-conventions.md`](conventions/git-conventions.md) | 分支、提交信息与版本管理规范 |

### `architecture/` · 架构与核心机制（11）

| 文档 | 内容 |
|---|---|
| [`permission-model.md`](architecture/permission-model.md) | 权限模型：部门、角色、显式授权、逐段落预留 |
| [`department-permission.md`](architecture/department-permission.md) | 部门权限：谁能看见什么（`backend/webapp/perm/` 判定表与 SQL 投影） |
| [`async-upload.md`](architecture/async-upload.md) | 大文件与多文档批量上传：异步处理、进度反馈、断点续传 |
| [`celery-queue.md`](architecture/celery-queue.md) | 解析队列换 Celery + Redis：三种后端、ZSET 状态、幂等锁、重试边界 |
| [`queue-observability.md`](architecture/queue-observability.md) | 全局队列可观测性与权限边界 |
| [`multi-user-hardening.md`](architecture/multi-user-hardening.md) | 多用户加固与网关限流的四层分工 |
| [`org-model-change-plan.md`](architecture/org-model-change-plan.md) | 多租户 → 多用户多部门的改造方案与未来路线 |
| [`tool-layer.md`](architecture/tool-layer.md) | 业务工具层：注册表四声明、7 个工具、调用审计与成功率/P95 |
| [`agent-extension.md`](architecture/agent-extension.md) | Agent 内部编排扩展点 |
| [`kg-three-layers.md`](architecture/kg-three-layers.md) | 知识资产三层视图：Ontology / Wiki / Graph 的定义、生成与更新口径 |
| [`model-profiles.md`](architecture/model-profiles.md) | 模型分档与检索策略：云端 / 本地档案的参数与提示词版本 |
| [`shared-infra/01-design.md`](shared-infra/01-design.md) | 接入共享基础设施的设计与边界（归 `shared-infra/`） |

### `retrieval/` · 检索、知识与接口（5 + 专题 7）

| 文档 | 内容 |
|---|---|
| [`kb-routes/01-design.md`](kb-routes/01-design.md) | 向量 / 图谱 / LLM Wiki 三路取证总设计 |
| [`kb-routes/03-jobs-and-incremental.md`](kb-routes/03-jobs-and-incremental.md) | 后台任务落库与按变化文档增量重建 |
| [`kb-routes/04-namespace-isolation.md`](kb-routes/04-namespace-isolation.md) | 图谱检索跨项目隔离：属性命名空间 + 查询层强制 |
| [`kb-routes/05-mcp-integration.md`](kb-routes/05-mcp-integration.md) | 三路取证的 MCP 风格工具端点与传输边界 |
| [`vector-backend.md`](retrieval/vector-backend.md) | 向量后端适配层：pgvector / python / Milvus 三实现、三级降级留痕 |
| [`settings-and-prompts.md`](retrieval/settings-and-prompts.md) | 配置与提示词：23 个参数、13 段提示词的版本化与回滚 |
| [`llm-channel-deepseek.md`](retrieval/llm-channel-deepseek.md) | LLM 渠道收敛到 DeepSeek 官方：flash 有视觉、thinking 必须显式关 |
| [`conversational-context.md`](retrieval/conversational-context.md) | 多轮上下文与指代消解：「那个鼠标」badcase 的两层修复 |
| [`mcp.md`](retrieval/mcp.md) | 只读 Knowledge MCP 网关（JSON-RPC 2.0） |
| [`knowledge/01-research.md`](knowledge/01-research.md) | 入库新鲜度与事实冲突检测调研 |
| [`knowledge/02-candidates.md`](knowledge/02-candidates.md) | 候选企业 RAG 能力清单 |
| [`knowledge/04-design.md`](knowledge/04-design.md) | 新鲜度、有效期与冲突裁决设计 |

### `quality/` · 评测、成本与基准（3 + perf）

| 文档 | 内容 |
|---|---|
| [`evaluation-plan.md`](quality/evaluation-plan.md) | 评估与测试方案 |
| [`cost-metrics-spec.md`](quality/cost-metrics-spec.md) | 成本指标定义与部门维度数据模型 |
| [`industrial-instruction-benchmark.md`](quality/industrial-instruction-benchmark.md) | 工业语料基准（Panasonic 906 份）：五组对照与收敛（**注意文内 11-30 作废声明**） |
| [`perf/latency-report.md`](perf/latency-report.md) | 链路耗时与容量：分段耗时、并发曲线、worker 拐点 |

### `security/` · 安全与授权决策（3 + 专题 3）

| 文档 | 内容 |
|---|---|
| [`security-hardening.md`](security/security-hardening.md) | 代码执行沙盒四道隔离、容器资源闸、Agent 步数闸、密钥最小权限 |
| [`llm-safety-positions.md`](security/llm-safety-positions.md) | 安全前中后置与低思考快速档的技术口径 |
| [`rbac-decision.md`](security/rbac-decision.md) | RBAC 选型：Casbin / OPA / OpenFGA 为什么不装，接缝在哪 |
| [`content-safety/01-research.md`](content-safety/01-research.md) | PII 检测与脱敏调研 |
| [`content-safety/02-design.md`](content-safety/02-design.md) | 内容安全 PII 防护实现对照 |
| [`content-safety/03-runtime-verification.md`](content-safety/03-runtime-verification.md) | PII 防护运行时实测：九类样本、四出口证据、六个边界 |

### `parsing/` · 解析子系统（10）

| 文档 | 内容 |
|---|---|
| [`parsing/01-overview.md`](parsing/01-overview.md) | 解析子系统架构总览与评审讲法 |
| [`parsing/02-pdf-text-layer-and-ocr.md`](parsing/02-pdf-text-layer-and-ocr.md) | PDF 文本层、扫描件与 OCR 的判定和落点 |
| [`parsing/03-table-structure-semantics.md`](parsing/03-table-structure-semantics.md) | 表格结构语义：RAG 最容易坏在表格上 |
| [`parsing/04-image-and-multimodal.md`](parsing/04-image-and-multimodal.md) | 图片型文档与多模态兜底的边界 |
| [`parsing/05-escalation-and-budget.md`](parsing/05-escalation-and-budget.md) | 质量门禁、确定性升级与预算熔断 |
| [`parsing/06-department-queue.md`](parsing/06-department-queue.md) | 多文件 / 大文件异步链路与多部门队列口径 |
| [`parsing/07-api-contracts.md`](parsing/07-api-contracts.md) | 外部服务契约、实测记录与待补清单 |
| [`docai-pipeline.md`](parsing/docai-pipeline.md) | 文档结构化四段流水线：版面 / 识别 / 结构 / 语义 |
| [`mineru-local.md`](parsing/mineru-local.md) | 本地 MinerU：3070 Ti 三档实测、常驻服务必要性、降级链 |
| [`parse-lane-convergence.md`](parsing/parse-lane-convergence.md) | 解析链路四路收敛（松下语料） |

### `production/` · 生产化（12）

| 文档 | 内容 |
|---|---|
| [`production/00-overview.md`](production/00-overview.md) | 从演示到上线的六件事与顺序 |
| [`production/01-data-migration.md`](production/01-data-migration.md) | 从 SQLite 演示库到 PostgreSQL + Milvus 的数据迁移 |
| [`production/02-load-testing.md`](production/02-load-testing.md) | 压测与容量计划 |
| [`production/03-ratelimit-and-metrics.md`](production/03-ratelimit-and-metrics.md) | 多副本限流与可观测指标 |
| [`production/04-monitoring.md`](production/04-monitoring.md) | 监控与告警 |
| [`production/05-backup-dr.md`](production/05-backup-dr.md) | 备份与灾备：概念到演练 |
| [`production/06-compliance.md`](production/06-compliance.md) | 备案、证书、等保三件事 |
| [`production/07-remaining-work.md`](production/07-remaining-work.md) | 剩余工作清单：哪些真没做（**以文内 11-30 复核块为准**） |
| [`production/08-vector-store-decision.md`](production/08-vector-store-decision.md) | 向量存储选型：pgvector 还是 Milvus |
| [`production/09-go-live-gaps.md`](production/09-go-live-gaps.md) | 上线差距清单：G1–G16 每项怎么改、怎么验收 |
| [`observability-langfuse.md`](production/observability-langfuse.md) | Langfuse 自托管：部署、埋点覆盖、token 与成本口径、v3 → v4 迁移 |
| [`prompt-caching.md`](production/prompt-caching.md) | 提示词缓存：四组对照定机制、三个根因、0 → 99.3% 实测 |

### `archive/` · 历史与决策留痕（3 + 专题 2）

| 文档 | 内容 |
|---|---|
| [`CHANGELOG.md`](archive/CHANGELOG.md) | 项目整体改进日志与版本坐标（历史路径按当时记录，未随本次重排改写） |
| [`next-version-messaging-and-plugins.md`](archive/next-version-messaging-and-plugins.md) | 下一版本消息层职责重划与插件清单 |
| [`plugin-selection.md`](archive/plugin-selection.md) | 插件三维度选型与高频场景考察 |
| [`cache-recovery/01-research.md`](cache-recovery/01-research.md) | 缓存设计与重启状态稳定性调研 |
| [`cache-recovery/02-design.md`](cache-recovery/02-design.md) | 通用缓存层与重启恢复设计 |

### `showcase/` · 解析工作台（4）

| 文档 | 内容 |
|---|---|
| [`showcase/01-scope.md`](showcase/01-scope.md) | Phase 1 需求范围与演示剧本 |
| [`showcase/02-architecture.md`](showcase/02-architecture.md) | 解析工作台架构与选型 |
| [`showcase/03-phase2-spec.md`](showcase/03-phase2-spec.md) | Phase 2 实现 spec（综合与裁决） |
| [`showcase/04-acceptance.md`](showcase/04-acceptance.md) | Phase 3 独立验收报告 |

### `demo/` · 演示物料（5）

| 文档 | 内容 |
|---|---|
| [`demo/README.md`](demo/README.md) | 演示物料包总索引 |
| [`demo/01-demo-guide.md`](demo/01-demo-guide.md) | 演示文档 |
| [`demo/02-demo-talktrack.md`](demo/02-demo-talktrack.md) | 测试话术 |
| [`demo/03-demo-tools.md`](demo/03-demo-tools.md) | 配套工具 |
| [`demo/04-selftest-and-alignment.md`](demo/04-selftest-and-alignment.md) | 自测结果与对齐说明 |

### `pr/` · PR 记录（7）

| 文档 | 内容 |
|---|---|
| [`pr/README.md`](pr/README.md) | PR 索引（本地 origin：`.data/remote.git`） |
| [`pr/PR-1.md`](pr/PR-1.md) | 修 P0 密钥漏检与 QA 缺陷，补演进页与容器化 |
| [`pr/PR-2.md`](pr/PR-2.md) | 完整功能首页、解析工作台互链、webapp 镜像与一键启动 |
| [`pr/PR-3.md`](pr/PR-3.md) | 全局队列可观测性与权限边界 |
| [`pr/PR-4.md`](pr/PR-4.md) | 任务中心按用户/部门积压聚合 |
| [`pr/PR-5.md`](pr/PR-5.md) | 多用户网关加固五项 + 腾讯云指导页 |
| [`pr/PR-6.md`](pr/PR-6.md) | 14 个真实缺陷案例集 + 图文教学页 |

---

## 六、目录归属规则（新增文档时照这个放）

| 如果这篇文档主要讲…… | 放这里 |
|---|---|
| 怎么起、怎么部署、怎么排障 | `runbook/` |
| 代码怎么写、分支怎么开 | `conventions/` |
| 一个机制的内部设计与边界（权限 / 上传 / 队列 / 工具 / 编排） | `architecture/` |
| 检索、召回、提示词、模型接入、对外接口 | `retrieval/` |
| 评测怎么做、成本怎么算、基准跑成什么样 | `quality/`（实测报告放 `reports/`） |
| 安全策略、沙箱、选型否决理由 | `security/` |
| 文档怎么解析出来 | `parsing/` |
| 上线、运维、监控、容量 | `production/` |
| 已被替代的方案、变更日志、历史决策 | `archive/` |

**三个不做**：不在 `docs/` 根目录新建散落文件；不把实测报告放进 `docs/`（进 `reports/`）；不在 `archive/` 里改历史结论（要改就在文首加「已于某日复核」）。
