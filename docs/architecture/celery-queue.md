# Celery + Redis 文档解析队列

> 一句话：上传后的解析从「进程内起线程」换成 **Celery worker 消费 Redis 队列**。
> `documents` 表仍是唯一事实源，前端 `/api/system/busy` 的响应字段一个没改。

## 一、为什么换

原来的 `backend/webapp/queue.py` 是 `threading.Semaphore + dict`，注释里就写着「生产替换为 Celery + broker」。
放在「一个公司多人使用」的前提下，它有三个明确的失效点：

| 问题 | 单机演示 | 多副本生产 |
|---|---|---|
| 繁忙状态 | 进程内 dict，自己算自己的 | 每个 webapp 副本各报一套，前端看到的数取决于打到哪个副本 |
| 任务存活 | 线程在进程里，重启即丢 | 滚动发布一次，正在解析的文档全部消失，且状态永远停在 `analyzing` |
| 失败处理 | 异常打到日志就没了 | 没有重试、没有超时、没有兜底标记 |

这三件事都不是「性能问题」，是**正确性问题**——所以换队列的收益不在吞吐，在状态不再丢。

## 二、三种后端

`WEBAPP_QUEUE_BACKEND`：

| 值 | 行为 | 用途 |
|---|---|---|
| `auto`（默认） | celery 已安装 **且** Redis ping 通 → `celery`，否则 `inline` | 本地开发 / 单测 / 无 broker 环境 |
| `celery` | 强制投递；投递异常当场回落 inline 并记 ERROR | 生产（compose 里 worker 用这个） |
| `inline` | 强制进程内线程 | 单测固定值 |

`auto` 之所以要**真 ping** 而不是只看「celery 装了没」：装了 celery 但没有 broker 时，
`apply_async` 会挂到连接超时才失败，上传接口被拖住十几秒——这个症状比直接降级难查得多。

**降级是显式的**：`get_busy_state()` 返回新增的 `backend` 字段，
Redis 读失败时值是 `celery->inline(redis 不可用)`，不会伪装成正常。

## 三、Redis 里的结构

| key | 类型 | member / value | score |
|---|---|---|---|
| `kb:ingest:queued` | ZSET | `{"id","filename"}` JSON | 入队时间戳 |
| `kb:ingest:active` | ZSET | 同上 | 开始执行时间戳 |
| `kb:ingest:lock:<doc_id>` | STRING | 持有者 token | TTL 31 分钟 |

三个设计点：

1. **member 用 JSON 而不是纯 doc_id**：`get_busy_state()` 要回 `filename` 给前端，
   而 `filename` 可能含任意字符，用 `|` 分隔会切错。
2. **score 兼作僵尸清理**：worker 被 `kill -9` 时锁靠 TTL 过期，
   但 ZSET 成员不会自己消失。每次读状态按 2 小时窗口 `ZREMRANGEBYSCORE` 清一遍，
   否则前端会看到「一直有 2 个任务在处理」的幽灵。
3. **锁 TTL 必须大于任务硬超时**（30 分钟 + 1 分钟余量），否则任务还在跑锁就过期了，
   第二个 worker 会拿到锁重复解析。
4. **宽限期后按 PG 真值核对**。任务可能在 `run_ingest` 之前就崩（依赖缺失、worker 被 kill），
   这时没人执行「从 queued 移除」，成员只能等 2 小时 STALE 清理——期间前端一直显示
   「1 个排队中」而队列其实空了。所以排队超过 `QUEUED_GRACE_S`（5 分钟）的成员，
   读状态时会批量查一次 `documents.status`：已终态或已删除的直接剔除。
   **宽限期的意义**是让正常任务（秒级完成）永远不触发这次查询。

## 四、幂等

三重保障，各管一段：

| 机制 | 挡住什么 |
|---|---|
| `SET NX EX` 锁 | 同一文档被两个 worker 同时执行（`acks_late` 重投、`recovery` 启动重扫、用户连点重解析） |
| `task_id = ingest:<doc_id>` | 同一文档在 broker 里堆积多条消息时，日志里能按 id 归并 |
| `run_ingest` 里 `status IN ('queued','analyzing')` 才写 error | 已 `ready` 的文档不会被迟到的失败标记覆盖 |

**为什么不能只靠 `task_id`**：Celery 不会因为 `task_id` 重复而拒绝投递，
它只是个标识。真正的互斥只能靠外部锁。

## 五、重试

`rag.analyze_document` **自己会把业务失败落成 `status='error'` 并正常返回**：
文件丢失、无文本层、脱敏不可用（fail-closed）。这类失败**不会抛异常**，
所以不会进重试分支——重试三次「文档本来就是坏的」纯属浪费。

