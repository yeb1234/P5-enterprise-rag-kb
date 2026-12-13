# 链路耗时与容量：从「感觉慢」到「知道慢在哪、能扛多少」

> 一句话：单请求 p50 1.25 秒里，外部重排占 442ms、SSE 逐帧写占 652ms；吞吐被单进程 GIL 钉在 0.95 RPS，加到 2 worker 后 1.82，4 worker 只再多 14%——因为容器 CPU 配额是 2 核。

这份报告里的每个数字都来自本机实测，原始 JSON 在 `docs/perf/` 下，可用
`python scripts/perf_probe.py` 复现。

## 一、结论速览

| 问题 | 答案 | 依据 |
|---|---|---|
| 一次问答慢在哪 | 检索 604ms（其中重排 442ms）+ 生成写帧 652ms | 服务端 `done.timings` |
| 单机能扛多少并发 | 2 worker 约 1.8 问答/秒；4 worker 2.1 | 并发 16 实测 |
| 瓶颈是 I/O 还是 CPU | **CPU（GIL）**，不是检索等外部接口 | 把检索挪出事件循环，RPS 只从 0.95 到 1.01 |
| 加机器有用吗 | 有用，但只在 CPU 配额内线性 | 2w×1.8，4w 受 `cpus: 2.0` 封顶 |
| 最值得优化的单点 | SSE 逐帧写（2337 帧/答）与外部重排 | 分段占比 52% / 35% |

## 二、测量方法

两个视角一起看，缺一个就会得出错误结论：

- **客户端**（`scripts/perf_probe.py`）：httpx 异步压测，按 1/4/8/16 并发发请求，
  记端到端 p50/p95/p99、RPS、错误率；chat 额外记 TTFT。
- **服务端**（`backend/webapp/perf.py`）：每次请求一个 `StageTimer`，把
  `history / retrieve(recall, rerank, post) / generate / persist` 分段，
  随 `done.timings` 返回，同时进进程内环形缓冲，`GET /api/system/latency` 出分位表。

差额（客户端 − 服务端）是排队与传输；分段之和小于总时长是正常的，报成 `unaccounted_ms`。

固定条件：本机 loopback、5 个固定问题轮转、每次请求新建会话（冷历史）、
离线占位模型（`DEEPSEEK_API_KEY` 为空）、单容器。

## 三、单请求分段：钱花在哪

2 worker、并发 1、24 次请求的中位数：

| 阶段 | p50 | p95 | 占总时长 |
|---|---|---|---|
| 检索合计 | 604ms | 2012ms | 48% |
| ├ 召回（embedding + 查库 + 打分） | 67ms | 1831ms | 5% |
| ├ 外部重排 | 442ms | 583ms | **35%** |
| └ 收尾（截断 + 新鲜度） | 0.1ms | 0.2ms | — |
| 生成（含 2337 个 SSE 帧的写出） | 652ms | 2710ms | **52%** |
| 端到端 | 1146ms | 1389ms | 100% |

两个反直觉的点：

1. **生成阶段 652ms 不是模型慢**。同进程直接跑 `rag.stream_answer`，
   2337 个 token 只要 **2ms**（离线占位）。652ms 全在「每 token 一个 SSE 帧」
   的 JSON 序列化与 socket 写上——2337 次写，单进程串行。
2. **召回 p50 只有 67ms，p95 却到 1831ms**。长尾来自外部 embedding 接口，
   不是本地代码。这说明「平均延迟」在这里没有意义，必须看 p95。

## 四、并发曲线：能扛多少

改之前的基线（1 worker，检索同步跑在事件循环里）：

| 端点 | c=1 | c=4 | c=8 | c=16 | RPS 走势 |
|---|---|---|---|---|---|
| chat p50 | 1112ms | 4061ms | 7172ms | **12037ms** | 0.96 → 0.94 → 0.99 → 0.92 |
| search p50 | 584ms | 1505ms | 2808ms | 4849ms | 1.87 → 2.97 → 3.20 → 2.43 |

**RPS 几乎不随并发变化**，延迟严格按并发倍数增长——这是完全的串行化。
chat 比 search 更极端，因为前者的逐帧写在协程里，直接占着事件循环。

修复后（1 worker，检索与落库进线程池）：

