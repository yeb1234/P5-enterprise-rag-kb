# 可观测：Langfuse 自托管（数据不出厂）

> 一句话：把「问题 → 检索 → 脱敏 → 生成 → 落库」每一步都变成一条可查的 trace，
> 而这条 trace 从采集到存储全程不出本机。

## 一、为什么不用 LangSmith

LangSmith 是 SaaS。它的 trace 天然包含问题原文、检索命中的文档片段、模型输出——
把它接进企业知识库，等于把私有语料发到第三方机房。项目的前提是「数据不出厂」，
所以 SaaS 方案在这里不是「贵一点」，是**方向错了**。

改用 Langfuse 自托管后：
- trace 存在本机 PostgreSQL（元数据）+ ClickHouse（事件表）+ MinIO（原始 payload）；
- 宿主机不联外网也能查历史；
- 代价是要自己管四个组件，见下。

## 二、架构与端口

| 组件 | 作用 | 端口（只绑 127.0.0.1） |
|---|---|---|
| langfuse-web | UI + 写入 API | **12795** |
| langfuse-worker | 异步消费队列、写 ClickHouse | 无 |
| ClickHouse | trace / observation 事件表 | 18123 |
| MinIO | trace 原始 payload 与多模态文件 | 19005（控制台 19015） |
| PostgreSQL | 用户、项目、数据集等元数据 | 复用 `p5-kb-infra-postgres-1:5432` 的 `langfuse` 库 |
| Redis | 队列 | 复用 `p5-kb-infra-redis-1:6379` 的 `db 2` |

复用现有 PG/Redis 是有意的：少两个容器，且 `langfuse` 是独立 database、
`db 2` 是独立 index，Langfuse 的 migration 碰不到业务表。

**v3 强制需要 ClickHouse + S3**：事件表放 CH，trace 的原始 payload 放对象存储，
PG 只存元数据。少任何一个都起不来——不是可选的性能优化。

## 三、启动

```bash
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml ps
curl http://127.0.0.1:12795/api/public/health     # {"status":"OK","version":"4.x"}
```

首次启动会自动建组织、项目、登录账号与 API key（`LANGFUSE_INIT_*` 那组变量），
不需要开浏览器点一遍。UI 登录：`admin@p5f.local` / 见 `.env.langfuse`。

凭证写两处，各有用途：
- `.env.langfuse` —— docker compose 起服务用；
- `.env` 的 `LANGFUSE_HOST/PUBLIC_KEY/SECRET_KEY` —— 应用进程上报用。

两处都已被 `.gitignore` 覆盖。

## 四、埋点覆盖范围

| 链路 | observation | 类型 |
|---|---|---|
| 一次问答（SSE） | `chat.stream` | CHAIN |
| 检索 | `rag.retrieve` | RETRIEVER |
| 流式生成 | `llm.stream_answer` | GENERATION（带模型名） |
| 文档上传接收 | `docs.upload` | CHAIN |
| 文档解析（后台） | `rag.analyze_document` | CHAIN |
| AgentFlow 一次运行 | `LangGraph` 及其下 10 个节点 | CHAIN |
| AgentFlow 内的模型调用 | `llm.chat` | GENERATION（带模型名） |
| 出口脱敏 | `guardrails.output` | GUARDRAIL |
| 工具调用（7 个业务工具） | `tool.<工具名>`，如 `tool.create_ticket` | TOOL |
| 图谱同步 / Wiki 构建 | `job.graph_sync` / `job.wiki_build` | CHAIN |

父子关系靠 contextvar 自动挂：在 `chat.stream` 的 with 块里调 `rag.retrieve`，
后者自动成为子 observation，不需要手动传 parent_id。

三处**不能靠 contextvar** 的地方要显式传 `trace_id`，漏了就会断成孤立 trace：

