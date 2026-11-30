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

## 七、已知限制

- **不是生产级高可用**：单机四容器，ClickHouse 单副本，挂了就是挂了。
  真要上生产得配 CH 集群与对象存储冗余；
- **trace 体积**：问答量大的时候 ClickHouse 增长很快，目前没配 TTL；
- **文档上传与解析是两条 trace**：解析在队列线程里跑，没有继承上传请求的 trace_id。
  要串起来得传 `trace_context`，暂未做。
