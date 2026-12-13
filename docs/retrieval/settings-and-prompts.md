# 配置参数与提示词版本化

> 一句话：23 个运行时参数现在有结构化的机器可读清单（`GET /api/settings/schema`），
> 13 段提示词从代码字面量搬进 PostgreSQL 的 `prompt_templates` 表，支持发布新版本与回滚，
> 改完即时生效、不用重启、不用发版。

## 一、参数清单（23 项）

参数分五组。`默认值` 是 `.env` 缺省时用的值；实际生效值在 `app_settings` 表，可在「模型设置」页改。

### 1.1 模型（6 项）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `llm_provider` | enum | `deepseek` | deepseek 官方 API / local 内网 LM Studio / offline 离线占位（无密钥时自动降级） |
| `deepseek_base_url` | text | `https://api.deepseek.com` | 官方端点（OpenAI 兼容）；密钥走环境变量 `DEEPSEEK_API_KEY`，不落库 |
| `deepseek_model` | text | `deepseek-flash` | 官方模型 id。flash 支持图像理解，v4-pro 纯文本 |
| `local_llm_base_url` | text | `http://127.0.0.1:1234/v1` | 内网 LLM 端点 |
| `local_llm_model` | text | `qwen2.5-coder-7b-instruct` | 内网模型名 |
| `llm_thinking` | enum | `disabled` | 推理强度。官方默认开思考且 effort=high，问答必须显式关 |

> 代理类网关（sensenova / discovery）已从枚举里下线，代码分支一并删除。
> 旧的 `app_settings` 行如果还留着 `sensenova_model` / `discovery_model`，不影响读取
> ——`get_all()` 只认 `DEFAULTS` 里存在的键。详见 [llm-channel-deepseek.md](llm-channel-deepseek.md)。

### 1.2 嵌入（5 项）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `embedding_provider` | enum | `local` | offline 词法 / local 本地 / external 硅基流动等 OpenAI 兼容 |
| `local_embedding_base_url` | text | `http://127.0.0.1:1234/v1` | 本地嵌入端点 |
| `local_embedding_model` | text | `text-embedding-bge-m3` | 本地嵌入模型 |
| `external_embedding_base_url` | text | `https://api.siliconflow.cn/v1` | 外部嵌入端点 |
| `external_embedding_model` | text | `BAAI/bge-m3` | 外部嵌入模型 |

### 1.3 重排（3 项）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `rerank_provider` | enum | `off` | off 关 / llm 用当前模型打分 / external Cohere 风格 `/rerank` |
| `external_rerank_base_url` | text | `https://api.siliconflow.cn/v1` | 外部重排端点 |
| `external_rerank_model` | text | `BAAI/bge-reranker-v2-m3` | 外部重排模型 |

> 没有 `local` 这一档：LM Studio 不暴露 `/v1/rerank`。

### 1.4 检索路由（3 项）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `rag_route_vector` | enum | `on` | 向量检索：从原文找证据 |
| `rag_route_graph` | enum | `off` | 图谱检索：沿关系多跳，依赖 Neo4j |
| `rag_route_wiki` | enum | `off` | LLM Wiki：读整理好的业务知识，另有过门禁 |

> 默认只开向量，与引入三路之前的行为逐字一致；另两路的依赖不会自己就绪。

### 1.5 图谱（4 项）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `rag_graph_hops` | enum | `2` | 多跳上限：1 / 2 / 3 |
| `rag_graph_cypher` | enum | `template` | template 手写模板（确定、零模型调用）/ llm 模型写 Text2Cypher |
| `rag_graph_extractor` | enum | `offline` | offline 词法共现（零成本）/ llm 带类型语义关系（每批一次模型调用） |
| `rag_graph_cap` | int | `80` | 建图交给模型的分块上限。0 = 不限。范围 0–1000 |

### 1.6 LLM Wiki（2 项）

| 键 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `wiki_scenario` | text（≤60 字） | `""` | 业务场景。**同时是硬过滤条件**，空 = 未确定 = Wiki 不启动 |
| `wiki_stale_ratio_max` | float（0–1） | `0.1` | 门禁阈值：过期分块占比上限 |

> `wiki_scenario` 是这组里最容易踩的：它不是「主题描述」而是**按词筛 chunk 的过滤器**。
> 换语料必须同时换场景，否则 Wiki 会安静地建出一堆正确但无关的页面
> （实测踩过：场景停在「知识库平台交付」，设备语料全被筛掉）。

### 1.7 机器可读清单

```http
GET /api/settings/schema          # admin
```

返回每一项的 `key / default / group / type / desc`，枚举项再带 `enum`，
数值项带 `range`，自由文本带 `text_max`。这条**不探活**、不查模型，
管理页开屏就能拿；`GET /api/settings` 才是返回当前生效值并且要探本地模型的那条。

## 二、提示词版本化（13 段）

### 2.1 为什么搬

原来 9 个模块里散着 13 段提示词字面量。改「回答原则第 2 条」要改代码、跑测试、发版。
搬进 PG 之后：改完即时生效、旧版可回滚、每次改动留痕（谁、什么时候、为什么）。

代码里的 `DEFAULT_PROMPTS`（`backend/webapp/prompts.py`）退化成两件事：
**首次启动的种子** 和 **库不可用时的兜底**。

### 2.2 13 个 key