| 位置 | 为什么 |
|---|---|
| Celery worker（`rag.analyze_document`） | 跨容器跨线程，contextvar 过不去；`queue.enqueue` 带 `tracer.current_trace_id()` |
| `kb_routes.start_job` 的后台线程 | `Thread` 不继承 contextvar，进线程前先抓一次 |
| 工具执行的线程池 | handler 跑在 `_EXECUTOR` 里，但它已在 `execute` 的 span 内部，无需再传 |

> `kb-worker` 的 `LANGFUSE_TRACING` 必须是开（或干脆不设）并且给到 host + 双 key。
> 设成 `"0"` 时 `enabled()` 返回 False，装饰器直接退化成原函数——代码里传了
> `trace_id` 也白传，表现为「`docs.upload` 有、`rag.analyze_document` 没有」。

### 默认不记正文

`LANGFUSE_PAYLOADS=0`（默认）时，observation 里只有计数与标识：

```json
{"question": "报销流程…", "conversation_id": "…", "model": "deepseek-v4.1-flash-1017"}
```

问题原文截断 200 字、检索只记命中数与文档名、生成只记 token 数。
要看全文时设 `LANGFUSE_PAYLOADS=1`，且只应在开发环境开——开了就等于把知识库正文
写进 ClickHouse。

## 五、代码结构

`backend/webapp/tracer.py` 是唯一埋点入口，业务代码只调它，不直接 import langfuse：

| 函数 | 用途 |
|---|---|
| `traced(as_type, name, inputs=, outputs=, model=)` | 普通函数 / async 函数 |
| `traced_gen(as_type, name, inputs=, outputs=, model=)` | 生成器（流式） |
| `span(name, as_type, input=, model=)` | 手动 with 块（跨 yield 的流程） |
| `begin()` / `end()` | 非上下文的手动起止 |
| `flush()` | 进程退出前强制上报 |

没配 key 时全部退化为 no-op，单测与离线演示零开销。

## 六、排障

| 症状 | 根因 | 查法 |
|---|---|---|
| UI 里一条 trace 都没有 | 应用进程没读 `.env`，`LANGFUSE_HOST` 为空 | 启动日志里找 `[tracer] langfuse ready/auth_failed/skipped` |
| 有 trace 但 Models 显示 Other | generation 类型没带 `model` | 看 observation 的 `model` 字段是否为空 |
| 同名 observation 出现两次 | 同一函数被包了两层 | 检查调用方是否重复装饰（`rag.retrieve` 曾踩过） |
| 流式 observation 耗时 0 | 用普通装饰器包了生成器 | 改用 `traced_gen` |
| 最后几条 trace 丢失 | 进程退出前没 flush | 确认 lifespan 的 finally 调了 `tracer.flush()` |
| 容器起来但 UI 502 | worker 没连上 ClickHouse | `docker logs p5-langfuse-langfuse-worker-1` |

## 七、保留期（ClickHouse TTL）

四张会一直长的表都设了 **30 天** TTL，过期数据在后台合并时物理删除：

| 表 | TTL 依据列 |
|---|---|
| `traces` | `timestamp` |
| `observations` | `start_time` |
| `scores` | `timestamp` |
| `event_log` | `created_at` |

```sql
ALTER TABLE default.traces       MODIFY TTL toDateTime(timestamp)  + INTERVAL 30 DAY DELETE;
ALTER TABLE default.observations MODIFY TTL toDateTime(start_time) + INTERVAL 30 DAY DELETE;
ALTER TABLE default.scores       MODIFY TTL toDateTime(timestamp)  + INTERVAL 30 DAY DELETE;
ALTER TABLE default.event_log    MODIFY TTL toDateTime(created_at) + INTERVAL 30 DAY DELETE;
```

两个坑：

1. **必须 `toDateTime()` 包一层**。直接写 `timestamp + INTERVAL 30 DAY` 会报
   `BAD_TTL_EXPRESSION: TTL expression result column should have DateTime or Date type,
   but has DateTime64(3)`——ClickHouse 24.3 不接受 DateTime64 作为 TTL 表达式结果。
