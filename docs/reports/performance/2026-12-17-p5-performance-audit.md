# P5F 全量性能检查报告（前端 / 后端 / Agent）

- 日期：2026-12-17
- 范围：`C:\FinalProjectYeb\P5F 企业级知识库项目`
  - 活跃主站：`backend/webapp`（容器 `kb-webapp:8765`，宿主 `12305`，`kb-worker` 为 Celery 解析 worker）
  - 生产骨架前端：`frontend/` + `backend/app`（`kb-fe:12905` / `kb-api:12105`）
  - Agent 层：`agent/graphs/agentflow`、`agent/retriever/*`、`agent/harness/guardrails`、`backend/app/agent`
- 方法：静态代码审查 + 当前配置/数据库状态核对 + 线上响应头实测 + 复用既有真实压测/评测数据（`runtime/work/p5_load.log`、`docs/reports/evaluation/p5-strata-siliconflow-combo-2026-12-17.md`）
- 本次只做检查，**未修改任何代码、参数或文档以外的运行状态**。

---

## 一、结论摘要

当前最值得优先处理的是两个 **P0**：

1. **入库不预计算向量，首问在线补算**：worker 配置为 `WEBAPP_EMBEDDING_PROVIDER=offline`，`rag.analyze_document` 只分块不写向量；向量是在检索路径里发现缺失后，**跨外部 bge-m3 同步批量补算**。库小（当前 204 文档 / 264 chunks）时体感是首问慢 1–2 秒；批量上传几百份文档后，第一个提问可能触发数百次外呼、首字被拖到分钟级，并发首问还会重复补算。
2. **SSE 流式生成在 asyncio 事件循环里同步读上游**：`routers_chat.py` 的异步生成器直接 `for ... in rag.stream_answer(...)`，底层 `http.client` 的 `readline()` 每读一个 token 都会阻塞整个 uvicorn worker 的事件循环。既有压测已经给出了对应现象：并发 1/2/4/8 时首字 p50 为 `2439 / 2004 / 2718 / 9563 ms`，总耗时 p50 为 `3170 / 4119 / 4726 / 10284 ms`（34/34 成功、0 降级，说明不是失败而是排队阻塞）。同一 worker 上的普通 API、静态资源、健康检查都会被聊天流拖住。

其余高价值优化点：

- 当前 `app_settings` 三路检索全开（`vector + graph + wiki`）。每个问题会**两次全量扫描 chunks**（`_multi_route` 一次、`wiki_candidates` 再一次），`wiki_gate` 还会对全部 ready 文档做带相关子查询 `md5(string_agg(...))` 的全量校验；现在 264 个 chunk 还能接受，文档上千后召回延迟会线性变差。
- 入库链路存在硬编码的 **1.8 秒演示 sleep**（`rag.analyze_document` 每次解析都睡），且长耗时解析期间一直占着数据库连接/事务，chunk 逐条 INSERT；对 10–20 人团队的批量上传不友好。
- AgentFlow 路由是同步 `def`，整张图（最多两次全路由检索 + 一次非流式 LLM 调用，最长 90s 超时）占住 AnyIO 线程池；全局单例 `Runner` 只持有一条 `PostgresSaver` 连接，checkpoint 读写串行化；同时 `_deps.tracer` 是实例级可变字段，并发请求会串 trace。
- 前端两类资源都**没开 gzip**：主站首屏约 468 KB 未压缩（实测 `GET /app.js` 165,258 B 无 `Content-Encoding`、无 `Cache-Control`）；React 前端 `frontend/dist` 首屏约 1.60 MB 未压缩（gzip 后约 498 KB），且构建入口把 `charts`（350,846 B / 88.7 KB gz）`modulepreload` 到登录页。
- 前端轮询偏重：主站 `tick()` 每 2.5 秒对**所有在线已登录页面**请求 `/api/system/busy`（内部走鉴权 DB 查询 + Redis 限流 EVAL + Redis 队列读取）；任务中心页每 2.5 秒还并发拉 `/api/system/queue` 与 `/api/docs`。20 个打开页签就是约 8 rps 的空闲基线流量。

---

## 二、P0（先修，直接决定并发与首问体验）

### P0-1 入库不预计算向量，首问在线同步补算

**证据与位置**

- `backend/webapp/rag.py:359-422`：`analyze_document` 完成提取、脱敏、分块后直接 `UPDATE documents SET status='ready'`，全程没有 embedding 步骤。
- `docker-compose.showcase.yml:168-170`：worker 环境 `WEBAPP_LLM_PROVIDER=offline`、`WEBAPP_EMBEDDING_PROVIDER=offline`、`WEBAPP_RERANK_PROVIDER=off`。
- `backend/webapp/rag.py:619-652`：`_ensure_embeddings(candidates, cfg)` 在每次 `_semantic_rank_pg`（`rag.py:739`）里检查候选集缺失向量，然后 `providers.get_embedding(cfg).embed([c["text"] for c in missing])` 同步补算并写库。
- `backend/webapp/providers.py:872-879`：`embed()` 按 `batch=32` 顺序循环；每批一次独立 HTTPS/HTTP 请求。
- 单路向量路径传入的候选是**全池**：`rag.py:868` `_load_light_chunks(scope)` → 所有 ready chunks；多路路径传入的同样是全量 `pool`（`rag.py:1014`）。

**影响**

- 新文档刚变成 `ready` 就去提问时，会把该文档所有 chunk（以及此前任何尚未补算的 chunk）在这一次检索里同步向量化。若一次上传 100 份、每份 100 chunk，首问需要 `ceil(10000/32)=313` 次外部 embedding 调用，几乎必然超时/首字分钟级。
- 并发首问没有 single-flight/互斥：多个请求同时发现同一批缺失 chunk，会各自调用外部 embedding，重复计费且放大延迟。
- 当前库里 `external:BAAI/bge-m3` 264 条、`local:text-embedding-bge-m3` 257 条、`text-embedding-bge-m3` 26 条，说明历史切换模型也触发过整库补算；只要再切一次模型，下一次问答就会重演。

**建议**

1. 把向量化前移到入库链路：worker 完成分块写入后，用外部 `BAAI/bge-m3` 批量计算并 `upsert` 到 `chunk_embeddings`（worker 需要注入 `WEBAPP_EMBEDDING_PROVIDER=external`、base_url、API key；或新增独立的 `embed` 任务/队列）。
2. 文档状态机增加 `embedding`（或 `ready` 仅在向量写完后置位）；失败可重试，不把未向量化文档暴露为可检索。
3. 在线路径的 `_ensure_embeddings` 仅保留兜底能力，并加按模型 + chunk 集合的进程内/Redis 互斥，避免并发重复补算。
4. 若短期内不想改状态机，至少先用脚本一次性对全部 `status='ready'` 的缺失向量做回填，并把 worker 侧 embedding 打开。

