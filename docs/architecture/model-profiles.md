# 模型分档与检索策略（Model Profiles）

> 一句话：**同一个知识库，不同 LLM 不共用一套检索参数**。当前生效哪个模型，就套哪一档档案；
> 每条回答都标出「参数版本 + 提示词版本」，出问题能对齐到具体那套配置。

代码入口：`backend/webapp/settings.py`（档案定义）、`providers.py`（按档构造模型）、
`rag.py`（按档取 top_k / rerank_depth）、`routers_chat.py`（meta 带版本）、
`routers_settings.py`（`GET /api/settings/profiles`）。

---

## 1. 为什么要分档

实测（2026-12-13，本机 14700K + 3070Ti）：

| 事实 | 数字 | 影响 |
|---|---|---|
| 本地 Qwen4-35B-A3B 生成速度 | **6–9 tok/s**（热态中位 8.7） | 回答必须封顶，参数必须收紧；完整评测见 `docs/reports/model-eval-qwen4-a3b.md` |
| 本地模型默认行为 | 先吐 reasoning（80–200 token），正文为空 | 必须显式 `reasoning_effort: "none"` |
| 云端 DeepSeek V4.1-Flash | 秒级首字 | 可以给满上下文、开问句改写、重排 20 条 |
| 本地 bge-m3 嵌入 | 热态 44–128ms，257 条分块 **5.9 秒**补完 | 嵌入可以本地化，成本归零 |

同一套参数硬套两边：云端档给本地 → 首字几十秒、答案被 reasoning 吃光；
本地档给云端 → 证据给太少、改写被关掉，白白浪费强模型。所以按模型分档。

---

## 2. 四档参数

`settings.RETRIEVAL_PROFILES`，每档一个 `params_version`。**改任何一个数字，必须同时改版本号。**

| 档案 | 模型 | top_k | 重排候选 | 上下文字符 | max_tokens | 温度 | 问句改写 | 图谱跳数 | 提示词 |
|---|---|---|---|---|---|---|---|---|---|
| `cloud-flash` | DeepSeek V4.1-Flash（云） | 5 | 20 | 3000 | 1200 | 0.3 | 开 | 2 | `qa.answer.system` |
| `local-a3b` | Qwen4-35B-A3B（LM Studio） | 3 | 12 | 1800（单项 800） | 300 | 0 | 关 | 1 | `qa.answer.system.compact` |
| `local-generic` | 其它本地模型 | 5 | 12 | 2000（单项 900） | 900 | 0.1 | 关 | 1 | `qa.answer.system.compact` |
| `offline` | 离线占位 | 3 | 3 | 1200（单项 600） | 400 | 0 | 关 | 1 | `qa.answer.system.compact` |

版本号现状：`rp-cloud-flash@2026.12.13`、`rp-local-a3b@2026.12.13c`（c = 1800/800 + 温度 0 的定稿版）、
`rp-local-generic@2026.12.13`、`rp-offline@2026.12.13`；全局 `PARAMS_VERSION=rp-2026.12.13`。

### 本地档为什么是 3 条 / 1800 字符 / 300 token

这不是拍脑袋：2026-12-13 用 18 题评测集（13 可答 + 3 不可答 + 2 跨文档陷阱）逐档扫出来的。

| 档位 | 上下文预算 | 可答题事实全对 | 失败原因 |
|---|---|---|---|
| `narrow` | 900 / 450 | 11/13 | 漏「楼板厚度 100%」；激光参数被 450 字符截断 |
| `base` | 1200 / 600 | 13/13 取回、12/13 答全 | 激光切割参数在分块 600 字符之后，被截断 |
| `wide` | 1800 / 800，温度 0.3 | **13/13** | — |
| `wide0`（定稿） | 1800 / 800，温度 0 | **13/13** | — |
| `wide450` | 1800 / 800，400 token | 12/13 | 回答空间不够，漏一条子项 |

