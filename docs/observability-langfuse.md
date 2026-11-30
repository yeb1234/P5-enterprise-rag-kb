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
| langfuse-web | UI + 写入 API | **1275** |
| langfuse-worker | 异步消费队列、写 ClickHouse | 无 |
| ClickHouse | trace / observation 事件表 | 8123 |
| MinIO | trace 原始 payload 与多模态文件 | 9002（控制台 9003） |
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
curl http://127.0.0.1:1275/api/public/health     # {"status":"OK","version":"3.x"}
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

父子关系靠 contextvar 自动挂：在 `chat.stream` 的 with 块里调 `rag.retrieve`，
后者自动成为子 observation，不需要手动传 parent_id。

### 默认不记正文

`LANGFUSE_PAYLOADS=0`（默认）时，observation 里只有计数与标识：

```json
{"question": "报销流程…", "conversation_id": "…", "model": "deepseek-v4.1-flash-1017"}
```

问题原文截断 200 字、检索只记命中数与文档名、生成只记 token 数。
要看全文时设 `LANGFUSE_PAYLOADS=1`，且只应在开发环境开——开了就等于把知识库正文
写进 ClickHouse。

## 五、代码结构

`webapp/tracer.py` 是唯一埋点入口，业务代码只调它，不直接 import langfuse：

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