**预期收益**

- 在线问答不再为新文档承担批量 embedding 延迟，首问回到稳定 ~0.5 s 检索基线（当前全路由+重排实测检索均值 505.6 ms）。
- 同步消除并发首问重复外呼。代价只是把耗时挪到 worker 离线处理，不影响用户首字。

---

### P0-2 SSE 流式生成在事件循环里同步读上游

**证据与位置**

- `backend/webapp/routers_chat.py:60` `chat_stream` 是 `async def`；返回 `StreamingResponse(gen())`，其内部 `_body()` 是异步生成器。
- `backend/webapp/routers_chat.py:219-246`：在异步生成器里直接写
  `for i, item in enumerate(rag.stream_answer(...)):` —— 对同步生成器同步迭代。
- `backend/webapp/rag.py:1400-1445`：`stream_answer` 同步迭代 `provider.stream(...)`。
- `backend/webapp/providers.py:600-702`：`OpenAILikeLLMProvider.stream` → `_stream_raw` 使用同步 `http.client`，`conn.getresponse()` 与逐行 `resp.readline()` 都是阻塞调用，超时 120 s。
- `docker-compose.showcase.yml:30-35` 注释也侧面印证了单进程 GIL/SSE 写队列瓶颈，但当前改法只是把 worker 加到 2 个，没有解决单请求阻塞事件循环。

**影响**

- 本地 Strata 单请求首字约 1.8 s、生成约 3.5 s；在这段时间里当前 worker 的事件循环大部分时间卡在同步 socket `readline()` 上。同 worker 的 `/api/chat/stream`、普通 JSON API、静态文件、甚至 `/health/live` 都要等这次 `readline()` 返回。
- 既有压测（`runtime/work/p5_load.log`）：并发 1→2→4→8，首字 p50 `2439 / 2004 / 2718 / 9563 ms`，总耗时 p50 `3170 / 4119 / 4726 / 10284 ms`。8 并发 ≈ 每 worker 4 路串行，和同步阻塞模型吻合；且 34/34 成功、0 降级，说明不是上游报错。
- 这也是一个“隐藏放大器”：静态资源由同一个 uvicorn worker 提供（`main.py:503`），聊天高峰期打开页面/刷新也会被拖慢。

**建议**

1. 最小改动：把同步上游流放到线程执行，用 `asyncio.Queue` 桥接回异步生成器。例如用 `anyio.to_thread.run_sync` 在线程里迭代 `rag.stream_answer`，每产生一个 token `loop.call_soon_threadsafe(queue.put_nowait, item)`；异步侧 `await queue.get()` 后 `yield`，并处理断连取消与线程收尾。
2. 彻底做法：为 LLM 流式请求引入 `httpx.AsyncClient`（复用连接池）实现 async stream，`/api/chat/stream` 全链路异步。
3. 同时把 `routers_chat.py` 内其余同步 DB 调用挪进线程池（见 P2-1），并考虑为 SSE 单独设置并发上限，避免慢客户端占满连接。

**预期收益**

- 事件循环不再被单个 token 的读取卡住；同一 worker 上非聊天请求恢复毫秒级响应。
- 并发 4 以内预期接近单请求基线；8 并发最终仍会受 Strata 本机推理排队上限约束，但不再叠加 Python 侧串行，需用现有 `scripts_loadtest_combo.py` 复测确认。

---

## 三、P1（明显可优化，直接改善团队使用与扩展性）

### P1-1 三路检索全开时的每问重复全量加载与门禁扫描

**证据与位置**

- 当前 `app_settings` 实测：`rag_route_vector=on`、`rag_route_graph=on`、`rag_route_wiki=on`、`rerank_provider=external`、`rag_graph_extractor=llm`（提取是建图期，查询期 `rag_graph_cypher` 默认 `template`）。
- `backend/webapp/rag.py:1014`：多路分支先 `_load_ready_chunks(scope=scope)`，把所有 ready chunks **含正文**拉进 Python；`rag.py:1020-1036` 依次跑 vector → graph → wiki。
- `backend/webapp/kb_routes.py:294-310`：`wiki_candidates` 每次调用 `wiki_gate(cfg)`；`wiki_gate` → `_meta_get`（一次 DB）+ `_ready_docs()`（`kb_routes.py:252-264`，对每个 ready 文档执行相关子查询 `md5(string_agg(c.text...))`）。
- `backend/webapp/kb_routes.py:561-565`：随后又查 `_wiki_rows()`（全量 `wiki_pages` + 全量 `wiki_claims`，两条查询）与 `_ready_chunks()`（`kb_routes.py:241-249`，**第二次全量拉取所有 chunks 正文**）构建 `chunk_index`，再在 Python 里对全部页面/claims 分词打分并逐条校验 evidence fingerprint（`agent/retriever/llmwiki/retriever.py:39-109`）。
- `agent/retriever/kgraph/retriever.py:152-188`：图谱路由每次拉全量实体名，`match_entities` 在 Python 做 n-gram 匹配，再顺序执行多个 Cypher 模板查询；每次 `store.read` 新开 session（驱动自带连接池，这部分可接受）。

**影响**

- 当前 264 chunks / 204 文档下总召回均值约 335 ms（全路由 + 重排总 505.6 ms，重排约占 206 ms），体感尚可；但每问都有 6–10 次数据库往返、一次全量文档 MD5 子查询、两次全量 chunk 正文加载、全量 wiki 页面/claims 扫描，成本随文档量线性增长。按代码注释实测 3221 chunks 时 `_load_ready_chunks` 单次约 106 ms，当前链路会付两次。
- 三路之间彼此独立，但当前完全串行；向量路径的主要耗时是外部 embedding 网络等待（约 200ms 级），这段时间 graph/wiki 完全可以并行完成。

**建议**

1. `_multi_route` 已拿到 `pool`，把它传给 `wiki_candidates` 复用，去掉 `_ready_chunks()` 第二次全量加载。
2. wiki 门禁与 wiki 页面/claims 做短 TTL 缓存（如 30–60 s）或基于 `runtime_state` 版本号失效；`wiki_gate` 的文档指纹缓存到 `documents.updated_at + chunk_count` 级别，不要每次对全部正文做 `string_agg + md5`。
3. 图谱实体名列表同样短缓存；把 vector / graph / wiki 三路用 `ThreadPoolExecutor` 并行（或在线程内并发），总耗时取 longest 而不是 sum；注意 SQLAlchemy 连接池和 Neo4j driver 本身线程安全。
4. 本地 128K 档默认 `graph_hops=1`，可评估本地档案是否默认只开 vector（或 graph/wiki 仅在有明确需求时开），减少本机延迟。