- **top_k=3**：三路融合 + 重排后 3 条足够；加到 5 条只会让上下文和生成时间线性变长。
- **1800/800 是硬下限**：库里分块普遍 700–780 字符，600 一截就丢答案。
- **300 token**：实测回答 38–99 token，300 留了 3 倍余量，同时把最坏耗时压在 20 秒内。
- **温度 0**：同一问题多次问结果一致，便于回归；实测与 0.3 质量同为 18/18，但更稳定、更短。
- 首字在 KV 热态 **0.23 秒**、冷启动 2–5 秒；总耗时中位 **9.5 秒**（3 轮交替顺序、去掉预热轮）。

---

## 3. 档案怎么选

`settings.profile_key(cfg)`：

1. `retrieval_profile` 显式指定（`cloud-flash` / `local-a3b` / `local-generic` / `offline`）→ 直接用；
2. `auto`（默认）→ 按 `llm_provider` + 模型名推断：
   - `deepseek` → `cloud-flash`
   - `local` 且模型名含 `qwen4` 或 `a3b` → `local-a3b`
   - 其它 `local` → `local-generic`
   - 其余 → `offline`

`effective_profile(cfg)` 返回完整快照：参数 + `params_version` + `prompt_version` +
`rerank_provider` / `rerank_forced`，是问答链路的唯一出口。

图谱跳数取「配置值」与「档案值」的较小者：用户设了更严的就听用户的，本地模型不会被 2 跳拖慢。

---

## 4. 每次问答标注什么

SSE 第一帧 `meta` 增加字段（纯增量，老前端不受影响）：

```json
{
  "profile": "local-a3b",
  "profile_label": "Qwen4-35B-A3B · 本地 LM Studio",
  "params_version": "rp-local-a3b@2026.12.13c",
  "prompt_key": "qa.answer.system.compact",
  "prompt_version": 2,
  "top_k": 3,
  "rerank": "external",
  "rerank_model": "BAAI/bge-reranker-v2-m3",
  "rerank_forced": false
}
```

页面上渲染成回答下方一行小字：`运行策略 Qwen4-35B-A3B · 本地 LM Studio · 参数 rp-local-a3b@2026.12.13c · 提示词 qa.answer.system.compact@v2 · top 3 · 重排 external`。
`done` 事件的 `cost.note` 对本地模型标注「本地推理（LM Studio），按 0 计」，token 照报、金额为 0。

---

## 5. 提示词版本

- 模板存 `prompt_templates`，按 `key + version` 存多版，`active=true` 那条生效；
- 代码里的 `DEFAULT_PROMPTS` 只是兜底：库没建 / 首次启动时按 v1 种入（`prompts.seed`，带 advisory lock，避免双 worker 并发种入死锁）；
- 改提示词走 `POST /api/prompts/{key}` 发布会自动 `version+1`，旧版保留可回滚；
- `prompts.active_version(key)` 给 meta 提供版本号；库不可用时返回 1，不阻断问答。

当前：`qa.answer.system@v1`（云端完整版）、`qa.answer.system.compact@v2`（本地紧凑版，限 3 条要点 / 150 字 / 禁表格）。

> 注意：只改 `DEFAULT_PROMPTS` 不会改已入库的模板。库里已有 active 版本时，`prompts.text()` 读库，必须发布新版本。

---

## 6. 嵌入换档与向量回填

向量按 `(chunk_id, model)` 缓存在 `chunk_embeddings`，`model` 是带 provider 前缀的 `cache_key`
（如 `local:text-embedding-bge-m3`）。**换 embedding 档位 = 换 cache_key = 旧向量不作数**，
不补向量会出现「检索看似正常、其实只命中零星几条」。

补向量脚本（容器内，幂等，已有的跳过）：

```powershell
docker cp backend/webapp/scripts_backfill_embeddings.py kb-webapp:/app/scripts_backfill_embeddings.py
docker exec -e PYTHONPATH=/app/backend kb-webapp python /app/scripts_backfill_embeddings.py
```

实测：257 条分块 / 164 篇文档，本地 bge-m3 批量 8 条，**5.9 秒**跑完。

---

## 7. 重排归属：一律硅基流动

