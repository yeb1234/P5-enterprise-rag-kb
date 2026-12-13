# 调试记录：踩过的坑与解法

> 只记「花时间才找出来」的问题。每条给**症状 / 根因 / 修法 / 怎么确认修好了**，
> 便于下次直接检索，不用从头猜。
>
> 时间范围：2026-11-29 ~ 11-30，`feat/manufacturing-fde` 分支上做
> LangGraph 编排、LangSmith 接入、Industrial-Instruction 端到端评测时踩到的。

## 一、可观测性：接了却「一点都不动」，以及为什么最终换成自托管

### 1.1 有 trace，但 Models / Tools 永远是 No model calls

**症状**：控制台 `p5f-agentflow` 项目里 `Trace count = 1`、`Tracing 7 minutes ago`
说明上报是通的，但 Models 一栏 `No model calls`、Tools 一栏 `No tool calls`。
看起来像 SDK 没接进去。

**根因**：两件事叠在一起。

1. LangGraph 的节点会被记成 `chain` 类型的 run，但节点内部**用 `http.client` 直接
   打裸 HTTP** 的模型调用、`rag.retrieve` 调用，LangSmith 完全看不见——它只认
   LangChain `Runnable` / `@traceable` 包过的东西。
2. 一次 `graph.invoke` 在 LangSmith 里**只算 1 条 trace**，下面的节点是挂在这条
   trace 下的 N 个 run。只跑过一次，所以 Trace count 就是 1，不是"没上报"。

**修法**：给三个真实依赖各套一层 `@traceable`，用 `run_type` 区分类型：

```python
try:
    from langsmith import traceable
except Exception:                      # 没装 langsmith 也要能跑
    def traceable(*_a, **_kw):
        def _wrap(fn):
            return fn
        return _wrap

@traceable(run_type="retriever", name="rag.retrieve")
def _real_retriever(query, top_k): ...

@traceable(run_type="llm", name="llm.chat")
def _real_generator(question, hits): ...

@traceable(run_type="tool", name="guardrails.output")
def _real_guard(text): ...
```

**怎么确认**：用 API 查，不看页面。

```python
Client().list_runs(project_name="p5f-agentflow", limit=100)
```

修好后类型分布变成 `{'chain': 44, 'tool': 3, 'llm': 1, 'retriever': 3}`，
`llm.chat success` 独立出现——四类 run 齐了才算真接上。

### 1.2 只设 `LANGCHAIN_*`，新版 SDK 静默不生效

**症状**：环境变量都设了，一条 trace 都不来，且没有任何报错。

**根因**：`langsmith 0.16` 起主推 `LANGSMITH_*` 前缀，`LANGCHAIN_*` 是旧名。
只设旧名时不会报错，就是不上报——这类"静默失效"排查成本最高。

**修法**：两套都写，互不覆盖。

```python
project = _env("LANGSMITH_PROJECT") or _env("LANGCHAIN_PROJECT", "p5f-agentflow")
os.environ.setdefault("LANGSMITH_TRACING", "true")
os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
os.environ.setdefault("LANGSMITH_PROJECT", project)
os.environ.setdefault("LANGCHAIN_PROJECT", project)
```

### 1.3 `list_runs` 的 limit 上限是 100

**症状**：`limit=500` 直接报 400 —— `Limit exceeds maximum allowed value of 100`。

**修法**：分页拉，别想着一次拿完。

### 1.4 LangGraph 的 PG checkpointer：连接被 GC 关掉

**症状**：`psycopg.OperationalError: the connection is closed`。

**根因**：`PostgresSaver.from_conn_string()` 返回的是**上下文管理器**。
写成 `PostgresSaver.from_conn_string(dsn).__enter__()` 取到 saver 后，
那个 CM 对象没有变量持有，被 GC 回收时顺手把连接关了。

**修法**：自己持连接，别让 CM 成为临时对象。

```python
conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=0,
                       row_factory=dict_row)
saver = PostgresSaver(conn)
```

顺带用 `AGENTFLOW_PG_SCHEMA=agentflow` + `SET search_path` 建独立 schema，
避免 checkpoint 表混进业务库的 `public`。