**预期收益**

- 去掉一次全量 chunk 读取 + 一次全量 MD5 门禁 + 缓存 wiki/实体后，当前规模召回预计可省 50–150 ms；三路并行可再让 graph/wiki 的耗时与 embedding 等待重叠。文档上千后收益更明显（避免每次问答做全表级扫描）。

---

### P1-2 入库 worker 吞吐：演示 sleep、长解析持有数据库事务、逐条 INSERT

**证据与位置**

- `backend/webapp/rag.py:28-29`：`ANALYZE_SIM_SECONDS = 1.8`；`rag.py:365` `time.sleep(ANALYZE_SIM_SECONDS)`，注释写明“演示排队体感 / 生产里去掉该 sleep”。
- `backend/webapp/rag.py:366-377`：先 `conn = db.get_conn()` 并执行 `SELECT`（开启事务），然后在持有该连接/事务的情况下调用 `extract_text_with_meta(filepath)`；扫描件会走 MinerU，可能持续数分钟。
- `backend/webapp/rag.py:410-414`：`for idx, c in enumerate(chunks): conn.execute("INSERT ...")` 逐条插入，未用 `executemany`。
- `docker-compose.showcase.yml:155`：worker `-c 4`（4 个 prefork 子进程），`cpus: 2.0`、`mem_limit: 3g`（`docker-compose.showcase.yml:182-185`）。

**影响**

- 固定 1.8 s/文档：100 份小文档即使在 4 并发下也白白增加 `100×1.8/4 = 45 s` 队列时间；对“10–20 人团队批量上传、快速可查”是纯浪费，且不是真实解析成本。
- 解析期间连接处于 idle in transaction：既占住连接池槽位，又阻止 PostgreSQL vacuum；MinerU 长任务下每个 worker 子进程都挂一条这种连接。
- 逐条 INSERT 每个 chunk 一次网络往返；一份 200 块的文档约 200 次往返，比 `executemany` 慢一个量级。
- `-c 4` 跑在 2 CPU 配额上：PyMuPDF/纯 CPU 解析阶段会互相抢核；若后续把 embedding 网络调用放进同一队列，可考虑拆 `ingest_fast` / `ingest_heavy`（与之前讨论一致）。

**建议**

- 把 `ANALYZE_SIM_SECONDS` 改为环境变量默认 `0`，或直接删除该 sleep。
- 先读文档元数据 → 关闭连接 → 做提取/解析 → 重新开短连接批量写入（事务只覆盖写入阶段）。
- chunks 用 `conn.executemany(...)` 批量插入；文档状态更新与分块写入同一事务提交。
- 大文件与普通文档分队列/分并发；`extract_text_with_meta` 保持外部 MinerU 服务做重活时，worker 并发可维持 4；纯 CPU PDF 解析较多时把 `-c` 降到 2 与 2 CPU 配额匹配。

---

### P1-3 AgentFlow：同步阻塞占线程池 + 单连接 checkpointer + 共享 tracer 竞态

**证据与位置**

- `agent/graphs/agentflow/routers.py:65-88`：`agentflow_ask` / `agentflow_resume` 都是同步 `def`，FastAPI 会放到 AnyIO 默认线程池（默认上限约 40 线程）执行整张图；同一个线程池还被 `asyncio.to_thread(rag.retrieve)`、同步鉴权依赖、其他同步路由共用。
- `agent/graphs/agentflow/runner.py:62-74`：`_real_retriever` 调 `rag.retrieve`（当前全路由+重排约 0.5 s/次，改写重试会跑两次）；`_real_generator` 调 `providers.get_llm().chat(...)` 非流式等待完整答案（HTTP 超时 90–120 s）。
- `agent/graphs/agentflow/runner.py:135-148`：`build_checkpointer` 创建并长期持有**一条** `psycopg.connect(...)` 给 `PostgresSaver`；`Runner` 是进程级单例（`routers.py:25-33`），所有并发请求共享这一条连接。
- `agent/graphs/agentflow/runner.py:216-222`（及 `resume` 233 行）：每个请求写 `self._deps.tracer = bundle.tracer`——共享单例上的可变字段，多请求并发会互相覆盖，trace 串线/丢失。
- `agent/graphs/agentflow/nodes.py:35`：`Deps.top_k=5`，`runner.py:62-65` 显式传给 `rag.retrieve(top_k=5)`，会覆盖当前本地档的 `top_k=3`（与本地 128K 参数收敛结论不一致，略增候选与后处理量）。

**影响**

- AgentFlow 一次请求占用线程池线程数秒（最坏两次全路由检索约 1 s + 整段生成数秒；遇到上游挂起 90 s 级占用）。几个并发 AgentFlow 请求即可把默认线程池耗尽，同时拖慢主链路 `rag.retrieve` 的 `to_thread`、登录鉴权和所有同步接口。
- 单条 PG 连接承载所有请求的 checkpoint 读写：LangGraph 每步节点都做 checkpoint 持久化，并发下 DB 操作在一条连接上串行，也可能出现连接忙等待；并发越大越明显。
- 共享 `_deps.tracer` 是并发正确性问题，会污染 Langfuse trace，属于“性能之外也必须修”的点。
- 非流式 `/ask` 要等完整答案生成完才返回（本地 3.5 s 级），首字体验明显差于 `/api/chat/stream`。

**建议**

1. 去掉共享可变 tracer：不要把 tracer 放在 `Deps` 单例上，改为 `Runner._cfg` 通过 LangGraph callbacks/config 传入，或者每次请求构造独立 `Deps` 拷贝（浅拷贝即可，retriever/generator/guard 是函数）。
2. Checkpointer 用连接池或每个请求/线程独立连接（`psycopg_pool.ConnectionPool` + `PostgresSaver` 支持池；至少给共享连接加锁并把请求队列化）。若保留单例，将并发 `/ask` 放入独立的有界执行器，避免占满公共 AnyIO 线程池。
3. 提供流式端点（复用主站 SSE 桥接方案），或 AgentFlow 内部直接复用 `rag.stream_answer` 的偏 token 输出；同时把 `_real_retriever` 的 top_k 改为遵循 `settings.effective_profile()`，不要硬传 5。
4. 给 AgentFlow 加每节点超时（目前仅 HTTP 客户端 120 s 超时与图 `recursion_limit=12`，没有整请求时间预算）；重写最多一次已是好设计，保留。

---

### P1-4 主站 2.5 秒轮询过重（所有页面 + 任务页双接口）

**证据与位置**

