# P5F 报告库

> 本目录是项目所有**结论型产物**的唯一入口：验收、评审、评测、验证、就绪评估、变更清单、PR 记录、可观测体检。
> 设计、指南、规范、编号系列仍留在 [`../README.md`](../README.md)，两边不重复维护。

## 目录约定

- **报告 = 某个时点的实测结论**：带日期、数据、可复跑命令、明确边界。写完不再追加，后续变化另起一份。
- 命名：`<主题>-<YYYY-MM-DD>.md`；不带日期的（如 `evaluation-report.md`）是早期批量产物，保留原名。
- 分目录：`acceptance/` 验收 · `review/` 评审 · `evaluation/` 评测 · `verification/` 实测验证 · `assessment/` 就绪与能力评估 · `observability/` 可观测体检 · `performance/` 性能审计 · `ui/` 界面与交互验收。
- 新增报告后，顺手在本页加一行，别让索引落后于文件。

## 一、验收

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`acceptance/acceptance-report.md`](acceptance/acceptance-report.md) | 2026-11 | 最终全面测试与功能验收：覆盖范围、用例结果与未完成项；定位是"可运行骨架 + 演示切片"，不是上线交付版 |

## 二、评审

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`review/architecture-review.md`](review/architecture-review.md) | 2026-11 | 架构复核：三套运行时的边界、多用户多部门口径，严格区分已实现/只设计/未做 |
| [`review/frontend-audit.md`](review/frontend-audit.md) | 2026-11-14 | 两套前端（零构建静态切片 + React 骨架）全面检查，只出问题清单，未改源码 |
| [`review/rate-limit-and-security-review.md`](review/rate-limit-and-security-review.md) | 2026-11 | 限流设计与多部门权限安全复核；配额数值是演示默认值，不是压测结论 |
| [`review/retrieval-param-review-2026-11-27.md`](review/retrieval-param-review-2026-11-27.md) | 2026-11-27 | 检索链路复核：482 项测试、3k/12k 双池、公开基准复跑 |
| [`review/security-check-2026-11-30.md`](review/security-check-2026-11-30.md) | 2026-11-30 | 安全复核记录：权限、密钥、上传与工具边界的检查清单 |
| [`review/docs-and-repo-structure-audit-2026-12-17.md`](review/docs-and-repo-structure-audit-2026-12-17.md) | 2026-12-17 | 文档与目录结构商业交付审计：P0 构建上下文/CI 依赖/配置样例/版本口径，P1 索引、遗留物与评测大文件 |