| key | 归属 | 内容 |
|---|---|---|
| `qa.answer.system` | 问答 | 主系统提示：回答原则、格式、边界、数据边界（注入防护落点） |
| `qa.rewrite.system` | 问答 | 问句改写器系统提示 |
| `qa.rewrite.user` | 问答 | 改写模板：`{history}` `{question}` |
| `rerank.system` | 重排 | LLM 重排器系统提示 |
| `rerank.user` | 重排 | 重排模板：`{question}` `{listing}` |
| `kgraph.extract.system` | 图谱 | 实体关系抽取器系统提示 |
| `kgraph.extract.user` | 图谱 | 抽取模板：`{listing}` |
| `kgraph.cypher.system` | 图谱 | Text2Cypher 系统提示 |
| `wiki.build.system` | Wiki | 知识整理员系统提示 |
| `wiki.build.user` | Wiki | 整理模板：`{scenario}` `{instruction}` `{sections}` `{listing}` |
| `docai.vision.user` | 结构化 | 图片识别（视觉）用户提示 |
| `docai.semantic.system` | 结构化 | 语义结构化系统提示 |
| `docai.semantic.user` | 结构化 | 语义结构化模板：`{content}`（用 `str.format` 渲染） |

### 2.3 表结构

```sql
CREATE TABLE IF NOT EXISTS prompt_templates (
    key        text NOT NULL,
    version    integer NOT NULL,
    body       text NOT NULL,
    note       text NOT NULL DEFAULT '',
    active     boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    created_by text NOT NULL DEFAULT 'system',
    PRIMARY KEY (key, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_prompt_templates_active
    ON prompt_templates(key) WHERE active;
```

`(key, version)` 主键 + **部分唯一索引保证每 key 只有一个 active**。
发布不删旧版：回滚就是把某条的 `active` 翻回来。

### 2.4 取值三层

1. 库里有这个 key 的 active 版本 → 用它
2. 库里没有 → 用 `DEFAULT_PROMPTS`（正常情况 `seed()` 已写入）
3. 两边都没有 → **抛 `KeyError`**

第 3 条是刻意的：空系统提示比报错更危险，模型会开始自由发挥而调用方毫无察觉。

### 2.5 渲染为什么不用 str.format

提示词里有大量字面 JSON（`{"pages":[...]}`、`{"chunks":[...]}`）。统一走 `str.format`
意味着每个花括号都要写成 `{{`，人工改模板时极易改错。

所以对外是 `render(key, **vars)`：正则只替换 `{小写下划线}` 形式的**已知变量名**，
JSON 花括号原样保留。

例外是 `docai.semantic.user`：它本来就用 `{{ }}` 并配 `str.format(content=...)`，
保持原样，用 `text()` 取字符串后自行 format —— 迁移零行为变更。

### 2.6 接口

```http
GET  /api/prompts                          # 13 个 key 的清单：是否落库、版本数、是否 active
GET  /api/prompts/{key}                    # 当前生效正文 + 默认正文 + 说明
GET  /api/prompts/{key}/history            # 全部历史版本
POST /api/prompts/{key}                    # 发布新版本 {body, note}
POST /api/prompts/{key}/rollback/{version} # 回滚到指定版本
```

全部 admin 权限。

**注册顺序有讲究**：`rollback` 必须写在 `POST /{key:path}` 之前。`:path` 是贪婪匹配，
顺序一反，`/rerank.system/rollback/1` 会被整个当成 key 吃掉（实测踩过）。

### 2.7 生效时间

进程内有 60 秒缓存（`CACHE_TTL`）。发布/回滚会主动清缓存，**下一请求即生效**。
只有直接改库（不经过接口）才需要等 60 秒或重启。

## 三、分层的代价：为什么 `kgraph` / `llmwiki` 不认识数据库

`kgraph` 和 `llmwiki` 是独立包，设计上是「纯函数 + 注入 llm」，不该知道 DB 存在。
所以版本化模板是**从 webapp 层注入**的：

```python
# webapp/kb_routes.py
llm_extra = extract_llm.extract_llm(target, llm, cap=...,
                                   prompt_template=prompts.text("kgraph.extract.user"),
                                   system_prompt=prompts.text("kgraph.extract.system"))
```

不传就用包内常量。这样单测不受影响，包也不反向依赖 webapp。

## 四、实库验证记录（2026-11-30）

| 项 | 结果 |
|---|---|
| `init_db()` 建表 + seed | `prompt_templates` 13 行，全部 v1 active |
| `prompts.text / publish / rollback`（宿主机直调） | 发布 v2 生效 → 历史 2 版 → 回滚 v1 恢复原值 |
| `GET /api/settings/schema` | 返回 23 项，分组排序正确 |
| `GET /api/prompts` | 13 个 key，全部 `in_db=true` |
| `POST /api/prompts/rerank.system` | 发布 v2，读取立即变新值 |
| `POST /api/prompts/rerank.system/rollback/1` | 回滚成功，正文与默认逐字一致 |
| 验证痕迹清理 | 测试产生的 v2 已删除，库回到 13 行 |

## 五、怎么改一条提示词

```powershell
# 1) 看当前生效的是什么
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:12305/api/prompts/qa.answer.system

# 2) 发布新版本（note 写清为什么改，回滚时全靠它）
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" `
  -d '{"body":"...新正文...","note":"补充审批角色要求"}' `
  http://127.0.0.1:12305/api/prompts/qa.answer.system

# 3) 效果不对就回滚
curl -X POST -H "Authorization: Bearer $TOKEN" `
  http://127.0.0.1:12305/api/prompts/qa.answer.system/rollback/1
```

**不要直接改 `backend/webapp/prompts.py` 里的 `DEFAULT_PROMPTS` 来改线上行为**：
那只影响「库里没有这个 key」时的兜底，线上有 active 版本时根本不看它。
改代码常量只该发生在「这个默认值本身要永久换掉」的时候，且改完要同步一个新的 seed 版本。