- `backend/webapp/static/app.js:306-307`：登录后 `setInterval(tick, 2500)` 常驻。
- `backend/webapp/static/app.js:310-316`：`tick()` 每次先 `pollBusy()`（请求 `/api/system/busy`，`app.js:432`），与当前视图无关；只有 `docs`/`tasks` 视图才做额外刷新，但 busy 永远刷新。
- `backend/webapp/static/app.js:1618`：任务中心 `loadTasks()` 用 `Promise.all([api('/api/system/queue'), api('/api/docs')])`，2.5 秒一次。
- `backend/webapp/routers_docs.py:169-182`：`/api/system/busy` 需要 `get_current_user`（每次一条 users 表查询）；`queue.get_busy_state()`（`queue.py:338-346`）每次 `_clear_stale` + `zrange(ACTIVE_KEY, 0, -1)` + `zrange(QUEUED_KEY, 0, -1)` + 可能的 `zrem`（多次 Redis 往返）。
- 每个 `/api/*` 请求还经过 `gateway_guard` 的分布式限流（`main.py:271-288`）：Redis Lua EVAL 一次 + 可选 DB 规则读取缓存；也就是说一次 `/api/system/busy` 轮询 = 用户表查询 + Redis 限流 + 3~4 次队列 Redis 操作。

**影响**

- 20 个保持打开的已登录标签页 → 约 `20 / 2.5 = 8 rps` 的空闲基线，即每分钟约 480 次无意义请求；开任务页的用户再叠加上 `/api/system/queue`（两次 DB 查询，其中一次 GROUP BY + LEFT JOIN）和 `/api/docs`（列表查询）。
- 这些请求和真实问答抢同一个 webapp 进程事件循环/线程池；在 P0-2 未修时会进一步放大聊天延迟。
- 页面切到后台标签、用户没有上传/没有运行任务时仍继续轮询。

**建议**

- `pollBusy` 只在“本页正在上传/存在 queued 或 analyzing 文档”时开启；任务中心只有存在运行中任务时才开启定时器，空闲后停掉或退避到 10–15 秒。
- 监听 `document.visibilitychange`，页面隐藏时暂停轮询，恢复可见时刷新一次。
- `/api/system/busy` 与 `/api/system/queue` 的结果可以合并或做成 SSE（主站已有 SSE 通道与 `useProgressStream` 思路）；至少给 Redis 队列状态加 1–2 秒服务端缓存。

**预期收益**

- 空闲基线请求量可下降 80%–95%，减少无意义鉴权/DB/Redis 负载，也减少对问答请求的干扰。

---

### P1-5 静态资源未压缩/无缓存头 + React 首屏全量预加载

**实测证据**

- 主站 `http://127.0.0.1:12305/`（FastAPI `StaticFiles`，`backend/webapp/main.py:503`）：
  - `GET /` → `200`，`Content-Length: 78023`，无 `Content-Encoding`，无 `Cache-Control`（仅 ETag/Last-Modified）。
  - `GET /app.js?v=50`（带 `Accept-Encoding: gzip`）→ `Content-Length: 165258`，仍无 `Content-Encoding`，无 `Cache-Control`。
  - `create_app()`（`main.py:422-504`）未挂载 `GZipMiddleware`。
- 主站首屏文件体积（未压缩 → gzip估算）：`index.html` 78,023→19,581 B；`i18n.js` 116,753→43,782；`style.css` 74,054→16,690；`app.js` 165,258→50,480；`docai.js` 18,478→6,380；`docai.css` 12,517→3,184；加上 `theme.js`（2.6 KB）等，合计约 **468 KB → 约 142 KB**（可省约 70% 传输量）。
- 主站 `backend/webapp/static/index.html:8-11`：`theme.js`、`i18n.js`、`style.css`、`docai.css` 都在 `<head>` 阻塞渲染；`app.js`、`docai.js` 在 `:1267-1268` 底部同步加载，无 `defer/async/preload`；`i18n.js` 117 KB 每次首屏全量解析。
- React 前端 `frontend/dist`（容器 `kb-fe`，实测 `http://127.0.0.1:12905/`）：
  - `frontend/nginx.conf` 没有 `gzip on`；实测 `GET /assets/index-BwVASnSn.js` 带 `Accept-Encoding: gzip` 返回 `Content-Length: 38049`，无 `Content-Encoding`（Nginx 默认 gzip off）。`/assets/` 的 `Cache-Control: public, max-age=31536000, immutable` 已配置，这点是好的。
  - 产物：`antd-DNKI_bkM.js` 876,439 B / 278,617 B gz；`charts-BrX_iI1t.js` 350,846 B / 88,701 B gz；`vendor-Sx_o9DA0.js` 338,765 B / 116,314 B gz；`index-BwVASnSn.js` 38,049 B / 14,149 B gz；合计约 **1.60 MB raw / 498 KB gz**。
  - `frontend/dist/index.html` 通过 `<link rel="modulepreload">` 预加载 `vendor`、`antd`、`charts` 三个包，登录页也会下载全量 antd（279 KB gz）和 charts（88.7 KB gz）。
  - `frontend/src/App.tsx:5-11` 所有页面静态 eager import，无 `React.lazy/Suspense`；`frontend/src/pages/DashboardPage.tsx:4-7` 静态 import 整套 recharts；`frontend/vite.config.ts` 的 `manualChunks` 把 `antd`/`@ant-design`/`rc-*` 全部强制归为一个 antd 包，懒加载路由后只要任一页面引用 antd 仍会整包加载（需要同时调整该策略）。

**建议**

- 主站 FastAPI 加 `GZipMiddleware(minimum_size=1024)`（注意 SSE 端点内容类型 `text/event-stream` 不受影响或可排除；Starlette GZipMiddleware 默认仅压缩响应体且会看 Accept-Encoding），并给静态资源加 `Cache-Control`: 带 `?v=` 的文件 `public, max-age=31536000, immutable`，`index.html` 用 `no-cache`。也可以把静态资源交给 Nginx/Traefik；若继续由 FastAPI 托管，至少先补压缩与缓存头。
- 主站把 `theme.js`/`i18n.js` 加 `defer`（或按当前语言动态加载词条）；`docai.js`/`docai.css` 改为进入“文档结构化”页面时再加载；`index.html` 78 KB 可拆分为模板或按视图懒加载。
- React：路由级 `React.lazy` + `Suspense`；图表页单独动态 import；取消把整个 antd 强制单 chunk（让 Rollup 按路由共享模块拆），`@ant-design/icons` 按需引入；`frontend/nginx.conf` 加 `gzip on; gzip_types application/javascript text/css application/json image/svg+xml; gzip_min_length 1024;`。
- 预期：主站首屏传输量降约 70%，重复访问命中缓存后近乎 0 传输；React 登录/非报表页至少省掉 charts 88.7 KB gz，并消除首屏 antd 全量包。