### 1.5 「接了」和「看得见」是两件事：主链路零埋点

**症状**：控制台有 4 条 trace、节点名也都在，但打开就是「啥都没有」，业务问答一条也看不到。

**根因**：上报机制一直是通的，问题在**覆盖面**。当时只有 `agent/graphs/agentflow/` 这条独立并行链路
埋了点，真正在跑的 `backend/webapp/routers_chat.py`（SSE 对话）、文档上传解析、检索调试
全部零埋点。再加上一次 `graph.invoke` 只算 1 条 trace（下面挂 N 个节点 run），
跑过两次就只剩两三条，看起来像「没动」。

**修法**：观测不需要把代码重构成状态图，给函数加埋点就能采集。真正需要 LangGraph 的
只是「有状态、要中断、要跨进程恢复」的流程。两条线分开处理：
- 主链路：`chat.stream` 包 SSE 全过程，内部 `rag.retrieve` / `llm.stream_answer` 自动成子节点；
- 上传解析：`docs.upload` + 后台 `rag.analyze_document` 各自成 trace（队列线程不继承上下文）。

**怎么确认**：跑一次真实对话，`/api/public/traces` 里能查到 `chat.stream`，且其下挂着
`rag.retrieve`(RETRIEVER) 与 `llm.stream_answer`(GENERATION)。

### 1.6 SaaS 方案与「数据不出厂」直接冲突 → Langfuse 自托管

**症状**：LangSmith 能用，但 trace 里带问题原文、检索片段、模型输出。

**根因**：不是配置问题，是**方向问题**。企业知识库的私有语料发到第三方机房，
和项目前提冲突。这类问题不该靠"少记点"缓解，应该换存储位置。

**修法**：Langfuse 自托管（PG + ClickHouse + MinIO + web + worker），全部 127.0.0.1。
硬约束：**v3 强制需要 ClickHouse 和 S3**，事件表在 CH、原始 payload 在对象存储，
PG 只存元数据，少一个都起不来——这是架构要求，不是性能选项。详见
`docs/production/observability-langfuse.md`。

**怎么确认**：`curl http://127.0.0.1:1275/api/public/health` 返回 OK，
且断网后历史 trace 仍能查。

### 1.7 Langfuse SDK 5.x 的 API 和文档里的不一样

**症状**：`client.api.trace.list(limit=3)` 报 `AttributeError: 'TraceClient' object has no attribute 'list'`。

**根因**：v3/v4 之后 SDK 走 OTEL，老的 `api.trace.*` 风格方法大量移除，
方法名是 `start_as_current_observation` / `start_observation` / `update_current_span`，
`observe` 装饰器的参数是 `as_type`（`generation|retriever|tool|chain|guardrail|...`）
而不是 LangSmith 的 `run_type`。

**修法**：先 `inspect.signature` 探真实接口再写代码，不要凭记忆。
查历史 trace 直接走 HTTP：`GET /api/public/traces?limit=N`，Basic Auth 用
`public_key:secret_key`。

**怎么确认**：`auth_check()` 返回 True，且 `GET /api/public/traces` 能列出刚发的 trace。

### 1.8 生成器被普通装饰器包住，耗时为 0、输出为空

**症状**：SSE 的生成段在控制台里耗时 0ms、没有 output，像没执行。

**根因**：普通装饰器的 `with span(...)` 在函数**返回生成器对象**时就退出了，
而真正的执行发生在之后迭代时。

**修法**：生成器用专门的 `traced_gen`——开头 `begin()`、`finally` 里 `end()`，
既覆盖正常迭代完，也覆盖「客户端断线导致 generator.close()」。

**怎么确认**：流式 observation 的耗时与 SSE 实际时长同量级，且 output 里有 token 数。

### 1.9 装饰器会把参数原样记走（含 UploadFile 与凭证）

**症状**：接了埋点后，trace 里出现整个上传文件对象、或者 `settings.get_all()` 里的 API key。

**根因**：`traceable` / `observe` 默认记录函数入参，它不知道哪些字段敏感。