能走到重试的只有**意外异常**：数据库连接断开、MinerU 进程被杀、Redis 抖动。
策略是 3 次、指数退避、封顶 5 分钟（MinerU 重启通常 1–2 分钟内能好）。

重试耗尽后必须把文档标 `error`，否则它会永远停在 `analyzing`、前端一直转圈，
而队列里已经没有它的位置——这是最典型的静默丢失。

## 六、部署

`docker-compose.showcase.yml` 新增 `worker` 服务：

```bash
docker compose -f docker-compose.showcase.yml up -d --build webapp worker
```

两个要点：

1. **共用 `kb-webapp-data` 卷**。worker 要读 `UPLOAD_DIR / f"{doc_id}_{filename}"`，
   不挂同一个卷就是「文件不存在」——而且是运行时才发现，不是启动时。
2. **单独起进程而不是在 webapp 里开线程**。解析是分钟级 CPU 密集任务，
   和 HTTP 进程抢 GIL 会直接拖慢问答首字延迟。分开之后两边可以独立扩缩。

并发参数 `-c 4 --max-tasks-per-child=50`：4 个子进程，每个跑满 50 个任务换新进程。
后者是为「吃内存且不一定还回来」的解析任务准备的经验值，不加的话长期跑 RSS 只涨不降。

**启动方式必须是 `python -m celery`，不能直接 `celery`**：

```yaml
command: python -m celery -A webapp.celery_app worker -Q ingest -c 4
environment:
  PYTHONPATH: /app
```

`celery` 是 console_script，`sys.path[0]` 指向 `/usr/local/bin`，`/app` 不进导入路径。
表现是 **worker 启动完全正常、`[tasks]` 里也有任务，但接到第一个任务就
`ModuleNotFoundError: No module named 'pgkit'`**——因为 `webapp` 包是用 `-A` 显式加载的，
而任务体里 `import pgkit` 才真正走 `sys.path` 查找。`-m` 的形式会把 cwd 放进 `sys.path[0]`。

同一个原因要求 `celery_app.py` 里必须有：

```python
app.conf.imports = ("webapp.tasks",)
```

不写的话 worker 的 `[tasks]` 是空的，任务投进来会被判 `NotRegistered` **直接丢弃**
（不是重试，是丢），而且日志里只有一行 WARNING，很容易被当成「worker 慢」。

## 七、实测

**宿主机 smoke**（Windows + 隔离 Redis 库 + `--pool=solo -c 1`）：

| 场景 | 结果 |
|---|---|
| 单任务投递 | `received` → `succeeded`，2.07s / 1.81s（`ANALYZE_SIM_SECONDS=1.8`） |
| 4 任务连投 | 0.6s 后 `active=1 / queued=3`，active 是 `batch-0`，排队是 1/2/3 |
| 10s 后 | `busy=false, active=0, queued=0` |
| 后端回显 | `backend_used: celery`，`get_busy_state().backend == "celery"` |

**容器端到端**（`kb-webapp` + `kb-worker`，prefork 4 并发，真实上传 → 解析入库）：

| 时刻 | 观测 |
|---|---|
| 上传前 | `busy=false, active=0, queued=0, backend=celery` |
| 上传后 0.5s | `active=1, queued=0` |
| 9.5s 后 | `active=0, queued=0`，文档 `status=ready, chunk_count=1` |
| worker 日志 | `celery@<host> ready.` / `[tasks] . kb.ingest_document` / `succeeded in 1.95s` |

**测试**：新增 12 条（8 条无 Redis 依赖 + 4 条有则跑），全仓 **362 passed**。

## 八、已知边界

- **Windows 本地跑 worker 必须 `--pool=solo`**：prefork 依赖 fork，Windows 没有。
  容器里是 Linux，默认 prefork 正常。
- **Celery 锁在 `<5.6`**：5.6+ 的 kombu 要求 `redis-py >= 6.1`，本项目是 5.3.1。
  升 redis-py 是独立的一件事，不该被「加个队列」顺带拖进去。
- **没有 result backend**：任务结果不回传，查状态一律读 PG。
  要「按 task_id 查返回值」的话需要另配 backend，会制造第二个事实源，目前刻意不做。
- **`recovery` 启动重投在某些时序下会让同一文档投两遍**：靠锁兜住了，
  不是"不会发生"，是"发生了也不会重复解析"。
- **幽灵成员的兜底要等 5 分钟宽限期**：宽限期内仍会显示错误的「排队中」。
  想更快就只能让 `run_ingest` 之前的代码路径也写清理逻辑，但那意味着每个可能失败的点都要覆盖，
  收益不如接受 5 分钟窗口。
- **没接 Flower**：要图形化监控需要另起 `celery -A webapp.celery_app flower`。
  当前观测手段是 worker 日志 + `get_busy_state()`。