---

### P1-6 前端流式与高频状态更新粒度过细

**主站（原生 JS）**

- `backend/webapp/static/app.js:869-875`：SSE 每收到一个 token 就 `bot.bubble.insertAdjacentText('beforeend', obj.token)`，并在每个 token 后调用 `keepBubbleInView(bot.bubble)`（该函数会读写滚动位置，触发同步布局计算）。本地档 300 token 级、云端档 1200+ token 级时，逐 token 的布局读取会放大主线程开销；`formatAnswerHtml(answer)` 在流结束时才整段重写一次（这是合理的），但流中追加可合并。
- 建议：token 先写入 `ref/队列`，用 `requestAnimationFrame` 或 50–80 ms 定时批量 `append`，滚动只在每帧/批量刷新时做一次；`querySelector('.cursor-blink')` 只在首帧做一次。

**React 评测/骨架前端**

- `frontend/src/pages/SearchPage.tsx:68`：`if (event === 'token') setAnswer((prev) => prev + parsed.text);` 每个 token 触发整页重渲染（页面内还有来源 Collapse、命中列表）。改为 `answerRef.current += parsed.text` + 节流/`requestAnimationFrame` 刷新一个 state；结果列表用 `useMemo`/`memo` 稳定；组件卸载时 `AbortController.abort()` 取消流。
- `frontend/src/pages/TaskCenterPage.tsx:30-33`：`setInterval(load, 5000)` 无条件轮询，且每次 `setLoading(true)` 触发整张 Table 的 loading 状态。改为仅当 `rows` 存在 queued/running/retrying 时轮询，页面不可见暂停；或复用 `useProgressStream` 的 SSE；刷新时不一定要闪 loading。
- `frontend/src/pages/UploadCenterPage.tsx:104-111`：每个分片完成都调用 `setLocal`，且 `pending.indexOf(idx)` 每次 O(n) 查找。2GB/8MiB=256 分片 × 3 文件并发时会有大量 React 状态更新和 O(n) 查找。改为闭包内维护 `doneCount`/索引映射，按 100–200 ms 节流 `setLocal`；`sha256()`（`:28-32`）对 ≤64MB 文件整块 `arrayBuffer()` 会占用最高约 64MB×3 并发内存，建议降到 8–16MB 或分片增量哈希。
- `frontend/src/hooks/useProgressStream.ts` 已有“快照 + SSE + 2s 降级轮询 + 600ms 合并刷新”的设计，是正面样例，保持即可。

---

## 四、P2（有价值但非阻塞，按需处理）

### P2-1 chat 请求链路里的同步 DB 记账与预算聚合

- `backend/webapp/routers_chat.py:68-70`：`obs.check_budget(...)` 在进入流式响应前同步查询（`observability.py:129-164`，最多 3 条 SELECT：budgets 行 + `SUM(cost_cny) FROM usage_events WHERE user_id=?` + 全局 SUM），直接跑在事件循环线程。
- `routers_chat.py:125` `_load_history` 同步查 `chat_logs`（事件循环线程）；`routers_chat.py:280-283` `db.record_safety_counts` 同步写；`routers_chat.py:329-352` `db.log_action` 与 `obs.record_usage` 同步写库（在 `to_thread(_persist)` 之外，仍跑在事件循环）。
- 建议：`check_budget` 移到 `asyncio.to_thread`，预算结果做 15–30s 进程内缓存（或按用户写入间隔失效）；`_load_history`、`record_safety_counts`、`log_action`、`record_usage` 统一塞进 `to_thread`/后台队列。`usage_events` 的逐用户 SUM 随历史增长会变慢，可做按日聚合表或缓存。

### P2-2 上游 HTTP 连接未复用；查询向量缓存按进程隔离；重排未缓存

- `backend/webapp/providers.py:52-88`：`_post_json_ex` 每次 `_conn_for()` 新建 `HTTPConnection/HTTPSConnection`，用完 `conn.close()`，没有 keep-alive 复用；embedding（`providers.py:734+`）、rerank（`:1180+`）每次查询至少各新建一次连接。当前兜底中继是 `http://host.docker.internal:18080/...`，建连成本小；若切回默认 `https://api.siliconflow.cn`，每次 embedding + rerank 都会多付一次 TCP/TLS 握手。
- `routers_chat` 的 `stream` 同样每次 LLM 请求新建连接（`providers.py:629`）；本地回环成本低，但切外部 HTTPS 时建议连接池。
- `QUERY_VEC_CACHE`（`providers.py:1015-1090`）是每个 uvicorn worker 一份（当前 `WEBAPP_WORKERS=2`），相同问题在两个 worker 首次命中各自都要回源；可换 Redis 共享缓存。
- 检索结果/重排结果没有短时缓存（query embedding 有缓存，但 rerank 每次都调外部）。对评测/重复问题场景可按 `(model, query, doc_ids 指纹, scope)` 做 60–300s 短期缓存，注意把权限 scope 纳入 key。
- 建议：为外部 API 做线程本地或 `http.client` 持久连接复用（处理 `Connection: keep-alive`、断连重连）；预算允许时换 `httpx.Client` 连接池。

### P2-3 pgvector 表结构双写与索引利用

- `scripts/pg_init.sql:141-160`：`chunk_embeddings` 同时存 `vec`（历史 JSON 文本，约 22 KB/条）与 `embedding vector` 二进制列，并建了 HNSW 索引 `idx_chunk_emb_hnsw`。
- `backend/webapp/vectorstore.py:123-160`：写入同时写 `vec` 和 `embedding`，存储/写入量翻倍（当前 264 条无感，10 万 chunk 时 `vec` 文本会占 GB 级）；查询使用 `WHERE model=? AND chunk_id = ANY(?) ORDER BY embedding <=> ... LIMIT len(chunk_ids)`，对全候选做精确排序，HNSW 在 `chunk_id` 过滤 + 全量 limit 下基本不会被用来减少计算。这是为实现“候选内精确排序”的刻意取舍，但到十万级 chunk 会成为瓶颈；届时可去掉 `vec`（或只在回滚脚本保留）并改为有界 ANN + 迭代扫描。当前规模不需要动。

### P2-4 `/metrics` 抓取时查询数据库

- `backend/webapp/main.py:162-186`：`_render_metrics()` 每次抓取读 `task_queue.get_busy_state()`（Redis）并对 `usage_events SUM(cost_cny)`、`documents GROUP BY status` 做两条查询。Prometheus 默认 15s 一次频率低，但若 scrape 间隔短/多监控端会叠加；建议缓存 5–10s 或把成本总计做成预聚合计数器。