**修法**：所有埋点函数都传裁剪函数，只算可外发的字段：

```python
@tracer.traced("chain", "docs.upload",
               inputs=lambda file, user=None: {"filename": getattr(file, "filename", None)},
               outputs=lambda r: {"doc_id": (r or {}).get("id")})
```

默认 `LANGFUSE_PAYLOADS=0`：问题截断 200 字、检索只记命中数与文档名、
生成只记 token 数。要全文才显式开，且只在开发环境开。

**怎么确认**：在 UI 里点开任意 observation，inputs/outputs 里没有原文与 key。

### 1.10 同一个函数被包两层，同名 observation 出现两次

**症状**：一条 trace 里 `rag.retrieve` 出现两次，耗时看起来翻倍。

**根因**：`webapp.rag.retrieve` 自己已经埋了 retriever observation，
`agent/graphs/agentflow/runner.py` 的 `_real_retriever` 又在外层包了一次。

**修法**：只在**没有自己埋点的边界**包一层。`rag.retrieve` 有埋点就不再包；
`llm.chat`、`guardrails.output` 打裸 HTTP / 直接调函数，才需要包。

**怎么确认**：一条 trace 里每个 observation 名只出现一次。

### 1.11 后台线程的 trace 和触发它的请求断成两条

**症状**：上传文档后，Langfuse 里有 `docs.upload` 和 `rag.analyze_document` 两条独立 trace，
看不出「谁触发的解析」。

**根因**：解析在 `threading.Thread` 里跑，线程不继承上传请求的 contextvar，
所以新建的 span 找不到父节点，Langfuse 只能给它开一条新 trace。

**修法**：把 trace_id 显式带过去。

```python
queue.enqueue(doc_id, file.filename, tracer.current_trace_id())   # 上传侧取
rag.analyze_document(doc_id, trace_id=trace_id)                   # 解析侧用
# 内部走 start_as_current_observation(trace_context={"trace_id": tid})
```

**怎么确认**：一条 trace 下同时出现 `docs.upload` 与 `rag.analyze_document`，
时间轴上能看到上传先结束、解析稍后开始。

### 1.12 ClickHouse 的 TTL 不接受 DateTime64

**症状**：`ALTER TABLE ... MODIFY TTL timestamp + INTERVAL 30 DAY DELETE` 报
`Code: 450. BAD_TTL_EXPRESSION: TTL expression result column should have DateTime
or Date type, but has DateTime64(3)`。

**根因**：Langfuse 的时间列是 `DateTime64(3)`，而 ClickHouse 24.3 要求 TTL 表达式
的结果列是 `DateTime`/`Date`。

**修法**：套一层转换。

```sql
ALTER TABLE default.traces MODIFY TTL toDateTime(timestamp) + INTERVAL 30 DAY DELETE;
```

**怎么确认**：`SHOW CREATE TABLE default.traces` 末尾出现
`TTL toDateTime(timestamp) + toIntervalDay(30)`。

额外提醒：这是 ALTER 上去的，不在 Langfuse 的 migration 里，`down -v` 重建卷后要重放。

## 二、数据库与容器

### 2.1 `.env` 里的端口连不通（55432 vs 5432）

**症状**：检索调用报错 → AgentFlow 直接走 `degraded` 分支，LangSmith 里
`rag.retrieve` 状态是 `error`。

**根因**：`.env` 写的是

```
WEBAPP_DATABASE_URL=postgresql://kb:kb_demo_only@127.0.0.1:55432/kb
WEBAPP_REDIS_URL=redis://127.0.0.1:56379/0
```

这是"项目号 5 + 原端口"的想法（5-5432 / 5-6379），但 compose 的默认映射是
**标准端口**（`127.0.0.1:${KB_PG_PORT:-5432}:5432`）。想法和配置没对齐。

**怎么确认**：

```bash
docker ps --format "{{.Names}}\t{{.Ports}}" | grep p5-
# p5-kb-infra-postgres-1  127.0.0.1:12505->5432/tcp
# p5-kb-infra-redis-1     127.0.0.1:12605->6379/tcp
```

