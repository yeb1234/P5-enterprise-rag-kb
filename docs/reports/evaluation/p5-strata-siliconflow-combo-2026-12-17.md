# P5 全链路评测：本地 Strata LLM + 硅基流动 BGE-M3 / Reranker（2026-12-17）

> 一句话：**RX 7800 XT 上的本地 `qwen4-35b-a3b-compact` 比 12-15 基线快约 2–4 倍
> （首字中位 1.78s、总耗时中位 3.48s、8 并发首字 p50 9.56s），单测与退避移植全部通过；
> 自动判分 12/13 可答 + 2/3 拒答 + 2/2 陷阱不是模型退化，而是库里新增了 7 份重复的
> `ka75-*.pdf` 测试样本，把 q07 的标准文档挤出 top3、并把 u01 从"不可答"变成了"可答"。
> 本地参数六档复测后维持现行档 `3 条 / 1800·800 字符 / 300 token`。**

---

## 一、测试对象与环境

| 项 | 取值 |
|---|---|
| 日期 | 2026-12-17 |
| 显卡 | AMD Radeon RX 7800 XT 16GB，驱动 `32.0.32029.2010`（上一轮为 RTX 3070 Ti 8GB） |
| 本地 LLM | Strata 桌面端，模型 `qwen4-35b-a3b-compact`，`context_length=131072`（128K） |
| LLM 接入 | `127.0.0.1:18500` → 宿主中继 `:18510` → 容器 `host.docker.internal:18510/v1` |
| 向量 | 硅基流动 `BAAI/bge-m3`（1024 维），经宿主中继 `:18080`，库内 264 段全部有 `external:BAAI/bge-m3` 向量 |
| 重排 | 硅基流动 `BAAI/bge-reranker-v2-m3`，同一中继 `:18080` |
| 应用 | `kb-webapp`（uvicorn 2 workers，宿主 `12305` / `12705`），`kb-worker` 健康 |
| 数据库 | 204 个文档、264 个分块；其中 `ka75-*` 有 7 份文档、4 个不同文件名（重复上传的测试样本） |
| 生效档案 | `local-a3b-strata` / `rp-local-a3b-strata@2026.12.15`：`top_k=3`、`rerank_depth=12`、上下文 1800/800 字符、`max_tokens=300`、温度 0、compact 提示词、`reasoning_effort=none`、重排 external |
| 外部对照档 | `cloud-flash`（DeepSeek V4.1-Flash）：`top_k=5`、`rerank_depth=20`、上下文 3000/1200 字符、`max_tokens=1200`、温度 0.3、rewrite on、graph_hops=2——本轮**未改动**，与本地档完全隔离 |

---

## 二、本次改动与测试方法

### 2.1 从 P2 移植向量 / 重排限流退避

- 新增 `backend/webapp/upstream_rate_limit.py`：只依赖标准库，提供 RPM/TPM 双 60 秒滑动窗口、
  线程共享冷却、`Retry-After` 解析（支持头/JSON/毫秒/中文"等待 N 秒"）、指数退避加抖动。
- `backend/webapp/providers.py`：embedding 与 rerank 请求前先过限速窗口；408/409/425/429/5xx
  与网络异常按退避重试；429 区分 `quota`（立即失败不烧时间）与 `rate`（冷却后重试）；
  400/401/403 立即失败。rerank 只在请求形状不匹配时回落 TEI，429/配额/网络失败不二次打上游；
  重排文档截到 1200 字符，最终失败返回 `None` 由检索链路优雅降级。
- 默认值对齐 P2：embedding `RPM=300 / TPM=150000 / retries=5 / 1s→30s`；
  rerank `RPM=300 / TPM=100000 / retries=4 / 1s→20s`；超时 120s / 30s；
 回环与 `local:` 端点关闭限速窗口（仅保留重试）。
- `.env.example` 已补齐 `EMBEDDING_*` / `RERANK_*` 与 `LOCAL_LLM_CONTEXT_TOKENS=131072` 说明。

### 2.2 本地 LLM 128K 分段与两套独立参数

- 两套档案由 `settings.profile_key` / `effective_profile` 自动选择：本地模型走
  `local-a3b-strata`，DeepSeek 走 `cloud-flash`，参数互不共用，有单测钉住。
- 本地生成前由 `fit_context` 做字符级分段：每条参考 ≤ 800 字符、总量 ≤ 1800 字符；
  本轮 18 题实际送入参考字数中位 1014、最大 1799，`prompt_tokens` 中位 1025、最大 1661。