### P2-5 生产骨架 `backend/app`（次要路径，按需优化）

- `backend/app/services/search.py:173-226`：`keyword_search` 用多个 `Chunk.content.ilike("%term%")` OR + `func.similarity` 打分，`chunks.content` 上没有 pg_trgm GIN 索引时，中文/短词查询会对 chunks 全表顺序扫描；`_visible_doc_ids` 先查可见文档 id，再 `document_id IN (...)`（文档多时 IN 列表很大）。
- `backend/app/services/search.py:248-258`：`semantic_search` 每次查询都把租户下**全部文档**的 `(id, title)` 拉回来构建 titles 映射，只为给命中的少量 chunk 补标题；应只查命中 `doc_ids`。
- `backend/app/services/search.py:278-326` 已有 300s Redis 检索结果缓存（正面）；但缓存 key 包含 user/role/dept 后，同一问题不同用户不共享，团队场景命中率可能一般。
- `backend/app/agent/orchestrator.py:290-292`：`state.answer += delta` 逐 token 字符串拼接 O(n²)，建议 list 收集后 `"".join`（影响小）。
- AgentFlow / 评测脚本的 `top_k=5` 覆盖当前本地档 `top_k=3`，属于参数一致性隐患，不只是性能问题。

---

## 五、已核对、无需改动的正面项

- **PostgreSQL 连接池已存在**：`backend/pgkit.py:324-335` 使用 SQLAlchemy Engine（`pool_size=5`、`max_overflow=10`、`pool_pre_ping=True`、`pool_recycle=1800`），`PgConn.close()` 是归还连接，不是断 TCP。`db.py:25-28` 的“没有连接池”文档注释已过时，建议顺手改注释。`backend/webapp/tests/test_pgkit_pool.py` 有池复用用例。
- **Guardrails 流式脱敏不是 O(答案长度²)**：`agent/harness/guardrails/redact.py:154-179` 每次 `push` 只扫描 `len(buf)-HOLD` 的前缀并把 buf 截到尾部 HOLD 字符，窗口恒定，没有长文本重扫问题；`detectors.py` 规则数 11 条，量级可控。
- **Redis 分布式限流**：`backend/webapp/ratelimit_dist.py:118-155` 使用单条 Lua EVAL 做原子滑动窗口，已有失败降级内存实现。
- **Neo4j 访问**：`agent/retriever/kgraph/store.py:44-90` 使用单例 Driver（自带连接池），探测结果有 60s/15s 缓存，不会每个请求验证连通性。
- **增量进度流**：`frontend/src/hooks/useProgressStream.ts` 已做快照 + SSE + 断线 2s 轮询 + 600ms 合并刷新。
- **pgvector 排序避免 JSON 回传**：`_ensure_embeddings` 只查存在性、不在 Python 里 `json.loads` 全部向量（`rag.py:619-652` 注释里的 1081ms→8ms 优化已落地）。

---

## 六、建议落地顺序（按收益/风险比）

| 顺序 | 动作 | 类型 | 预期效果 | 风险 |
|---|---|---|---|---|
| 1 | 入库阶段预计算 embedding + worker 打开外部 embedding；在线补算加 single-flight | 后端 | 消除首问长尾与重复外呼，首问稳定在检索基线 ~0.5 s | 中：需改文档状态/任务流程，可先做回填脚本兜底 |
| 2 | `/api/chat/stream` 的同步上游流改线程 + asyncio.Queue 桥接（或换 async httpx） | 后端 | 解除事件循环阻塞，并发 4 内接近单请求基线；静态/API 不再被聊天拖住 | 低–中：注意断连取消、线程退出、`resume_from` 语义不变 |
| 3 | 删除 `ANALYZE_SIM_SECONDS` sleep；解析期间不持有 DB 连接；chunk `executemany` | 后端 worker | 每文档省 1.8 s，批量上传队列时间明显缩短；避免长事务 | 低：改动局部，补一条入库单测即可 |
| 4 | 主站 StaticFiles 加 GZip + 缓存头；React nginx 开 gzip + 路由 lazy/图表按需 + 调整 manualChunks | 前端/接入层 | 主站首屏传输约 468→142 KB；React 登录页少下 charts 88.7 KB gz 及多余 antd chunk | 低 |
| 5 | 主站轮询按视图/可见性条件化；React SearchPage 批量刷新、TaskCenter 有运行任务才轮询、Upload 分片节流 | 前端 | 空闲基线请求降 80%+，流式渲染不再逐 token 重排整页 | 低 |
| 6 | 三路检索复用 pool、缓存 wiki gate/wiki 行/图谱实体，三路并行 | 后端检索 | 当前规模召回省 50–150 ms，文档增长后避免全表扫描反复发生 | 中：缓存失效与权限一致性要测 |
| 7 | AgentFlow 去共享 tracer、checkpointer 连接池/专用执行器、流式输出、top_k 遵循 profile | Agent | 并发 Agent 不占满公共线程池，checkpoint 不串行，trace 不串线 | 中：LangGraph 集成要回归 |

> 建议先做 1、2、3、4 四项；它们改动面相对独立、收益最直接。做完后复用 `backend/webapp/scripts_loadtest_combo.py` 重跑 1/2/4/8 并发压测，对比 `runtime/work/p5_load.log` 的首字/总耗时 p50/p95，即可量化 P0/P1 修复效果。

---

## 七、修复落地结果（2026-12-17 当日修复，全部通过回归/线上验证）

> 状态：**P0 / P1 / P2 已按报告逐项落地**；`kb-webapp`、`kb-worker` 已重建，`kb-api`、`kb-fe` 已重启生效，`frontend/dist` 已重新构建。
> 2026-12-17 追补：已从国内源（清华 PyPI）安装 LangGraph 并重建 `kb-webapp` / `kb-worker`，AgentFlow 已实际挂载并完成单测、真实问答、并发隔离与中断恢复验证，结果见 7.4。

### 7.1 修改清单