**修法（临时）**：所有脚本显式覆盖，不改 `.env`（改了会影响主服务）。

```bash
WEBAPP_DATABASE_URL=postgresql://kb:kb_demo_only@127.0.0.1:12505/kb
```

**修法（根治，未做）**：要么把 compose 的 `KB_PG_PORT`/`KB_REDIS_PORT` 改成
55432/56379，要么把 `.env` 改回标准端口。**两边只能选一个**，
否则永远有第二个 55432。

### 2.2 `load_env()` 的优先级是「已存在优先」

`.env` 加载器只补「当前 `os.environ` 里不存在」的键：

```python
if k and k not in os.environ:
    os.environ[k] = v
```

所以临时换 key / 换 DSN 只需在**子进程启动前**设环境变量，不用改 `.env`。
这个特性救了很多次——评测脚本换模型全靠它。

## 三、模型调用

### 3.1 429 限流把失败写成了空记录

**症状**：跑到 100 题左右开始 `HTTP 429: User rate limit reached on requests per min`。
更麻烦的是，失败题被当成 `pred=[]` 写进了结果文件。

**根因**：脚本里 `except` 之后没有 `continue`，直接落盘了空预测。

**代价**：续跑时这些题在 `done` 字典里，会被跳过——**永久停留在"答错"状态**，
把准确率从 40% 白拉到 36%。

**修法**：

1. 退避重试 6 次，只对可恢复错误（429 / 5xx / 超时 / 连接错误）重试；
2. **失败题不落盘**，下次续跑自动重试。

```python
retryable = any(t in msg for t in ("429", "500", "502", "503", "504",
                                   "timed out", "Connection"))
if retryable and attempt < 5:
    time.sleep(min(2 ** attempt * 2, 30))
    continue
```

### 3.2 备用 key 不是同一家的，401 才知道

**症状**：被告知「限流就换这个 key」，换上后 `401 invalid API key`。

**根因**：那个 key 属于**官方 DeepSeek**（`api.deepseek.com`），
不是项目在用的 discovery 网关（`discovery-api.intern-ai.org.cn`）。
同一个模型名字，不同渠道，key 不通用。

**怎么快速判定**：探 `/models`，能列出来就是这家的。

```python
providers.probe_models("https://api.deepseek.com/v1", key)
# -> ['deepseek-flash', 'deepseek-v4-pro']
```

### 3.3 官方 DeepSeek：关掉思考反而吐推理片段

**症状**：`thinking_disabled=False` 时，`max_tokens=16` 的请求返回
`'We need answer only letter. Question Chinese'`——不是答案，是思考的开头。

**根因**：`max_tokens` 太小，被思考过程吃光了，正式答案还没开始生成就截断。

**修法**：**必须保持 `thinking_disabled=True`**（发 `{"thinking":{"type":"disabled"}}`）。
实测这个字段官方 API 接受，且能把 `reasoning_tokens` 压到 0。

代价是这类题只能靠"一次想对"，没有反思机会——但评测要的是稳定可复现，
不是单题最优，这个取舍是对的。

同一个根因在读图场景更隐蔽：`max_tokens=700` 传一张图，两个模型都返回
`finish_reason="length"`、`content` 为 **空**（`intern-s2` 甚至是 `null`），只有
`reasoning_content` 里写着「Y 轴标签 Voltage(V)、数值 3.5…」。看起来像"模型不会看图"，
实际是思考过程把预算吃光了，正文没轮到生成。显式关思考后立刻正常。

**排查口诀**：响应里 `content` 为空但 `reasoning_content` 有内容 → 先查 `max_tokens`
和思考开关，别急着怀疑模型能力。

### 3.4 换模型不要改 `.env`

评测要对比不同模型，改 `.env` 会污染主服务配置（`get_llm()` 从 settings 读）。
做法是脚本支持 `--llm-base / --llm-model / --llm-key`，直接构造 provider 绕开 settings：

```python
llm = providers.OpenAILikeLLMProvider(base, key, model, thinking_disabled=True)
```

### 3.5 缓存命中率恒为 0：动态内容放在了 prompt 开头