- 新增 token 级保险 `OpenAILikeLLMProvider._guard_context_limit`：默认
  `LOCAL_LLM_CONTEXT_TOKENS=131072`，预算为 `窗口 - max_tokens - 256`；万一异常超长输入，
  只从尾部丢参考块，保留 system 与用户问题。外部 DeepSeek 不套这层本地限制。

### 2.3 测试口径

1. **单测**：新增 15 条退避单测 + 4 条本地档案/128K 保险丝单测，跑全量 `backend/webapp/tests`。
2. **检索消融**：18 题 × 4 配置（全路由/纯向量 × 重排开/关），每配置前清空 query embedding
   缓存，保证延迟可公平对比；`top_k=3`、重排深度 12。
3. **端到端质量**：18 题（可答 13 / 不可答 3 / 跨文档陷阱 2）走真实 `rag.retrieve` + 本地流式生成，
   记录标题 gold、事实正则、拒答、引用合规、检索/重排/首字/总耗时/tok/s。
4. **本地参数收敛**：同一套 18 题跑 6 档候选，只临时改内存里的 `local-a3b-strata`，不动数据库和云端档。
5. **HTTP 黑盒压测**：走 FastAPI 登录 + `/api/chat/stream` SSE，并发 1/2/4/8，每档多轮，外加同题重复 3 次。

---

## 三、结果

### 3.1 单测与回归

- `backend/webapp/tests/test_upstream_backoff.py`：15 条退避/限流/重试/回落测试通过。
- `backend/webapp/tests/test_local_llm_profile.py`：4 条（两套档案隔离、本地 provider 预算、
  分段送入、128K 保险丝强制裁剪）通过。
- 全量 `backend/webapp/tests`：**371 passed, 5 skipped**（隔离目录 `/tmp/p5test`，19.4s）。
- 镜像已重建，`kb-webapp` / `kb-worker` 均已 force-recreate 并 healthy，宿主 `12305` 返回 200；
  重建后实跑一题：`limit=131072`、`fit budget_chars=1800 / used_chars=944 / kept=3`、答案正常。

### 3.2 检索消融（18 题，top_k=3）

| 配置 | 可答 gold 命中 | 可答 must | 陷阱 gold | 平均耗时 | p50 | p95 | 重排状态 |
|---|---|---|---|---|---|---|---|
| 全路由 + 重排 | **12/13**（总 14/15） | — | 2/2 | 505.6ms | 617.5ms | 707.0ms | 应用 10 题，自适应跳过 8 题 |
| 全路由不重排 | 11/13（总 13/15） | — | 2/2 | 299.2ms | 294.0ms | 334.0ms | 全关 |
| 纯向量 + 重排 | **12/13**（总 14/15） | — | 2/2 | 453.3ms | 579.0ms | 634.0ms | 应用 10 题，跳过 8 题 |
| 纯向量不重排 | 11/13（总 13/15） | — | 2/2 | 257.9ms | 254.5ms | 278.0ms | 全关 |

读法：

- **重排确实救回 1 道可答题**：q03 `施工总承包合同`——不重排时 top3 是
  `劳务分包合同 / 员工考勤管理办法 / 附件3 工程量清单汇总表`；重排后 top3 变成
  `补充协议01 / 施工总承包合同 / 劳务分包合同`。
- 重排不是每题都调用：8 道题向量 top1 与 top2 分差 ≥ 阈值，按产品现有自适应策略跳过，
  这些题耗时回落到约 300ms；重排实际增加约 200ms 平均耗时，换来 1/18 可答命中，保留。
- 全路由与纯向量在这 18 题上准确率相同，全路由平均多约 40ms；生产仍保留全路由覆盖。
- q07 在四种配置下 top3 都是 `ka75-*`（分数相同 0.7556），标准文档没进 top3，见第四节。

### 3.3 端到端质量与延迟（生效档案）

| 分组 | 题数 | 自动口径 | 人工复核 |
|---|---|---|---|
| 可答 | 13 | gold 命中 12/13，事实 must 12/13，引用合规 **13/13** | q07 自动判 false，但答案事实正确（详见第四节） |
| 不可答 | 3 | 拒答 2/3 | u02、u03 正确拒答；u01 已被新语料变成可答，回答正确并带引用 |
| 跨文档陷阱 | 2 | 事实 2/2，gold 2/2 | 全过 |

延迟与 token（18 题，均未计 warmup）：