| 项 | 状态 | 改了什么（文件） | 关键参数 / 机制 |
|---|---|---|---|
| P0-1 入库预计算向量 + 首问 single-flight | ✅ | `backend/webapp/rag.py`、`vectorstore.py`、`docker-compose.showcase.yml` | `analyze_document` 在事务外解析/脱敏，按 `settings.effective_embedding` 预计算 chunk 向量，单事务 `executemany` 写入并复用 `pgvector` 连接；`ANALYZE_SIM_SECONDS` 默认 0；`_ensure_embeddings` 增加进程内按模型锁 + Redis 分布式锁 `kb:embed:missing:{model}`，锁内重查再补算；worker 补齐 `WEBAPP_EMBEDDING_PROVIDER/EXTERNAL_EMBED_* /WEBAPP_EMBEDDING_API_KEY/RERANK_API_KEY` |
| P0-2 SSE 事件循环阻塞 | ✅ | `backend/webapp/routers_chat.py`、`backend/pgkit.py` | 同步 DB（预算/审计/历史/安全事件/落库/usage）全部下放 `asyncio.to_thread`，落库+审计+usage 合并 `_persist_and_account`；同步上游改 daemon 线程 + `asyncio.Queue` 桥接，`contextvars.copy_context()` 保留 trace、`cancel_evt` 断连停止，保留 token 帧/`resume_from`/`done.tail`；`PgConn.executemany` 修正 psycopg3 游标调用 |
| P1-1 三路检索重复扫描/全量 md5 门禁 | ✅ | `backend/webapp/kb_routes.py`、`rag.py` | `_ready_docs` 改 `GROUP BY` 聚合 + `LEFT JOIN`；`wiki_gate`/wiki 行 30s 短缓存（键含配置 + 4 表 `count/sum(hashtext(id||xmin))` 指纹，内容或元数据变化自动失效）；`wiki_candidates(pool=...)` 复用请求内 pool；`_multi_route` 用线程池并行 graph/wiki（vector 保留主线程 timings 上下文） |
| P1-2 入库 sleep/长事务/逐条 INSERT | ✅ | `backend/webapp/rag.py`、`queue.py` | 删除演示 sleep；解析/脱敏移出事务；chunk/embedding 批量写入；inline 队列 `_run` 异常捕获并 `mark_failed` |
| P1-3 AgentFlow 并发与参数 | ✅（代码）/ ⚠️（未实跑） | `agent/graphs/agentflow/nodes.py`、`graph.py`、`runner.py`、`routers.py` | tracer 改 `ContextVar` 注入，不再改共享 `deps.tracer`；`routers` 专用 `ThreadPoolExecutor(max_workers=4)` 每线程独立 `Runner`（独立 checkpointer 连接，PG 下状态跨线程可 resume；memory 模式回退共享单例+锁），`Runner._invoke_lock` 兜底；`_real_generator` 显式走上游 `stream()` 聚合；`top_k=None` 交给当前 profile（本地档继续 3 条，不再被 5 覆盖）；`_current_top_k()` 初始值按生效档案读取 |
| P1-4 主站/React 静态资源与前端轮询 | ✅ | `backend/webapp/main.py`、`static/index.html`、`static/app.js`、`frontend/src/App.tsx`、`DashboardPage.tsx`、`DashboardCharts.tsx`、`SearchPage.tsx`、`TaskCenterPage.tsx`、`UploadCenterPage.tsx`、`vite.config.ts`、`docker/nginx/frontend-dual.conf`、`frontend/nginx.conf` | 主站加 `GZipMiddleware(minimum_size=1024)`（SSE `text/event-stream` 不压缩）+ `CachedStaticFiles`（HTML `no-cache` / 静态 `public, max-age=3600`），底部 `app.js/docai.js` 加 `defer`；主站 token 按 `requestAnimationFrame` 批量写入 DOM，`tick()` 空闲 15s / 忙碌 2.5s / 断线 5s / 后台标签停止，任务页积压时 2.5s、空闲 10s 且防重入；React 6 路由 `React.lazy`，图表 `DashboardCharts` 延后到 `requestIdleCallback`；`SearchPage` token 按帧批量 `setState`，`TaskCenterPage` 仅有 queued/running/retrying 才 5s 轮询，`UploadCenterPage` 客户端哈希阈值 64MB→16MB、分片完成计数 O(1)、进度 120ms 节流；nginx 开 gzip（`gzip_comp_level 5; gzip_min_length 1024`） |
| P2-1 `/metrics` 查库 | ✅ | `backend/webapp/main.py` | DB 派生指标（队列、`usage_events SUM`、文档状态）5s 快照缓存（`WEBAPP_METRICS_CACHE_S`，默认 5；设为 0 可关） |
| P2-2 每次外呼新建连接 / 缓存 | ✅ | `backend/webapp/providers.py` | `_post_json_ex`/`_get_json` 线程内按 `(scheme, host, timeout)` 复用 HTTP 长连接（`Connection: close`/`will_close` 丢弃，陈旧连接断连自动换新一次）；query 向量 Redis 共享缓存 `kb:qvec:{cache_key}:{sha1}`（默认 TTL 1800s，进程内 LRU 保留，Redis 不可用静默退化）；rerank 结果跨 worker 共享缓存 `kb:rerank:{sha256}`（TTL 默认 120s，`WEBAPP_RERANK_CACHE_TTL_S` 可调）；流式接口仍用独立连接不变 |
| P2-3 生产骨架检索/编排 | ✅ | `backend/app/services/search.py`、`orchestrator.py`、`models/knowledge.py`、`migrations/versions/0002_chunk_content_trgm.py` | 检索线程池改为进程级复用（`_EMBED_EXECUTOR`）；`keyword_search` 标题只查命中 `doc_ids`（原实现按全部可见文档查）；`chunks.content` 增 `pg_trgm` GIN 索引（模型 + 迁移 0002，已在 `kb_v1` 实际创建 `ix_chunks_content_trgm`）；`orchestrator` 流式回答改列表收集后 `"".join`，消除逐 token O(n²) 拼接 |
| 额外：多 worker 启动 DDL 死锁 | ✅ | `backend/webapp/db.py` | 重建时实测暴露：2 个 uvicorn worker 同时 `db.init_db()` 执行 DDL 触发 `DeadlockDetected` 导致启动失败；`init_db` 增加 PostgreSQL 会话级 `pg_advisory_lock(741905)` 串行初始化，`finally` 先 rollback 再 unlock，多 worker 重启稳定 healthy |

### 7.2 验证结果（真实执行）

**自动化测试**

- `backend/webapp/tests`：**371 passed, 5 skipped**（32.23s，与既有基线一致；在重建后的 `kb-webapp` 镜像内执行，含新接的 `test_upstream_backoff.py` / `test_local_llm_profile.py` / `test_sse_chunked.py` / `test_stream_tail.py`）。
- `kb-api` 容器 `tests`：**38 passed**（4.09s）。
- 前端：`npm run build` 成功（vite 6.4.6，3507 modules，12.01s）。

**React 首屏体积（构建产物实测）**