2. **TTL 是 ALTER 上去的，不在 migration 里**。`down -v` 重建 ClickHouse 卷之后要重放上面四条。
   这条记住就行，别指望它自动恢复。

调整天数改 `INTERVAL N DAY` 后重跑即可，不需要重建表。
`analytics_*` 是 View，数据在底表，不用单独设。

## 八、跨线程 trace 续接

上传是同步请求，解析在后台线程里跑。线程**不继承** contextvar，所以不显式传
`trace_id` 的话，解析会在 Langfuse 里另起一条没有前因的 trace。

做法：

```python
# 上传处：取当前 trace，随任务一起交给队列
queue.enqueue(doc_id, file.filename, tracer.current_trace_id())

# 解析处：用 trace_context 挂回去
@tracer.traced("chain", "rag.analyze_document",
               trace_id=lambda doc_id, trace_id=None: trace_id)
def analyze_document(doc_id, trace_id=None): ...
```

结果是一条 trace 里同时有 `docs.upload` 与 `rag.analyze_document`，
时间轴能看出「上传 → 排队 → 解析」的先后。

## 九、已知限制

- **不是生产级高可用**：单机四容器，ClickHouse 单副本，挂了就是挂了。
  真要上生产得配 CH 集群与对象存储冗余；
- **TTL 只有 30 天**：更早的 trace 查不到。要看更久改上面的 `INTERVAL`；
- **trace 名可能取到子节点**：一次上传的 trace 名有时显示成 `rag.analyze_document`
  而不是 `docs.upload`——Langfuse 用**最先入库**的 observation 命名 trace，
  后台线程先 flush 就会这样。不影响检索与下钻。
  （问答链路已用 `trace-create` 显式改写抬头，见第十节。）

## 十、token 与成本

> 为什么单独写一节：Langfuse 的 token 列和成本列**不会自己长出来**。不传
> `usage_details` / `cost_details`，UI 上就是一条空 trace——问答完全正常，
> 报表全是 0，这种坏法是静默的，看日志发现不了。

### 字段怎么对上

| Langfuse 字段 | 我们的口径 | 说明 |
|---|---|---|
| `usage_details.input` | `prompt_tokens − cached_tokens` | **未命中**的输入 |
| `usage_details.input_cached_tokens` | `cached_tokens` | 命中缓存的输入，单价便宜 50 倍 |
| `usage_details.output` | `completion_tokens` | |
| `usage_details.total` | `prompt + completion` | prompt 已含命中部分，不重复加 |
| `cost_details.*` | 按单价算出的钱 | 美元口径，见下 |

**为什么必须把缓存命中拆出来**：命中 0.02 元/百万、未命中 1 元/百万。
把 2176 个命中 token 按全价计，单次问答会从 0.0009 元虚报成 0.0022 元——
差了 2.4 倍，而且看趋势时会把「缓存生效」这个优化彻底抹掉。

### 定价（2026-09-10 起，元 / 百万 token）

| | 空闲时段 | 高峰时段 |
|---|---:|---:|
| 输入·命中缓存 | 0.02 | 0.04 |
| 输入·未命中 | 1.0 | 2.0 |
| 输出 | 4.0 | 8.0 |

峰谷按**请求完成时刻**的北京时间判定：工作日 9:00–12:00、14:00–18:00 为高峰，
其余时段与周末全天是空闲价。

**为什么不让 Langfuse 按 model 价目表算**：它的 pricing tier 只按 token 数分档，
不认时钟。落在它那里，晚高峰的调用会按闲时记，单条看着便宜、月度对不上账。
所以金额在 `backend/webapp/pricing.py` 算准再上报；Langfuse 的 model 定义只用来在 UI 上
给模型挂个名（`deepseek-v4.1-flash-1017`，输入 1e-6 / 输出 4e-6 每 token）。