| 指标 | 均值 | p50 | p95 | 最小 / 最大 |
|---|---|---|---|---|
| 检索耗时 | 538.8ms | 621.0ms | 733.0ms | 308 / 830ms |
| 其中召回 recall | 335.0ms | 315.1ms | 379.2ms | 66.6 / 829.2ms |
| 其中重排 rerank | 202.3ms | 340.8ms | 376.4ms | 0 / 392.1ms |
| 首字 TTFT | 1791.7ms | 1777.5ms | 2418.0ms | 225 / 2455ms |
| 总耗时 | 3428.3ms | 3478.5ms | 4353.0ms | 1440 / 4612ms |
| 解码速度（总生成窗） | 33.4 tok/s | 32.0 tok/s | 42.9 tok/s | 19.5 / 68.4 tok/s |
| completion tokens | 93.7 | 87.5 | 147.0 | 44 / 147 |

- 重排 18 题中 10 题 `applied:external`、8 题 `skipped:margin=0.059~0.140`；
  由于跳过重排，rerank 字段的最小值为 0，p50 落在实际被重排的题上。
- 提示词 cache 生效明显：同题重复对话时 Strata 返回约 99% cached tokens（如某题
  `prompt_tokens=1025 / cached_tokens=1020`），重复提问更快。

### 3.4 本地 LLM 参数收敛（6 档 × 18 题）

只临时改 `local-a3b-strata`，每档完整跑 18 题端到端：

| 候选 | top_k | 上下文（总/每条） | max_tokens | 可答 gold | 可答 must | 引用 | 拒答 | 陷阱 | q09 激光 | 首字 p50 | 总耗时 p50 | tok/s p50 | prompt p50 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **base_k3_1800_t300** | 3 | 1800 / 800 | 300 | **12/13** | **12/13** | 13/13 | 2/3 | 2/2 | ✅ | **1674ms** | **3250ms** | 34.2 | 1044 |
| tight_k3_1200_t300 | 3 | 1200 / 600 | 300 | 12/13 | 11/13 | 13/13 | 2/3 | 2/2 | ❌ 丢事实 | 1687ms | 3356ms | 32.8 | 1032 |
| wide_k3_2400_t300 | 3 | 2400 / 1000 | 300 | 12/13 | 12/13 | 13/13 | 2/3 | 2/2 | ✅ | 1750ms | 3448ms | 31.0 | 1044 |
| k4_1800_t300 | 4 | 1800 / 800 | 300 | 12/13 | 12/13 | 13/13 | 2/3 | 2/2 | ✅ | 2112ms | 3531ms | 26.5 | 1410 |
| k4_wide_t300 | 4 | 2400 / 1000 | 300 | 12/13 | 12/13 | 13/13 | 2/3 | 2/2 | ✅ | 2163ms | 3603ms | 26.3 | 1410 |
| k4_wide_t400 | 4 | 2400 / 1000 | 400 | 12/13 | 12/13 | 13/13 | 2/3 | 2/2 | ✅ | 2078ms | 3593ms | 26.7 | 1410 |

结论：

1. **维持现行档 `base_k3_1800_t300`**（`rp-local-a3b-strata@2026.12.15` 参数不变，12-17 复测确认）。
2. 缩到 1200·600 会让 q09「激光切割机切 6mm 碳钢参数」丢事实（must 11/13），不可取。
3. 放宽到 2400·1000 质量相同、首字和总耗时略慢；`top_k=4` 质量不升，但 prompt tokens
   从 1044 涨到 1410（+35%）、首字慢约 0.4–0.5s、tok/s 下降，且 q07 依旧被 7 份重复的
   ka75 文档占满 top4，扩大 top_k 解决不了语料重复问题。
4. `max_tokens=400` 无收益：所有档位 completion 峰值只有 150，300 从未触顶。
5. 所有档位 prompt 都远低于 128K：端到端 18 题 prompt 最高 1661 tokens，六档网格内即使最宽的
   `top_k=4` 档最高也只有 2123 tokens（不到 131072 的 2%）；分段送参考与 token 保险均生效，
   完整网格延迟为同一台机器顺序跑的日趋势，正式时延以 3.3 / 3.5 的独立运行结果为准。

### 3.5 HTTP 黑盒并发与稳定性（34 次请求）

走真实 FastAPI 登录 + SSE 接口，4 道可答题轮转：