## 三、评测

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`evaluation/evaluation-report.md`](evaluation/evaluation-report.md) | 2026-11-11 | 三个组件全换真实外部模型后，检索质量、流式问答、溯源与降级链路实测通过 |
| [`evaluation/cmedqa-retrieval-evaluation.md`](evaluation/cmedqa-retrieval-evaluation.md) | 2026-11-18 | C-MTEB 公开集让检索差异从"看不出"变成"看得出"，并量出延迟随池线性增长、rerank 深度被 top_k 绑死两个短板 |
| [`evaluation/cmrc-chain-evaluation.md`](evaluation/cmrc-chain-evaluation.md) | 2026-11-18 | CMRC2018 端到端（上传→入库→检索→生成）链路评估，848 篇 / 40 题 / seed=42 |
| [`evaluation/retrieval-param-convergence.md`](evaluation/retrieval-param-convergence.md) | 2026-11-18 | 检索参数收敛与链路性能改造：top_k、rerank 阈值、池规模三者的实测拐点 |
| [`evaluation/model-recall-convergence.md`](evaluation/model-recall-convergence.md) | 2026-11 | 型号召回：PDF 文本层与 MinerU 各赢一半，谁都不能单独用；文本层会丢表格结构，MinerU 会吞占位符 |
| [`evaluation/image-retrieval-baseline.md`](evaluation/image-retrieval-baseline.md) | 2026-11 | 9,143 张图从"被正则删掉"到"能读图答"，含双模型交叉造题与题目设计缺陷 |
| [`evaluation/multimodal-retrieval-strata.md`](evaluation/multimodal-retrieval-strata.md) | 2026-11-30 | 文字/表格/图片/高难四层各自的检索与答题准确率；含 1,000 题向量与重排 A/B 的最新校正基线 |
| [`evaluation/bom-recognition-2026-12-10.md`](evaluation/bom-recognition-2026-12-10.md) | 2026-12-10 | BOM 领域识别：7/7 正例、1/1 负例拒绝、3 次运行 8/8 指纹一致；CSV/Markdown/对齐文本/XLSX 全接入 |
| [`model-eval-qwen4-a3b.md`](model-eval-qwen4-a3b.md) | 2026-12-13 | 本地 Qwen4-35B-A3B 收敛到 3 条 / 1800-800 / 300 token / 温度 0，18 题全过；顺带修掉「多路命中挤掉向量第 1 名」的融合排序 bug |
| [`evaluation/strata-local-model-2026-12-15.md`](evaluation/strata-local-model-2026-12-15.md) | 2026-12-15 | 换 Strata 引擎后质量仍 18/18、解码 13 tok/s；但并发是排队：首字 3.4s→39.2s（8 并发），吞吐仅 1.7×，瓶颈是 8G 显卡（显存 7.7G） |
| [`evaluation/p5-strata-siliconflow-combo-2026-12-17.md`](evaluation/p5-strata-siliconflow-combo-2026-12-17.md) | 2026-12-17 | P5 + 本地 Strata LLM + 硅基流动向量/重排组合评测：准确率、延迟、退避与本地 128K 分段参数收敛 |

## 四、实测验证

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`verification/retrieval-routes-verification.md`](verification/retrieval-routes-verification.md) | 2026-11 | 5 份自造制造业语料走完上传→建图→建 Wiki→四路，vector 6/6、graph 3/6、wiki 3/6、fusion 5/6；两条弱路是可解释边界 |
| [`verification/structure-reorg-2026-12-08.md`](verification/structure-reorg-2026-12-08.md) | 2026-12-08 | 根目录 31 → 7 个交付层；670 passed、三套 compose 可解析、四个镜像构建成功、12305/12705/12405 均 200、文档 194 条相对链接 0 断链 |
| [`verification/full-check-2026-12-14.md`](verification/full-check-2026-12-14.md) | 2026-12-14 | 三层结构与三视图合入后全量复核：681 passed / 48.5s、5 套 compose 通过、8 个入口 200、5 题抽测 5/5、200 条链接 0 断链；修掉 README 启动命令失效等 4 处文档错误，并记下 196 份文档里 127 份是测试残留 |
| [`verification/full-check-2026-12-15.md`](verification/full-check-2026-12-15.md) | 2026-12-15 | 换 Strata 引擎后全量复核：682 passed / 45.59s、前端构建通过、5 套 compose OK、6 个入口 200、Langfuse v4 有真实事件；修掉「worker 抢走 12305/12705」的端口错乱，并记下 MinerU 未起导致解析链路不可用 |
| [`verification/e2e-upload-parse-2026-12-15.md`](verification/e2e-upload-parse-2026-12-15.md) | 2026-12-15 | 上传→解析→问答端到端：MinerU flash 档 6 份全部 ready、3 轮独立上传问答 6/6、流式完整性修复后 5/5；修掉档位不协商、RFC 2047 文件名、输出闸尾部未下发三个缺陷，688 passed |

## 五、就绪与能力评估

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`assessment/enterprise-readiness.md`](assessment/enterprise-readiness.md) | 2026-11-12 | 企业级就绪改造清单：模块化、限流/权限/成本规则、验收标准；标注为演示级的不对外称已实现 |
| [`assessment/kb-capability-checklist.md`](assessment/kb-capability-checklist.md) | 2026-11-12 | 企业知识库/RAG 能力清单与差距对照（2025–2026 公开资料调研） |
| [`assessment/local-checklist.md`](assessment/local-checklist.md) | 2026-11 | 本机约 5 分钟自测清单，照着走就能确认"能不能演示" |