### 币种：报美元，看人民币

Langfuse 的成本列符号写死 `$`，没有币种配置。直接把元塞进去，
`$0.0009` 会被读成 0.0009 美元——实际是 0.0009 元，**差 7 倍**。

所以两边分开：

- `cost_details` → **美元**（`WEBAPP_PRICE_USD_RATE`，默认 7.1），UI 上的 `$` 才是对的；
- `done` 事件、`trace.output.cost`、`trace.metadata.cost_cny` → **人民币**，业务口径。

### trace 抬头：v4 起改由 root span 承担

v3 时代这里有一段「事后补抬头」：SDK 5.2.0 没有 `update_current_trace`，而 trace 的
name / input / output 取自 OTel 的 root span；`chat.stream` 建在 Starlette 的 async
生成器里拿不到父 span，于是列表里全是 `Unnamed trace`。当时的修法是流收尾时用
`/api/public/ingestion` 发一条 `trace-create` 做 upsert。

**v4 把这条路封了**：写路径只剩 OTLP，而且 append-only，没有独立的 trace 实体。
抬头就是 root span 自己的属性——`langfuse.trace.name` 下发到每个 span，
input/output 由 root span 一次给全。现在的实现：

- `tracer.span(..., trace_name="chat: …")` 内部套一层 SDK 的
  `propagate_attributes(trace_name=...)`，中文标题可直接传（只校验 ≤200 字符）；
- 检索与脱敏从请求函数**挪进 `gen()`**，否则 `rag.retrieve` 会因为没有父 span
  抢先成为逻辑根，trace 的 IO 就变成「检索请求 / 命中片段」；
- `tracer.update_trace()` 保留为空实现，只为旧脚本不至于 `AttributeError`，恒返回 `False`。

### 验证

```powershell
$env:WEBAPP_BASE='http://127.0.0.1:12305'
.\.venv\Scripts\python.exe scripts\probe_langfuse_cost.py
```

脚本会跑一次真实问答，再回查 Langfuse 的 `usageDetails` / `costDetails` /
trace 抬头，四项任一缺失就以非零码退出：

```
usageDetails        : {"input": 508, "input_cached_tokens": 1664, "output": 188, "total": 2360}
costDetails         : {"input": 7.15e-05, ..., "total": 0.000182}
trace name          : "chat: 散热温升怎么算"
结论：usage_details OK | cost OK | trace 名 OK | trace IO OK
```

### 边界

- **是预估价，不是账单**：单价抄自官方价目，实际以供应商账单为准；
  换模型时用 `WEBAPP_PRICE_*` 覆盖，不要改代码；
- **只算生成这一跳**：检索、嵌入不单独计费，不参与成本；
- **离线兜底不报成本**：`degraded=true` 时没有真实 usage，报了就是编数字；
- **`$` 只是符号**：看到 `$0.000182` 要知道它是美元口径，人民币看 `cost_cny`。

## 十一、v3 → v4 迁移

一句话：v4 换成了 observations-first 数据模型，写路径只剩 OTLP，必须先升
ClickHouse 再换镜像；本项目已迁到 **4.88.0**，历史 trace 原样可读。

### 硬性要求

| 项 | 要求 | 本项目 |
|---|---|---|
| ClickHouse | **≥ 25.12**（推荐 26.4），v4 要 lightweight update、JSON 类型、全文索引 | 24.3 → **25.12.11.4** |
| Python SDK | ≥ 4.7.0（旧版在默认 `events_only` 模式下被 ingestion 直接拒绝） | 5.2.0 ✅ |
| 备份 | Postgres + ClickHouse 都要备，并验证可恢复 | `.data/backup/` 下 `.dump` + `.tgz` |
| 强制切换日 | 没有；v3 安全补丁供到 2027-01 | — |

### 升级顺序（顺序反了会回滚两遍）