| 并发 | 请求数 | 成功 | 首字 p50 | 首字 p95 | 总耗时 p50 | 总耗时 p95 | 事实 must | 降级/失败 |
|---|---|---|---|---|---|---|---|---|
| 1（基线） | 3 | 3 | 2,439ms | 2,529ms | 3,170ms | 4,048ms | 3/3 | 0 / 0 |
| 2 | 4 | 4 | 2,004ms | 3,147ms | 4,119ms | 4,598ms | 4/4 | 0 / 0 |
| 4 | 8 | 8 | 2,718ms | 4,030ms | 4,726ms | 5,493ms | 8/8 | 0 / 0 |
| 8 | 16 | 16 | 9,563ms | 9,701ms | 10,284ms | 10,363ms | 16/16 | 0 / 0 |
| 重复一致性 | 3 | 3 | 613ms | 628ms | 1,230ms | 1,234ms | 3/3 | 0 / 0 |

- **34/34 成功、0 降级、0 事实失败**；8 并发下首字 p50 约 9.6s，总耗时 p50 约 10.3s，
  仍是单卡串行队列的特征，但比 12-15 的 3070 Ti 基线（39.2s / 43.2s）快约 4 倍。
- 同题连打 3 次：答案长度均 81 字符，**逐字完全一致（唯一答案数 1）**；重复提问首字
  降到约 0.6s，是 Strata 前缀缓存生效，不是静默降级。
- 首字后解码速度约 100–115 tok/s（不含首字等待；与 3.3 的 33 tok/s 口径不同，
  3.3 把首字等待也计入生成窗口）。

---

## 四、数据现象：q07 / u01 的自动判分为什么"变差"

本轮没有删用户任何文档。当前库里有 7 份 `ka75-*.pdf`（实际只有 4 个不同文件名，
重复上传了多份），它们与原始标准文档同时对同一问题给出不同表述：

| 文档 | 一级点检周期 | 气压要求 | 首保 |
|---|---|---|---|
| `[R4] 02-设备点检标准.txt`（原 gold） | 每班开机前 **10 分钟内** | **0.6–0.8 MPa** | 无 |
| `ka75-manual.pdf` 等 7 份重复文档 | **每班次**执行一次 | 不得低于 **0.6 MPa**（额定 0.75） | 500 小时 |

后果：

- **q07**：top3 被 3 份 ka75（分数都是 0.7556）占满，`[R4] 02-设备点检标准.txt` 没进 top3。
  模型回答「一级点检每班次执行一次，日常气压不得低于 0.6 MPa……[参考 1]」——与 top1
  ka75 手册一致、引用合规，但自动 gold 标题和旧 must 正则（10 分钟 / 0.8）判 false。
- **u01**「空压机新机第一次保养是多少小时？」：原题目标注"本库无空压机文档"，
  现在 ka75 手册明确写了 500 小时，模型回答 500 小时并引用 ka75，属于**语料变化后题目变为可答**，
  不是该拒答却硬答的幻觉，因此拒答自动分从 3/3 变成 2/3。
- 人工复核：q07 与 u01 的回答事实都正确；自动口径仍如实保留 12/13、2/3，不粉饰。
- 建议（本轮未执行，需产品确认）：入库侧对同内容重复文档做指纹去重，或重新建立评测集
  时把 ka75 重复样本清理后再重标 q07 / u01 的 gold；扩大 top_k 只会把 7 份重复一起塞进上下文。

---

## 五、结论与建议

1. **本组合可交付**：RX 7800 XT + Strata `qwen4-35b-a3b-compact` + 硅基流动 `bge-m3` /
   `bge-reranker-v2-m3` 在 18 题上自动口径 12/13 可答、2/2 陷阱、13/13 引用，
   q07 与 u01 人工复核均正确；延迟和并发明显优于 12-15 基线。
2. **本地参数已收敛**：保持 `top_k=3 / rerank_depth=12 / 1800·800 字符 / 300 token / 温度 0 /
   compact 提示词 / reasoning_effort=none`，不要为了"看起来更强"把上下文或 top_k 放大；
   128K 窗口的实际 prompt 最高只有 1661 tokens，本地分段与 token 保险都远未触顶。
3. **两套参数已隔离**：本地档与 DeepSeek `cloud-flash` 各用一套独立上下文、top_k、max_tokens、
   温度和提示词，并由 `test_local_llm_profile.py` 回归保护。