**症状**：`usage` 里 `cached_tokens` 一直是 0，或只命中可怜的两三百 token。

**根因**：DeepSeek 的上下文缓存是**前缀匹配**——从第 0 个 token 起必须逐字相同。
原设计 user 消息是 `用户问题：{question}\n\n【参考内容】…`，第一个字符每次都不一样，
从那里开始后面全部作废。能命中的只有 system 那几十个 token。

**修法**：三件事一起做。

1. 把不随问题变化的规则（回答原则、格式、边界）全部写进 **system**，实测约 256 token；
2. user 改顺序为「参考内容 → 问题」，问题放最末；
3. 流式请求开 `stream_options.include_usage`，并解析 `choices: []` 的纯 usage 块。

**怎么确认**：同问题连续问两次，第二次 `cached_tokens` 应该接近 `prompt_tokens`。

实测：同问题 0% → **99.3%**；新问题从 0 → 60–65%（短 prompt）、7.2%（3535 token 长 prompt）。
详见 `docs/production/prompt-caching.md`。

### 3.6 网关的缓存字段名和官方不一样

**症状**：接官方 DeepSeek 时命中率正常，换 discovery 网关后一直是 0。

**根因**：字段名不同，代码只认了一种。

| 供应商 | 字段 |
|---|---|
| 官方 DeepSeek | `usage.prompt_cache_hit_tokens` |
| OpenAI 兼容网关 | `usage.prompt_tokens_details.cached_tokens` |

**修法**：`providers.parse_usage()` 两个都读，谁有值用谁；都没有才记 0。
**不要估算**命中数——估算出来的命中率等于编数。

**怎么确认**：`SELECT prompt_tokens, cached_tokens FROM usage_events ORDER BY ts DESC LIMIT 5`，
`cached_tokens` 不是恒 0。

### 3.7 Langfuse 上 token 列空、成本恒为 0、trace 叫 Unnamed

**症状**：trace 有、耗时对、树能下钻，但 token 显示不了、成本 `$0`，列表里全是
`Unnamed trace`，点进去 Input/Output 是 null。问答完全正常。

**根因有三个，叠在一起**：

1. **取值取错了下标**。`stream_answer(question, retrieved, resume_from, state)` 里
   `state` 是第 4 个位置参数，埋点却写死 `a[2]`——拿到的是 `resume_from` 这个整数，
   `or {}` 之后永远是空字典。于是 `usage_details` 从来没被传过。
2. **Langfuse 不会自己算 token**。不传 `usage_details` 它就没有 token；不传
   `cost_details`、model 也没配价目，成本就是 0。这两项都不是「接上 SDK 就有」。
3. **trace 抬头来自 OTel 的 root span**。`chat.stream` 建在 StreamingResponse 的
   async 生成器里，父 span 不会被导出，于是它不算根，name / input / output 全空。

**修法**：

- 取值改成「关键字优先 + 按类型在位置参数里找」，不写死下标（`rag._gen_state`）；
- `traced_gen` 增加 `usage` / `cost` 取值函数，收尾时上报 `usage_details` /
  `cost_details`，命中缓存单列 `input_cached_tokens`；
- 抬头：v3 时代用 ingestion 发 `trace-create`（同 id upsert）补 name / input / output；
  **v4 起这条路已封**，改由 root span 的 `trace_name` 与自身 input/output 承担，见 3.8。

**别被 `$` 骗了**：Langfuse 的成本列符号写死 `$`，没有币种配置。把人民币直接塞进去，
`$0.0009` 会被读成美元。本项目改成 `cost_details` 报美元（汇率折算），
`metadata.cost_cny` 留人民币。

**怎么确认**：不要看截图，回 API 读数——

```powershell
.\.venv\Scripts\python.exe scripts\probe_langfuse_cost.py
```

四项（`usageDetails` / `costDetails` / trace 名 / trace IO）任一缺失就以非零码退出。

### 3.8 Langfuse v3 → v4：四处不报错、但会让人查半天的地方

**背景**：v4 是 observations-first 模型，写路径只剩 OTLP，服务端要求
ClickHouse ≥ 25.12、Python SDK ≥ 4.7.0。升级本身顺利，坑都在周边。