```bash
# 1. 备份（PG 走 pg_dump -Fc，CH 直接打包数据卷）
# 2. 只升 ClickHouse，等在 v3 栈上 healthy（v3 兼容新版 CH）
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d clickhouse
# 3. 确认版本与行数没丢
docker exec p5-langfuse-clickhouse-1 clickhouse-client --user clickhouse --password '…' \
  --query "SELECT version()"
# 4. 再换 langfuse / langfuse-worker 镜像到 :4
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d
```

**不要**跳过第 2 步直接 `up -d`：v4 起不来，而且 CH 的迁移脚本会卡在半途。

### 数据模型变了什么

| v3 | v4 |
|---|---|
| `traces` + `observations` 两套表，trace 是一等实体 | 只有 `events_core` / `events_full` 一张事件表，trace 是**同一 trace_id 的一组 observation** |
| trace 的 name / input / output 独立存储 | 就是 **root observation** 的 name / input / output |
| create + 多次 update 事件 | append-only：一个 span 建完一次导出，重复 id 不去重 |
| `/api/public/traces`、`/api/public/observations` | 只剩 `/api/public/v2/observations`（无 get-by-id） |
| 写模式只有一种 | `legacy` / `dual` / `events_only`（默认），可分批切 |

### API 迁移对照

| 用途 | v3 | v4 |
|---|---|---|
| 列 trace | `GET /api/public/traces?limit=` | 按 `traceId` 分组查 `v2/observations`；聚合看 Metrics API |
| 取 observation | `GET /api/public/observations` | `GET /api/public/v2/observations?fields=…` |
| 单条详情 | `GET /api/public/observations/{id}` | 无此路由，用 `filter` 条件或 `traceId` 过滤 |
| 字段 | 默认全量 | 默认只 `core,basic`；要 usage/io/model/抬头得显式点名 |

`fields` 可用组：`core` / `basic` / `time` / `io` / `metadata` / `model` / `usage` /
`prompt` / `metrics` / `trace_context`（最后一个才带 `traceName`、`tags`）。

### 本次迁移踩到的坑

1. **镜像里根本没有 langfuse**：`backend/webapp/Dockerfile` 的 pip 列表漏了它，
   容器版 webapp 从来没上报过 trace（以前只有宿主机脚本能报）。已补 `langfuse>=5.2,<6`。
2. **healthcheck 探针失效**：v4 镜像换成 UBI 基础，Next 只监听容器 hostname
   （不是 `127.0.0.1`），且镜像里没有 `hostname` 命令。改为
   `wget -q --spider http://$$HOSTNAME:3000/api/public/health`。
3. **worker 刷 Redis socket timeout**：v4 自带 30s 看门狗，本机 Redis 实测 0.15ms
   却也误判（三十多个 BullMQ 阻塞连接抢事件循环）。设 `REDIS_SOCKET_TIMEOUT_MS=0`
   关掉，重启后日志归零。
4. **`/api/public/traces` 404**：不是坏了，是 v4 删了。探针脚本改用 v2 observations。

### 回滚

```bash
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml down
# 镜像变量改回 :3 / clickhouse-server:24.3
# 数据卷换成备份（chdata 从 .tgz 还原，PG 用 pg_restore）
```
回滚只在 v4 已经把数据写成新 schema 之前才无损；迁完再回退需要从备份整卷恢复。

---

## 十二、全量覆盖核查与三处断点修复（2026-11-30）

对整仓做了一次「不是看有没有 `tracer.` 字样，而是发一条真实请求再查 ClickHouse」的核查。

### 怎么查（v4 换了表，查错了会误判）

`observations` 是 v3 遗留表，v4 写的是 **`events_core`**。只看 `observations`
会得出「追踪三小时前就停了」的错误结论。

