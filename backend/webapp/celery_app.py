"""Celery 应用：文档解析队列（broker = Redis，**不用 result backend**）。

## 为什么不用 result backend

任务的「真值」是 `documents.status` / `parse_meta`，在 PostgreSQL 里。
再把结果存一份到 Redis 会制造第二个事实源：worker 写成功、回传失败时，
两边状态会打架。Celery 在这里只负责**投递与执行**，不负责状态查询。

## 多人大量使用下的几个关键配置

| 配置 | 值 | 为什么 |
|---|---|---|
| `worker_prefetch_multiplier` | 1 | 解析是分钟级任务，预取会把这些任务囤在一个 worker 手里，别的 worker 空转 |
| `task_acks_late` | True | worker 崩了任务回队列重投，而不是「已确认但没跑」 |
| `task_reject_on_worker_lost` | True | 同上，配合 acks_late |
| `task_time_limit` | 1800s | 硬超时。MinerU 大文件可能跑十几分钟，但必须有上限 |
| `task_soft_time_limit` | 1500s | 软超时先抛 `SoftTimeLimitExceeded`，给任务一个收尾机会 |
| `broker_transport_options.visibility_timeout` | 3600s | **必须大于硬超时**，否则任务还在跑就被重新投递，同一份文档被解析两遍 |
| `task_default_queue` | `ingest` | 独立队列：后续加 `maintenance` / `eval` 队列时不会互相饿死 |

## 重投与幂等

`acks_late` + 崩溃重投意味着**同一任务可能被执行两次**。幂等不在这一层做：
`webapp.queue.run_ingest` 用 Redis 锁（`kb:ingest:lock:<doc_id>`）保证同一文档
同时只有一个执行者，第二个直接返回 `duplicate`。

## 启动

```bash
celery -A webapp.celery_app worker -Q ingest -c 4 -l info --max-tasks-per-child=50
```

`--max-tasks-per-child` 是为解析这类「会吃内存且不一定还回来」的任务准备的：
每 50 个任务换一个子进程，避免长期运行后 RSS 只涨不降。
"""
from __future__ import annotations

import os

from celery import Celery


def broker_url() -> str:
    """broker 地址：优先专用变量，其次复用 `WEBAPP_REDIS_URL`，最后本机默认。"""
    return (
        os.environ.get("WEBAPP_CELERY_BROKER_URL")
        or os.environ.get("WEBAPP_REDIS_URL")
        or "redis://127.0.0.1:12605/0"
    )


app = Celery("p5kb", broker=broker_url())

app.conf.update(
    # **必须显式声明**：不写的话 worker 启动后 [tasks] 是空的，
    # 任务投进来会被判 NotRegistered 并直接丢弃（不是重试，是丢）。
    imports=("webapp.tasks",),

    task_serializer="json",
    accept_content=["json"],
    result_backend=None,
    task_ignore_result=True,

    task_default_queue="ingest",
    task_routes={"kb.ingest_document": {"queue": "ingest"}},

    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,

    task_time_limit=1800,
    task_soft_time_limit=1500,
    broker_transport_options={"visibility_timeout": 3600},
    broker_connection_retry_on_startup=True,

    task_track_started=True,
    # 任务摘要进日志；payload 不进（可能带文件名等业务信息）
    worker_send_task_events=False,
    task_send_sent_event=False,
)
