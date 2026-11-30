"""Celery 任务定义。任务体只有一层：转交给 `webapp.queue.run_ingest`。

## 为什么执行逻辑不写在这里

`run_ingest` 要同时服务两种后端（Celery worker / 进程内降级线程），
执行体、Redis 状态登记、幂等锁都在那里。本文件只负责：
**重试策略**与**重试耗尽后的兜底标记**——这两件事只有 Celery 该知道。

## 什么时候会重试

`rag.analyze_document` 自己会把**业务失败**（文件丢失、无文本层、脱敏不可用）
落成 `documents.status='error'` 并正常返回，**不会抛异常**。
所以能走到重试分支的只有**意外异常**：数据库连接断开、MinerU 进程被杀、
Redis 抖动。这类失败重试有意义，且不会把「文档本身坏了」误重试三次。

## 重试耗尽之后

必须把文档标成 `error`：否则它会永远停在 `analyzing`，前端一直转圈，
而队列里已经没有它的位置——这就是最典型的「静默丢失」。
"""
from __future__ import annotations

from webapp.celery_app import app


@app.task(
    bind=True,
    name="kb.ingest_document",
    max_retries=3,
    default_retry_delay=30,
    acks_late=True,
)
def ingest_document(self, doc_id: str, filename: str, trace_id: str | None = None) -> dict:
    """解析一份文档。返回值只用于日志/调试，真值在 `documents` 表。"""
    from webapp import queue

    try:
        return queue.run_ingest(doc_id, filename, trace_id, source="celery")
    except Exception as exc:
        if self.request.retries >= self.max_retries:
            # 兜底：不让文档停在 analyzing 无人知道
            queue.mark_failed(doc_id, f"解析任务重试 {self.max_retries} 次后仍失败：{type(exc).__name__}: {exc}")
            raise
        # 指数退避封顶 5 分钟：MinerU 重启通常 1–2 分钟内能好
        countdown = min(30 * (2 ** self.request.retries), 300)
        raise self.retry(exc=exc, countdown=countdown)