```bash
# 最新事件
docker exec p5-langfuse-clickhouse-1 clickhouse-client \
  --user clickhouse --password <pw> \
  --query "SELECT toString(start_time), type, name, trace_id
           FROM events_core ORDER BY start_time DESC LIMIT 20 FORMAT TSV"

# 按 trace 还原树
--query "SELECT name,type,parent_span_id FROM events_core
         WHERE trace_id='<id>' ORDER BY start_time FORMAT TSV"

# 今日各 span 计数
--query "SELECT name,type,count() FROM events_core
         WHERE toDate(start_time)=today() GROUP BY name,type ORDER BY 3 DESC"
```

`GET /api/public/traces` 在 v4 events_only 模式下直接 404，不要用它做健康判断；
`auth_check()` 返回 True 也只证明「key 能过鉴权」，不证明「数据落了库」。

### 核查结果：修前

| 链路 | 埋点 | 实测 |
|---|---|---|
| chat.stream → rag.retrieve → llm.stream_answer | 有 | ✅ 三级父子完整，同一 trace |
| docs.upload | 有 | ✅ |
| **rag.analyze_document（Celery）** | 有代码 | ❌ **独立成 trace，续接失败** |
| AgentFlow 10 节点 + llm.chat | 有 | ✅ |
| guardrails.output | 有 | ✅ |
| **MCP 7 个工具** | **无** | ❌ 调用后 `events_core` 零新增 |
| **图谱同步 / Wiki 构建** | **无** | ❌ 同上 |

### 三处修复

**1. worker 关掉了上报**（`docker-compose.showcase.yml`）

原来是 `LANGFUSE_TRACING: "0"`。改成与 webapp 一致的 host + 双 key + `PAYLOADS=0`。
验证：修复后上传一份文档，`docs.upload` 与 `rag.analyze_document` 落在同一条
trace（`46d2d8c7…`）里。

**2. 工具调用无埋点**（`backend/webapp/toolregistry.py`）

`execute()` 外面包一层 span，名带工具名（`tool.search_kb`）。**只记参数键名不记值**，
与 `LANGFUSE_PAYLOADS=0` 的口径一致；`obs.update` 整个包在 try 里，
埋点失败不能拖垮工具调用。

**3. 后台构建任务无埋点**（`backend/webapp/kb_routes.py`）

`start_job` 里进线程前抓 `tracer.current_trace_id()`，`run()` 里用
`tracer.span(..., trace_id=tid)` 续接。一处覆盖 `graph_sync` 与 `wiki_build`。

验证：一次 MCP 调用 + 一次图谱同步 → `events_core` 新增 3 条，
`tool.search_kb`(TOOL) / `tool.get_ticket_status`(TOOL) / `job.graph_sync`(CHAIN)。

### 顺带修的口径漂移

`backend/webapp/observability.py` 的 `PLUGINS` 能力矩阵里，`guardrails` 还写着
「未接入（设计项）/ 未做」，`agent_mcp` 还写着「架构预留」——两项实际都已落地
（前者见 `docs/content-safety/03-runtime-verification.md`，后者见本轮工具埋点验证）。
已改为「已落地（规则级）」「已落地（演示级）」，边界描述同步更新。

对应测试 `test_evaltest_read_endpoints` 原来硬编码断言状态集合包含
`{"已落地","架构预留","未做"}`，任何一项状态推进都会误报。已改为锁结构：
至少两种状态 + 每条必须有 `boundary`。

### 仍未覆盖（明确记账）

| 链路 | 现状 | 价值判断 |
|---|---|---|
| `backend/parsing/` 解析分步（PDF 提取 / 表格 / OCR） | 只有外层 `rag.analyze_document` | 中：定位慢文档时缺内部分段耗时 |
| `guardrails` 的 ingest / context / audit 三出口 | 只有 output 有 GUARDRAIL span | 中：安全事件目前只能靠 `safety_events` 表关联，串不进 trace |
| `kgraph` 抽取内部（实体 / 关系 / 写库） | 只有外层 `job.graph_sync` | 低：graph_sync 整体 2 秒，拆细收益小 |
| `queue` 排队与锁竞争 | 无 | 低：队列状态已有 `get_busy_state()` 与 Redis ZSET 可查 |
| 限流 / 预算闸门 | 走 `usage_events` 与 `rate_hits` 表 | 不需要：它们是账本不是链路 |