- 配置项 `rerank_provider` 仍是 `off / llm / external`；
- 但 `effective_profile` 规定：**当前是本地模型且配了 `llm` 时，强制回落 `external`**，
  并把 `rerank_forced=true` 透到 meta 与页面。原因：本地 7 tok/s，让它当 reranker 会把首字拖到不可用。
- `external` 指向硅基流动 `BAAI/bge-reranker-v2-m3`，密钥 `RERANK_API_KEY`（不落库）。

### 本机 Docker 出网问题（环境坑，已兜底）

这台机器 Docker Desktop 给容器设了透明代理（`docker info` 里 `HttpProxy=http.docker.internal:3128`）。
当 Windows 系统代理端口没在监听时，容器内**所有 HTTPS 在 TLS 握手就被掐断**
（实测连 `www.baidu.com` 都报 `SSL: UNEXPECTED_EOF_WHILE_READING`），而宿主机与 WSL 直连正常。

兜底：宿主机起一个纯标准库中继，容器走 `host.docker.internal` 明文访问。
Windows 上不能绑 `192.168.65.254`（那是 Docker VM 的网关地址，宿主没有这个接口），只能绑 `0.0.0.0`，
所以用 `RELAY_TOKEN` 做路径前缀口令，不对局域网裸奔：

```powershell
$env:RERANK_API_KEY = "<硅基流动 key>"
$env:RELAY_TOKEN = "kb-relay-7f3c9a"
python backend/webapp/scripts_rerank_relay.py --port 18080
# 模型设置 → 重排 → Base URL 改成 http://host.docker.internal:18080/t/kb-relay-7f3c9a/v1
```

生产/正常网络下不需要它，Base URL 直接填 `https://api.siliconflow.cn/v1`。
中继只放行 `/<token>/v1/*`，不带口令一律 404，不构成通用外发代理。

---

## 8. 验收记录（2026-12-13）

| 项 | 云端档 | 本地档 |
|---|---|---|
| `meta.profile` | `cloud-flash` | `local-a3b` |
| `params_version` | `rp-cloud-flash@2026.12.13` | `rp-local-a3b@2026.12.13c` |
| `prompt` | `qa.answer.system@v1` | `qa.answer.system.compact@v2` |
| 检索 | 5 条 / 重排 20 候选 | 3 条 / 重排 12 候选 |
| 评测（18 题） | 未在本轮评测范围 | 13/13 可答全对，3/3 拒答，2/2 陷阱 |
| 延迟（受控中位） | — | 首字 0.23s / 总 9.5s（3 轮交替） |
| 成本 | 按 DeepSeek 价目表 | 0（note：本地推理） |
| 重排 | external 可用（scores 0.765 / 0.068） | 同左，配置 `llm` 会强制回落 |

补充：容器内装 pytest 8.3.4 后跑后端全量，**345 passed / 5 skipped**；
新增 `test_vector_rank_dominates_graph_and_wiki` 锁住「向量主序、图谱/Wiki 补召回」的融合口径。

接口校验：

```powershell
GET  /api/settings/profiles      # 四档 + 当前生效 + rerank_rule
GET  /api/settings               # effective.profile 快照
POST /api/settings/test          # target=llm/embedding/rerank
PUT  /api/settings               # patch 里带 retrieval_profile 可强制切档
```

---

## 9. 已知限制

1. 本地 A3B 就是 6–9 tok/s，300 token 封顶意味着**复杂问题答不全**；页面不隐藏这一点，靠"切云端档"解决，不靠堆参数。
2. 18 题评测集覆盖设备手册、施工资料、合同、拒答、跨文档陷阱，但不是全量基准；换语料要重跑。
3. 提示词版本号目前只到 `v1/v2`，没有「按档案绑定提示词版本」的表；档案只记 `prompt_key`，实际版本随时间变化，靠 meta 留痕。
4. 中继是本机兜底，不是产品能力；换机器/换网络要先确认容器能否直连硅基流动。
5. 温度 0 让同一问题答案稳定，但也会放大"错就错得一致"的风险——评测里靠 must 正则卡事实，不靠人眼。