| 端点 | c=1 | c=8 | c=16 | RPS(c=16) |
|---|---|---|---|---|
| chat p50 | 1135ms | 5933ms | 11237ms | 1.01 |
| search p50 | 557ms | 2886ms | 4589ms | 2.40 |

**几乎没变**。这一步的价值是排除了「I/O 阻塞事件循环」这个假设：
检索确实在等外部接口，但等的时候 GIL 并没有被释放出来干别的活，
因为同一进程里还有别的 CPU 活在排队。

加 worker 之后（`--workers`，CPU 配额 2 核）：

| 配置 | chat c=16 p50 | chat RPS | search c=16 p50 | search RPS |
|---|---|---|---|---|
| 1 worker | 11237ms | 1.01 | 4589ms | 2.40 |
| 2 worker | 5463ms | **1.82** | 1880ms | **4.75** |
| 4 worker | 3649ms | 2.08 | — | — |

- 2 worker 对 1 worker：RPS **×1.8**，p50 降 51%。
- 4 worker 对 2 worker：p50 再降 33%，RPS 只 +14%——**CPU 配额到顶了**，
  再加进程只是把 2 个核切得更碎。

**拐点就在 `workers = cpus`**。这是可以拿去推容量的经验规则：单进程受 GIL
限制约 1 RPS 问答，副本数按 CPU 核数配，超配不涨吞吐。

## 五、改了什么

| 文件 | 改动 | 为什么 |
|---|---|---|
| `backend/webapp/perf.py` | 新增：StageTimer + 环形缓冲 + 最近秩分位 | 单次看分段、聚合看尾部，两件事分开 |
| `backend/webapp/rag.py` | `retrieve` 加三段计时，用 ContextVar 注入 | 不改调用签名，测试里的桩不会被多出来的关键字打断 |
| `backend/webapp/routers_chat.py` | 检索/落库进 `asyncio.to_thread`；done 带 `timings`；TTFT 记成时刻 | 把 I/O 等待让出来；TTFT 是时刻不是时长，混进占比会重复计时 |
| `backend/webapp/routers_ops.py` | `GET /api/system/latency`（admin） | 聚合视图，供回归对比 |
| `docker-compose.showcase.yml` | webapp 加 `--workers ${WEBAPP_WORKERS:-2}` | 吞吐唯一有效的杠杆 |
| `scripts/perf_probe.py` | 新增压测探针 | 可复现，不引 locust/k6 |

## 六、边界

- **单机 loopback**：不含真实网络与反代，线上 p95 会更高。
- **离线占位模型**：真实 DeepSeek 时生成由网络与首包时间主导，`generate` 的数字会变，
  但「逐帧写是 CPU 成本」这个结论不变——反而更明显。
- **多 worker 后 `perf` 环形缓冲每进程一份**：`/api/system/latency` 只反映命中的
  那个 worker，返回里带 `worker_pid` 就是为了一眼看出「不是采样丢了，是你打到了另一个进程」。
  实测顺序请求时会一直落在同一个 worker 上，只有并发上来才会分摊到两个。
  要全局视图得接 Prometheus，这是刻意的边界。
- **压测期间出现过 1 次连接重置**（12 个请求里 1 个，客户端侧 status 0），
  未复现，未定位。不影响趋势判断，但说明高并发下连接层还有毛刺。
- **每次请求新建一条 PG 连接**（`db.get_conn()` 无池）。并发 16 时就是 16 条，
  当前 PG 上限够用；再往上必须先上连接池，否则会先死在 `too many clients`。
- **agentflow 没打进镜像**（`ModuleNotFoundError: No module named 'agentflow'`），
  这是既有缺口，与本次测量无关。

## 七、下一步（按性价比排序）

1. **合帧**：把 8 个 token 合成一个 SSE 帧，写次数从 2337 降到 292。
   粗算能把 generate 从 652ms 压到 100ms 量级，单请求 p50 直接进 700ms。
   代价是协议变更（前端要处理 `tokens` 数组）与断线续传的索引语义要重新定义，**没做**。
2. **重排降级**：`ADAPTIVE_RERANK_MARGIN` 从 0.05 调到 0.08，
   按历史实测能多跳过约 10 个百分点的请求，单请求省 440ms，代价是 R@1 可能掉。
3. **连接池**：并发再上一个量级之前必须做。
4. **多副本 + 反代**：容器内 worker 受 CPU 配额限制，真正的横向扩展在编排层。