4. **限流退避已移植并可观测**：15 条专项单测 + 全量 371 passed / 5 skipped；早期一轮曾观测
   单次 rerank 约 41s 长尾（疑似上游挂起触发中继 40s 超时后重试成功），最终复测未复现；
   跨公网抖动仍是长尾主要来源，建议保留当前超时与降级策略。
5. **已知限制**：18 题样本小，p95 只作趋势参考；未做 24 小时 soak；混合负载（上传解析 +
   问答 + 图谱构建并发）未覆盖；本地模型多并发仍受单卡排队限制，多人并发应走云端兜底。

---

## 六、复现与证据文件

```powershell
# 0) 确认栈健康（中继与 P5）
curl http://127.0.0.1:12305/
curl http://127.0.0.1:18080/t/<RELAY_TOKEN>/health
curl http://127.0.0.1:18510/t/<STRATA_TOKEN>/v1/models

# 1) 检索消融 + 18 题端到端（脚本复制到 /app 运行，避免 backend/webapp/queue.py 遮蔽标准库 queue）
docker cp backend\webapp\scripts_eval_stack_combo.py kb-webapp:/app/scripts_eval_stack_combo.py
docker exec -w /app -e PYTHONPATH=/app/backend:/app/agent/graphs:/app/agent/retriever:/app/agent/harness:/app/evals `
  kb-webapp python /app/scripts_eval_stack_combo.py `
  --out /tmp/p5_combo_e2e.jsonl --retrieval-out /tmp/p5_combo_retrieval.jsonl

# 2) 本地 LLM 六档参数收敛（只临时改内存档案，不改库）
docker cp backend\webapp\scripts_tune_local_profile.py kb-webapp:/app/scripts_tune_local_profile.py
docker exec -w /app -e PYTHONPATH=/app/backend:/app/agent/graphs:/app/agent/retriever:/app/agent/harness:/app/evals `
  kb-webapp python /app/scripts_tune_local_profile.py --out /tmp/p5_tune.jsonl

# 3) HTTP 黑盒并发与稳定性
docker cp backend\webapp\scripts_loadtest_combo.py kb-webapp:/app/scripts_loadtest_combo.py
docker exec -w /app -e PYTHONPATH=/app/backend:/app `
  kb-webapp python /app/scripts_loadtest_combo.py --out /tmp/p5_combo_load.jsonl

# 4) 全量单测（容器内需 pytest；隔离目录跑避免污染运行库）
docker exec -w /tmp/p5test -e PYTHONPATH=/tmp/p5test:/app/backend:/app/agent/graphs:/app/agent/retriever:/app/agent/harness:/app/evals `
  kb-webapp python -m pytest webapp/tests -q
```

证据文件（均在 `runtime/work/`，已被 gitignore）：

| 文件 | 内容 |
|---|---|
| `p5_combo_retrieval.jsonl` | 18 题 × 4 配置检索消融原始记录 |
| `p5_combo_e2e.jsonl` | 18 题端到端逐题记录（含答案、prompt/completion token、fit、rerank 状态） |
| `p5_tune.jsonl` / `p5_tune.jsonl.summary.json` / `p5_tune.log` | 6 档本地参数收敛原始与汇总 |
| `p5_combo_load.jsonl` / `p5_load.log` | 34 次 HTTP 黑盒压测原始记录 |
| `sf_relay.*.log` / `strata_relay.*.log` | 宿主中继日志 |

---

## 七、与 2026-12-15 基线对比（趋势参考）

| 项 | 2026-12-15（RTX 3070 Ti 8GB，max-context 32768） | 2026-12-17（RX 7800 XT 16GB，context 131072） |
|---|---|---|
| 自动质量 | 可答 13/13、拒答 3/3、陷阱 2/2 | 可答 gold/must 12/13、拒答 2/3、陷阱 2/2（ka75 重复语料导致口径漂移，人工复核 q07/u01 正确） |
| 检索中位 | 492ms | 621ms |
| 首字中位 | 2,566ms | **1,778ms** |
| 总耗时中位 | 6,976ms | **3,479ms** |
| 解码速度 | 13.0 tok/s | **32.0 tok/s**（口径：总生成窗） |
| 8 并发首字 p50 | 39,180ms | **9,563ms** |
| 8 并发总耗时 p50 | 43,199ms | **10,284ms** |
| 重复一致性 | 3/3 逐字一致 | 3/3 逐字一致 |

> 注意：两轮显卡、Strata 上下文设置（32K → 128K）与库内语料（新增 ka75 重复测试文档）
> 均不同，跨日数字只看趋势，不作为严格 A/B。