**1. 容器版 webapp 从来没上报过 trace**

`backend/webapp/Dockerfile` 的 pip 列表漏了 `langfuse`，启动日志只有一句
`[tracer] langfuse init skipped: ModuleNotFoundError`，之后一切正常——安静得像在报。
以前所有验证都是宿主机跑脚本，所以没人发现。判据：`docker logs kb-webapp | grep tracer`，
必须是 `langfuse ready`，`skipped` 就是没装。

**2. 容器一直 `health: starting`，但接口是通的**

v4 镜像换成 UBI 基础，两个变化叠在一起：Next 只监听**容器 hostname**（日志里
`Local: http://<容器ID>:3000`），探针却打 `127.0.0.1`；同时 UBI micro 里**没有
`hostname` 命令**，写 `$(hostname)` 会直接 `command not found`。修法是用 Docker
注入的环境变量：

```yaml
test: ["CMD-SHELL", "wget -q --spider http://$$HOSTNAME:3000/api/public/health || exit 1"]
```

**3. worker 每 2 分钟刷 150 条 Redis socket timeout**

报错原文 `Socket timeout. Expecting data, but didn't receive any in 30000ms`。
这是 **Langfuse 自己的 30s 连接看门狗**，不是 Redis 报的：本机 Redis 实测
`--latency` 0.15ms、无 bgsave、CPU 9.5%，照样触发——worker 同时开三十多个
BullMQ 阻塞连接，事件循环一被抢占就误判。官方变量关掉即可：

```yaml
REDIS_SOCKET_TIMEOUT_MS: "0"   # 自托管、Redis 在本机，关掉看门狗
```

重启 worker 后 error 归零。代价：真出现挂死连接时表现为「队列停止消费」而不是报错。

**4. `/api/public/traces` 404、`usageDetails` 字段「不存在」**

都不是故障：v4 删了 v1 的 traces / observations 读接口，只剩
`/api/public/v2/observations`；而且 v2 默认只返回 `core,basic` 两组字段，
不点名 `fields=usage,io,model,trace_context` 就看不到 token、成本、正文和 trace 名
——**表现为字段不存在，不是 null**，很容易误判成「数据没写进去」。

```bash
GET /api/public/v2/observations?limit=50&fields=core,basic,usage,io,model,metrics,trace_context
```

### 3.9 8765 的「模型不可用」是假的：密钥没进容器，401 被吞成静默降级

**现象**：`kb-webapp`（8765）照常返回 200、照常有回答，但每个 token 都挂
`{"degraded": true, "degrade_reason": "model_error"}`，正文是「模型服务暂时不可用，
已自动降级为本地拼接回答」。日志里一条 error 都没有。

**不是模型挂了。** 容器内直接调 provider 就能拿到真实异常：

```bash
docker exec -w /app -e PYTHONPATH=/app kb-webapp python -c "
from webapp import providers
p = providers.get_llm()
print(p.base_url)
print(list(p.stream('hi', [{'content':'x','title':'t'}], usage_sink={}, fit_meta={}))[:5])
"
# RuntimeError: LLM HTTP 401: {"error":{"message":"invalid API key", ...}}
```

根因是 `docker-compose.showcase.yml` 的 `webapp.environment` 里只写了：

```yaml
WEBAPP_LLM_PROVIDER: offline
WEBAPP_EMBEDDING_PROVIDER: offline
WEBAPP_RERANK_PROVIDER: off
```

**`DISCOVERY_API_KEY` / `WEBAPP_EMBEDDING_API_KEY` 从没进过容器**，
`os.environ.get("DISCOVERY_API_KEY", "")` 拿到空串 → 请求 401 →
`rag.stream_answer` 的 `except Exception` 把它转成 `model_error` 降级。
这个降级是**设计要的**（不中断 SSE），但它把「配置错」和「模型临时抖动」
混成了同一个信号，排查时会被误导成「网关挂了」。