## 六、可观测

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`observability/langfuse-health-and-coverage-2026-11-30.md`](observability/langfuse-health-and-coverage-2026-11-30.md) | 2026-11-30 | Langfuse 没停：无模型探针 12 秒内落库并可被 v4 API 读回；"停更"是 v4 表口径 + 无业务流量造成的误判。核心链路有样本，内部粒度仍未覆盖 |

## 七、性能

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`performance/2026-12-17-p5-performance-audit.md`](performance/2026-12-17-p5-performance-audit.md) | 2026-12-17 | P5F 前后端与 Agent 全量性能审计及修复：SSE、检索并行/缓存、入库向量预计算、队列批写、前端首屏与 AgentFlow 补测；含真实链路数据与遗留项 |

> 早期链路耗时基线仍在 [`../perf/latency-report.md`](../perf/latency-report.md)（被评测脚本读取，不移动）。

## 八、UI / 交互验收

| 报告 | 日期 | 一句话结论 |
|---|---|---|
| [`ui/UI-SPEC.md`](ui/UI-SPEC.md) | 2026-12-14 | 界面设计规范与组件基线 |
| [`ui/UI-UPGRADE-REPORT.md`](ui/UI-UPGRADE-REPORT.md) | 2026-12-14 | 界面升级范围、验收截图索引与问题闭环 |
| [`ui/mock-refresh-2026-12-15.md`](ui/mock-refresh-2026-12-15.md) | 2026-12-15 | 静态 Mock 刷新与离线演示边界说明 |
| [`ui/viewas-three-tier-2026-12-15.md`](ui/viewas-three-tier-2026-12-15.md) | 2026-12-15 | 管理员 / IT / 员工三级视角切换的验收记录 |

> 截图证据保留在 `ui/` 对应迭代目录，PNG 不入库；正文与指标 JSON 入库。

## 九、变更与记录

| 报告 | 内容 |
|---|---|
| [`change-manifest.md`](change-manifest.md) | 模块化改动清单总纲：涉及文件路径与改动范围逐条对应 |
| [`git-pr-log.md`](git-pr-log.md) | 分支与模拟 PR 记录，以及为什么不改写历史 |

## 十、系列内报告（仍留在 `docs/`）

这些是编号系列的一章，或被代码当语料读取，**不搬**，只在这里登记：

| 文档 | 位置 | 为什么不搬 |
|---|---|---|
| 解析工作台 Phase 3 独立验收 | [`../showcase/04-acceptance.md`](../showcase/04-acceptance.md) | `showcase/01–04` 是一条完整叙事，拆章会断链 |
| PII 防护运行时实测 | [`../content-safety/03-runtime-verification.md`](../content-safety/03-runtime-verification.md) | 同上，且被 `webapp/observability.py` 引用 |
| 剩余工作清单 | [`../production/07-remaining-work.md`](../production/07-remaining-work.md) | 生产化编号系列的一章 |
| 链路耗时与容量 | [`../perf/latency-report.md`](../perf/latency-report.md) | `eval/benchmarks/failuresensor_iq/run_fsiq.py` 把它**当基准语料读入**，移动会改变基准口径 |
| 工业语料基准 | [`../quality/industrial-instruction-benchmark.md`](../quality/industrial-instruction-benchmark.md) | 同上，被 `run_fsiq.py` 读取 |
| Langfuse 部署与迁移 | [`../production/observability-langfuse.md`](../production/observability-langfuse.md) | 是"怎么搭、怎么迁"的活文档，不是一次性结论；体检结论见上面的 observability 报告 |
| 队列可观测性 | [`../architecture/queue-observability.md`](../architecture/queue-observability.md) | 设计文档，被 PR-3/PR-4 引用 |

## 十一、判定口径

报告里凡写"通过"，至少满足：**真实请求走通了、数据能在库里查到、结论有可复跑命令**。
反例（本次体检里明确排除的三种）：容器在线、`auth_check()` 返回 True、`flush()` 无异常 ——
这三项都只证明"进程与凭证没问题"，不证明"链路产出正确数据"。