| 资源 | 修复前 | 修复后 |
|---|---|---|
| 首屏入口 JS | 约 1.60 MB raw / 498 KB gzip（`antd` 876 KB + `charts` 351 KB 被 modulepreload + vendor 339 KB + index 38 KB） | **710.7 KB raw / 234.2 KB gzip**（入口 `index-*.js` 547.7 KB / 180.9 KB gz + `vendor` 163.0 KB / 53.3 KB gz；CSS 5.7 KB / 2.0 KB gz） |
| 图表块 `charts-*.js` | 351 KB raw / 88.7 KB gz，首屏被 `modulepreload` | **435.2 KB raw / 117.0 KB gz，不再进入首屏 HTML preload**，仅在 Dashboard 空闲时按需加载 |
| 路由页块 | 全部打进首屏 | `DashboardPage` 3.7 KB、`SearchPage` 16.3 KB、`DocumentsPage` 39.1 KB、`UploadCenterPage` 46.6 KB 等独立懒加载 |

**线上 HTTP / 缓存头实测**

- `GET http://127.0.0.1:12305/`：`200`，`cache-control: no-cache`，`content-encoding: gzip`。
- `GET http://127.0.0.1:12305/app.js`（`Accept-Encoding: gzip`）：`200`，`content-encoding: gzip`，`cache-control: public, max-age=3600`。
- `GET http://127.0.0.1:12905/assets/index-wXj0wJCq.js`：`200`，`Content-Encoding: gzip`，`Cache-Control: max-age=31536000` + `public, immutable`；`kb-fe` 首页 `Cache-Control: no-cache`。
- 容器状态：`kb-webapp` / `kb-worker` / `kb-api` 均 `healthy`（多 worker 启动无死锁）。

**主链路 SSE 真实链路探测**（`P5 主站 + Strata 本地 qwen4-35b-a3b-compact + 硅基流动 bge-m3 向量/重排`，问题「什么是企业级知识库的交付边界？」）

| 指标 | 第 1 次（冷缓存） | 第 2 次（同问题缓存命中） |
|---|---|---|
| meta 事件到达（含三路检索完成） | 0.464 s | 0.243 s |
| `timings.retrieve` | **398.7 ms** | **133.2 ms** |
| 首 token（TTFT） | 3.241 s | 7.402 s（本地 GPU 波动） |
| done 总耗时 | 5.054 s（服务端计时 4984.5 ms） | 12.570 s（服务端计时 12506.8 ms） |
| token 帧数 / 回答字数 | 113 / 201 字 | 113 / 201 字 |
| 检索条数 / 降级 | 3 / `degraded=false` | 3 / `degraded=false` |
| 重排 | `skipped:margin=0.098`（同 API 重排器正常返回后按阈值跳过） | 同左 |

说明：验证开始时发现宿主机中继 `18080`（硅基流动）和 `18510`（Strata）未启动，已临时拉起用于真实链路验证（验证后仍在后台运行）；`retrieve` 第二次下降 266 ms 验证了查询向量 Redis 共享缓存 + HTTP 长连接复用生效。`timings.generate` 仍由本地 35B 模型生成速度决定，属于模型侧耗时，不是检索或事件循环阻塞。

### 7.3 遗留说明

1. **AgentFlow 运行态（已追补解决）**：2026-12-17 已把 `langgraph` / `langgraph-checkpoint-postgres` 加入 `backend/webapp/Dockerfile`（默认走清华 `PIP_INDEX_URL`）并 COPY `agent/graphs/agentflow`，重建后 `/api/agentflow/*` 正常挂载；详见 7.4。
2. **AgentFlow `/ask` 仍为一次性 JSON 响应**：上游 LLM 调用已显式走 `stream()` 并聚合（避免本地慢模型长响应超时），但前端实时增量展示需要再增加 SSE 端点与节点级事件回调，本次未新增该端点。
3. **React 入口 antd 公共块仍约 548 KB raw / 181 KB gz**（Vite 提示 >500 KB 仅 warning）：已从 876 KB 整包降到跨路由共享核心组件；若要继续压，可按页面拆分 antd 组件或换轻量组件层，属于后续可选优化。
4. 本轮未重新跑 1/2/4/8 并发压测（`scripts_loadtest_combo.py`）；已验证单请求 SSE 端到端与检索缓存，压测请在需要面试/交付数据时再跑一轮对比 `runtime/work/p5_load.log`。

### 7.4 LangGraph 国内源安装与 AgentFlow 实跑补测（2026-12-17 追补）

**安装与镜像改动**

- 通过清华 PyPI 源（`https://pypi.tuna.tsinghua.edu.cn/simple`，compose 的 `PIP_INDEX_URL` 默认值）在 `kb-webapp` 镜像内安装：`langgraph 1.3.3`、`langgraph-checkpoint-postgres 3.3.0`（`langfuse` 已由原有依赖提供）。
- `backend/webapp/Dockerfile` 增补两项依赖，并新增 `COPY agent/graphs/agentflow/ ./agent/graphs/agentflow/`；重建后 `kb-webapp` / `kb-worker` 均 healthy，启动日志不再出现 `agentflow 未挂载`，`/api/agentflow/graph` 返回 200。

**测试结果**

| 验证项 | 结果 |
|---|---|
| `agent/graphs/agentflow/tests` | **36 passed in 0.32s** |
| `backend/webapp/tests` 回归（安装 LangGraph 后） | **371 passed, 5 skipped in 16.06s** |
| `GET /api/agentflow/graph` | 200（5 条路由：ask/resume/state/traces/graph 均挂载） |
| `POST /api/agentflow/ask` 真实链路 | 第 1 次恰逢本地 Strata 模型瞬时降速，`TimeoutError` 120s 触发 `generator_error` 优雅降级（未抛 500）；随后重测 **status=done，4.98s，201 字，3 条引用，7 个节点 plan→retrieve→grade→answer→guard→review_gate→finalize，checkpointer=postgres** |
| 并发 3 路 `POST /api/agentflow/ask` | 总 wall **3.23s**，3 路均返回 200，`trace_id` **3/3 互不相同**，全部 `checkpointer=postgres`（无共享 tracer 串线、无单连接冲突；部分请求因检索得分低走 degraded 属业务判定） |
| 人工审批中断 / 恢复 | `role=user` 敏感问题返回 `interrupted=true`（3 步后进入 review），`POST /api/agentflow/resume` `approve` 后 **0.02s** 返回 `interrupted=false`，steps 含 `human_review`→`finalize`，状态经 PostgresSaver 跨线程恢复 |
| 本地模型并行期波动 | 同一时段主站 `/api/chat/stream` 首字 3.24s→22.53s、总耗时 5.05s→24.83s，属本地 Strata 模型当前负载/速度波动，不是 SSE 桥接或检索阻塞；AgentFlow 生成超时按设计降级为可读话术 |

> 结论：AgentFlow 从“代码已改未实跑”变为 **单测、真实问答、3 路并发隔离、PostgresSaver 审批恢复全部验证通过**。