同时 `offline` 的 embedding 是 `OfflineEmbeddingProvider`——**它不产出任何向量**，
检索静默退化成 `lexical_gate` 一条腿，`/api/search/preview` 里 `embedding=offline-lexical`。

**修法**（已落 `docker-compose.showcase.yml`）：

1. provider 改 `${VAR:-discovery}`，密钥显式 `${DISCOVERY_API_KEY}` 透传；
2. **不要图省事加 `env_file: .env`**：`.env` 里的 `WEBAPP_DATABASE_URL` / `LANGFUSE_HOST`
   都写的是 `127.0.0.1`，在容器里指向容器自己。DB / Neo4j / Langfuse 三项必须在
   compose 内用服务别名覆盖（`kb-pg` / `p5-kb-infra-neo4j-1` / `p5-langfuse-langfuse-web-1`）；
3. 容器此前是手工 `docker run` 起的、没有 compose 标签，`up -d` 会报
   `Conflict. The container name "/kb-webapp" is already in use`，先 `docker rm -f kb-webapp`
   （数据在 `kb-webapp-data` 卷，删容器不动它）。

**验收要看这五项，而不是「有没有回答」**：

```bash
GET /api/search/preview?q=性能&top_k=6
# retrieval_mode = hybrid: lexical_gate + pgvector(BAAI/bge-m3)
# embedding      = external:BAAI/bge-m3
# rerank         = applied:external        （margin 大时会 skipped:margin=0.0xx，属正常）
# generator      = deepseek-v4.1-flash-1017
# degraded       = false
```

再跑一次 `/api/chat/stream`，token 上应是 `degraded:false` 且正文带 `[参考 N]`。

**顺带两条口径**：`rerank=skipped:margin=0.050` 不是没生效，是自适应重排判定
top1 已经领先够多、不必再花一次外部调用；首包 60s 只出现在容器重建后的第一次
（TLS 握手 + 连接池冷启动），稳态首包 8.6s。

## 四、评测数据：22% 的题被自己的解析器判了零分

这一段是整轮里最值得记的——**第一次跑出来的 36.2% 是假的**。

### 4.1 选项分隔符有三种写法

**症状**：1,000 题里有 122 题解析出的选项数为 0，这些题全被记成答错。

**根因**：这批语料的选项写法不统一：

```
A. The output remains ...        ← 点号
A temperature B flow C ...       ← 空格（无分隔符）
P) vibration                     ← 右括号，且从 P 开始
```

第一版正则只认 `[A-F]\.\s`，遇到后两种直接返回空选项列表。
模型其实答对了，是评测器读不懂题。

**修法**：不靠固定分隔符，改成按 **A、B、C… 连续递增**找边界。

```python
for code in range(ord("A"), ord("Z") + 1):
    ch = chr(code)
    m = re.compile(r"(?<=\s)" + ch + r"[.)]?\s").search(tail, pos)
    if not m:
        break
    bounds.append((m.start(), m.end()))
    pos = m.end()
```

**为什么要求递增**：选项正文里会出现大写字母，比如
`A. S, K, T, and C`、`EKM-B (Through Hole, ...)`。
只按"空格+大写字母+空格"切会把这些误当分隔符；要求 A→B→C 连续就不会跑偏。

**效果**：有效题从 778 升到 877，准确率从 36.2% 升到 40.6%（+4.4pt）。
**这 4.4pt 不是模型变强了，是评测器修好了。**

### 4.2 gold 里混进了选项正文的大写字母

**症状**：`[297]` 的 gold 是 `['S','K','T','C']`，但这题只有 A–E 五个选项。

**根因**：正确答案是 A，选项 A 的正文是「S, K, T, and C」（指安全距离公式里的四个量）。
数据生成时把正文里的字母当成了答案。

`[179]` 同类：gold `['Q','T']`，实际只有一个正确项。

**修法**：清洗时校验 `gold ⊆ 该题选项字母集`，不满足的剔除并计数。
本题库只污染 1 题（另 1 题因选项解析失败先被剔了），但**校验必须做**——
不然永远不知道自己错在哪。

### 4.3 数据残缺：题干根本没有选项