### 复跑口径

```powershell
$env:PYTHONPATH='C:\FinalProjectYeb\P5F 企业级知识库项目'
$env:LANGFUSE_TRACING='0'; $env:PARSING_OFFLINE='1'
$env:WEBAPP_DATABASE_URL='postgresql://kb:kb_demo_only@127.0.0.1:12505/kb'
& .\.venv\Scripts\python.exe -m pytest backend/webapp/tests agent/harness/guardrails/tests agent/graphs/agentflow/tests -q
# 362 passed
```

## 十三、2026-12-15 现状核查（v4 栈复起后）

### 起了什么

| 容器 | 镜像 | 宿主端口 |
|---|---|---|
| `p5-langfuse-langfuse-web-1` | `langfuse/langfuse:4`（v4.88.0 OSS） | `127.0.0.1:12795 → 3000` |
| `p5-langfuse-langfuse-worker-1` | `langfuse/langfuse-worker:4` | 无（容器内 3030） |
| `p5-langfuse-clickhouse-1` | `clickhouse-server:25.12` | `127.0.0.1:18123 → 8123` |
| `p5-langfuse-minio-1` | `minio/minio:latest` | `127.0.0.1:19005 → 9000`，控制台 `19015 → 9001` |

启动命令与 `.env.langfuse` 不变：

```powershell
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d
curl http://127.0.0.1:12795/api/public/health      # 200
```

### 怎么确认「真的有数据」

**不要**查 `traces` / `observations`——v4 这两个是迁移遗留表，新数据只写 `events_core`。
按下面三步查，任何一步有数就说明链路活着：

```bash
# 1) 最近 15 分钟的 span 类型分布
docker exec p5-langfuse-clickhouse-1 sh -c \
  'clickhouse-client --user $CLICKHOUSE_USER --password $CLICKHOUSE_PASSWORD \
   --query "SELECT type, count() FROM events_core WHERE start_time > now() - INTERVAL 15 MINUTE GROUP BY type FORMAT TSV"'

# 2) 按 trace 还原最近的树（看 trace_name 有没有抬头）
docker exec p5-langfuse-clickhouse-1 sh -c \
  'clickhouse-client --user $CLICKHOUSE_USER --password $CLICKHOUSE_PASSWORD \
   --query "SELECT trace_id, any(trace_name), count() FROM events_core WHERE start_time > now() - INTERVAL 30 MINUTE GROUP BY trace_id FORMAT TSV"'

# 3) UI：http://127.0.0.1:12795 → 项目 p5f-kb → Tracing（过去 1 天）
```

### 本轮实测（2026-12-15）

- 40 分钟内 132 条事件入库；根观测含 `chat.stream`（chain）与 `rag.retrieve`（retriever），
  子节点 `llm.stream_answer`（generation）带 token 与成本。
- 模型标签 `local:qwen4-35b-a3b-compact`，说明上报走的是本地 Strata 链路，不是云端渠道。
- webapp 启动日志出现 `[tracer] langfuse ready host=http://p5-langfuse-langfuse-web-1:3000`，
  `auth_check()` 通过；worker 侧同样注入，上传 → 解析不再断链。

### 两个别踩的坑

1. **`/api/public/traces` 在 v4 已下线**，返回的是一段「请升级到 OTel」的说明，不是空数据。
2. **旧表会骗人**：`traces` 表最新行停在 2026-11-30（v3→v4 迁移那天），查它会得出「最近两小时 0 行」，
   但事件流是活的。