`[6]` 这类题只有设问和条件，`Options:` 后面是空的。共 122 题（含在 4.1 的统计里）。
**剔除，不要算错。**

> 剔除 123 题、保留 877 题，比"硬凑 1,000 题分母"诚实。
> 报告里必须写清剔了多少、为什么剔。

### 4.4 原始语料 990MB，99% 是 base64 图片

**症状**：下载下来 990MB，单页最大 5,090,002 字符，p90 400KB。

**根因**：Markdown 里内联了页面的 base64 图片。直接向量化，成本和噪声都会失控。

**修法**：落盘前剥掉 base64，990MB → 13.3MB，页面中位数从 7,481 字符回到 1,732，
保留 7,495/7,525 页。

### 4.5 `np.memmap` 落的是裸二进制，不能用 `np.load`

**症状**：`np.load("chunk_vectors.npy")` 报格式错。

**根因**：文件是 `np.memmap` 直接写的裸 float32，**没有 `.npy` 头**。

**修法**：按已知形状手动构造。

```python
vecs = np.memmap(path, dtype="float32", mode="r", shape=(23617, 1024))
```

形状从 `embed_progress.json` 读（`{"done": 23617, "dim": 1024}`），别硬编码。

### 4.6 HuggingFace 直连 SSL 失败

**修法**：`export HF_ENDPOINT=https://hf-mirror.com`。国内环境必须。

### 4.7 题型和答案类型错配，把 16 题全判成错

**症状**：图片读图评测里，"数值/尺寸"类 16 题全错（0%），而"型号"类 6/9 对（67%）。

**根因**：题面统一问「这张图里出现的型号或料号是什么？」，但 gold 里塞的是 `0.177`、
`120MM`、`1.5MIN` 这类数值。一张工程图上有十几个数字，模型无论挑哪个都算错——
问题不在读图能力，在题型。

**修法**：按答案类型分题型。型号问「料号是什么」，数值问「某部位标注的公差/尺寸是多少」。
**造题脚本必须校验「答案类型」与「问法」一致**，否则会得到一批看起来很差、实际是
被自己的题面坑掉的数据。

### 4.8 模板化问题测不出检索

**症状**：25 道题问的是同一句话，页面正文索引和图片描述索引跑出来 H@1 都是 4%、
H@5 都是 20%，两组指标一模一样。

**根因**：问题里不含任何实体信息，检索器面对 25 个几乎相同的查询，排名接近随机。
此处还有个反向教训：**一开始以为"两组指标相同 = 代码有 bug"，其实向量确实不同
（平均绝对差 0.023）、排名分布也确实不同，只是 25 题刚好都落在 1/3/5 这个分布上**。
小样本下不能凭"看起来太巧"就断定是 bug，要去看逐条 rank。

**根本矛盾**："图依赖"要求答案只在图上，问题就不能泄露图里的信息；问题不泄露信息，
就没有可用于检索的线索。要测检索，问题必须是人工写的自然问法。

## 五、测试工程

### 5.1 一次传 13 个测试目录会挂

**症状**：`pytest webapp backend knowledge ...` 报
`ModuleNotFoundError: No module named 'tests.xxx'`。

**根因**：多个子项目各有 `tests/` 目录（且都是包），一次收集会因同名包冲突串味。

**修法**：**逐套件独立进程跑**，一个套件一个 `pytest` 调用。
全量 13 套 509 项，只能这样统计。

## 六、一条共性

这一轮踩的坑，**代价最高的都不是"报错"，而是"没报错"**：

- 只设旧前缀的 LangSmith → 不上报，不报错
- `except` 后没 `continue` → 失败写成空记录，不报错
- 解析器读不出选项 → 返回空列表，不报错
- `.env` 端口写错 → 只在真正查库时才炸，而且被上层 `degraded` 兜住，看起来像"检索没结果"

对应的做法只有一条：**每个环节都要有独立的、能被查询的产物**。
LangSmith 用 `list_runs` 查类型分布，评测用逐题落盘的结果文件查 `pred` 是否为空，
数据用有效题数查剔除率。只看最终那个百分比，永远不知道它是怎么来的。
