"""文档解析队列：Celery + Redis 为主，进程内线程为**显式降级**。

## 这一层解决什么

之前这里是 `threading.Semaphore + dict` 的演示替身：只在单进程内有效，
多副本部署时每个副本各算各的「繁忙」，任务也只活在进程里（重启即丢）。
公司内多人多副本使用时，需要三件事同时成立：

| 需求 | 做法 |
|---|---|
| 状态跨副本一致 | 活跃 / 排队集合落 Redis（ZSET），不再用进程内 dict |
| 同一文档不重复解析 | `SET NX EX` 锁，key = `kb:ingest:lock:<doc_id>` |
| broker 挂了不能静默 | Redis 不可达时回落进程内线程，并在 `get_busy_state()` 里带 `backend` 说明 |

## 三种后端

`WEBAPP_QUEUE_BACKEND`：

| 值 | 行为 |
|---|---|
| `auto`（默认） | celery 已安装 **且** Redis ping 通 → `celery`，否则 `inline` |
| `celery` | 强制投递到 Celery；投递失败当场回落 inline 并记日志 |
| `inline` | 强制进程内线程（单测 / 无 Redis 环境） |

`auto` 之所以要探测 Redis 而不是只看「celery 装了没」：
装了 celery 但没有 broker 时，`apply_async` 会挂到连接超时才失败，
上传接口会被拖住 10 秒以上——这比直接降级难查得多。

## Redis 里的结构

| key | 类型 | 内容 |
|---|---|---|
| `kb:ingest:queued` | ZSET | member = `{"id","filename"}`，score = 入队时间戳 |
| `kb:ingest:active` | ZSET | 同上，score = 开始执行时间戳 |
| `kb:ingest:lock:<doc_id>` | STRING | 持有者标识，TTL = 硬超时 + 60s |

ZSET 的 score 兼作**僵尸清理**依据：worker 被 `kill -9` 时锁会靠 TTL 过期，
但 ZSET 成员不会自己消失。`get_busy_state()` 每次读都按 `STALE_AFTER` 清一遍，
否则前端会看到「一直有 2 个任务在处理」的幽灵状态。

## 契约

`get_busy_state()` 原有 6 个字段（`busy / active_count / queue_count /
active / queued / message`）一个没动，只**新增** `backend`。
前端 `/api/system/busy` 不用改。
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import threading
import time
import uuid

from webapp import db, rag

log = logging.getLogger("webapp.queue")

MAX_CONCURRENT_INGEST = 2      # inline 后端的并发上限（演示体感）
LOCK_TTL_S = 31 * 60           # Celery 硬超时 30min + 60s 余量
STALE_AFTER_S = 2 * 3600       # ZSET 成员超过 2 小时视为僵尸，读时清掉
QUEUED_GRACE_S = 5 * 60        # 排队超过 5 分钟仍未开始 → 查 PG 真值核对

QUEUED_KEY = "kb:ingest:queued"
ACTIVE_KEY = "kb:ingest:active"
LOCK_PREFIX = "kb:ingest:lock:"

# ---------------------------------------------------------------- Redis 客户端

_client_lock = threading.Lock()
_client = None          # redis.Redis | False（False 表示探测过且不可用）
_client_url = ""


def _redis_url() -> str:
    return (os.environ.get("WEBAPP_REDIS_URL") or "").strip()


def _reset_client() -> None:
    global _client, _client_url
    with _client_lock:
        _client = None
        _client_url = ""


def _redis():
    """返回可用的 Redis 客户端；不可用返回 None（**不抛**）。"""
    global _client, _client_url
    url = _redis_url()
    if not url:
        return None
    with _client_lock:
        if _client is False and _client_url == url:
            return None
        if _client is None or _client_url != url:
            try:
                import redis  # 延迟 import：没有 redis 包时整层直接降级

                cli = redis.Redis.from_url(
                    url, decode_responses=True,
                    socket_connect_timeout=1, socket_timeout=2,
                )
                cli.ping()
                _client = cli
                _client_url = url
            except Exception as exc:  # noqa: BLE001
                log.warning("Redis 不可用，队列降级为进程内：%s", exc)
                _client = False
                _client_url = url
                return None
        return _client or None


def _celery_available() -> bool:
    return importlib.util.find_spec("celery") is not None


def _backend() -> str:
    mode = (os.environ.get("WEBAPP_QUEUE_BACKEND") or "auto").strip().lower()
    if mode in ("celery", "inline"):
        return mode
    return "celery" if (_celery_available() and _redis() is not None) else "inline"


# ---------------------------------------------------------------- 状态登记

def _now() -> float:
    return time.time()


def _member(doc_id: str, filename: str) -> str:
    return json.dumps({"id": doc_id, "filename": filename}, ensure_ascii=False)


def _mark(key: str, doc_id: str, filename: str) -> None:
    r = _redis()
    if r is None:
        return
    try:
        r.zadd(key, {_member(doc_id, filename): _now()})
    except Exception as exc:  # noqa: BLE001
        log.warning("写队列状态失败（不影响业务）：%s", exc)


def _unmark(key: str, doc_id: str, filename: str) -> None:
    r = _redis()
    if r is None:
        return
    try:
        r.zrem(key, _member(doc_id, filename))
    except Exception:  # noqa: BLE001
        pass


def _clear_stale(r) -> None:
    cutoff = _now() - STALE_AFTER_S
    try:
        r.zremrangebyscore(QUEUED_KEY, "-inf", cutoff)
        r.zremrangebyscore(ACTIVE_KEY, "-inf", cutoff)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- 幂等锁

_inline_running: set[str] = set()
_inline_lock = threading.Lock()


def _acquire(doc_id: str) -> str | None:
    """拿到执行权返回 token，拿不到返回 None。"""
    r = _redis()
    if r is not None:
        token = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            if r.set(f"{LOCK_PREFIX}{doc_id}", token, nx=True, ex=LOCK_TTL_S):
                return token
            return None
        except Exception:  # noqa: BLE001
            pass   # Redis 抖动时退回进程内锁，不能让解析因此跑不动
    with _inline_lock:
        if doc_id in _inline_running:
            return None
        _inline_running.add(doc_id)
        return "inline"


def _release(doc_id: str, token: str) -> None:
    r = _redis()
    if r is not None:
        try:
            # 只删自己持有的锁，避免把别人的锁删掉
            if r.get(f"{LOCK_PREFIX}{doc_id}") == token:
                r.delete(f"{LOCK_PREFIX}{doc_id}")
        except Exception:  # noqa: BLE001
            pass
    with _inline_lock:
        _inline_running.discard(doc_id)


# ---------------------------------------------------------------- 执行体

def run_ingest(doc_id: str, filename: str, trace_id: str | None = None,
               source: str = "inline") -> dict:
    """两种后端共用的执行体：加锁 → 标活跃 → 解析 → 收尾。"""
    token = _acquire(doc_id)
    if token is None:
        log.info("文档 %s 已有执行者，跳过重复投递（source=%s）", doc_id, source)
        return {"status": "duplicate", "doc_id": doc_id}

    _unmark(QUEUED_KEY, doc_id, filename)
    _mark(ACTIVE_KEY, doc_id, filename)
    t0 = _now()
    try:
        rag.analyze_document(doc_id, trace_id=trace_id)
        return {"status": "done", "doc_id": doc_id, "source": source,
                "elapsed_ms": int((_now() - t0) * 1000)}
    finally:
        _unmark(ACTIVE_KEY, doc_id, filename)
        _release(doc_id, token)


def mark_failed(doc_id: str, message: str) -> None:
    """重试耗尽后的兜底：不让文档停在 analyzing。已有终态的文档不动。"""
    try:
        conn = db.get_conn()
        try:
            conn.execute(
                "UPDATE documents SET status='error', error_msg=?, updated_at=? "
                "WHERE id=? AND status IN ('queued','analyzing')",
                (message, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), doc_id),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        log.error("标记文档失败状态时出错 doc=%s: %s", doc_id, exc)


# ---------------------------------------------------------------- inline 后端

_sem = threading.Semaphore(MAX_CONCURRENT_INGEST)
_inline_active: dict[str, str] = {}
_inline_queued: list[dict] = []


def _inline_enqueue(doc_id: str, filename: str, trace_id: str | None) -> None:
    if _redis() is not None:
        _mark(QUEUED_KEY, doc_id, filename)
    with _inline_lock:
        _inline_queued.append({"id": doc_id, "filename": filename})

    def _run() -> None:
        _sem.acquire()
        try:
            with _inline_lock:
                _inline_queued[:] = [q for q in _inline_queued if q["id"] != doc_id]
                _inline_active[doc_id] = filename
            try:
                run_ingest(doc_id, filename, trace_id, source="inline")
            except Exception as exc:  # noqa: BLE001 - 线程池后端没人接异常，必须自己标失败
                log.exception("inline 入库异常 doc=%s", doc_id)
                mark_failed(doc_id, f"解析异常：{type(exc).__name__}: {str(exc)[:200]}")
        finally:
            with _inline_lock:
                _inline_active.pop(doc_id, None)
            _sem.release()

    threading.Thread(target=_run, daemon=True, name=f"ingest-{doc_id[:8]}").start()


# ---------------------------------------------------------------- 对外入口

def enqueue(doc_id: str, filename: str, trace_id: str | None = None) -> str:
    """投递一份文档的解析任务，返回实际使用的后端名（`celery` / `inline`）。"""
    backend = _backend()

    if backend == "celery":
        _mark(QUEUED_KEY, doc_id, filename)
        try:
            from webapp import tasks   # 延迟 import：只有真投递时才需要 celery

            tasks.ingest_document.apply_async(
                args=[doc_id, filename, trace_id],
                queue="ingest",
                task_id=f"ingest:{doc_id}",
            )
            return "celery"
        except Exception as exc:  # noqa: BLE001
            # 投递失败当场降级：上传接口不能因为 broker 抖动就 500
            log.error("Celery 投递失败，降级进程内执行 doc=%s: %s", doc_id, exc)
            _unmark(QUEUED_KEY, doc_id, filename)

    _inline_enqueue(doc_id, filename, trace_id)
    return "inline"


def _alive_doc_ids(ids: list[str]) -> set[str] | None:
    """查 PG：这些 id 里哪些还处于未完成态。查不到返回 None（调用方保守放行）。"""
    if not ids:
        return set()
    try:
        conn = db.get_conn()
        try:
            placeholders = ",".join("?" * len(ids))
            rows = conn.execute(
                f"SELECT id FROM documents WHERE status IN ('queued','analyzing') "
                f"AND id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
            return {r["id"] for r in rows}
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return None


def _drop_ghosts(r, key: str, members, now: float) -> list[dict]:
    """宽限期后仍在的成员按 PG 真值核对，文档已终态/已删除的剔除。

    **为什么需要这一步**：任务可能在 `run_ingest` 之前就崩（依赖缺失、worker 被 kill），
    这时没人执行 `_unmark(QUEUED)`，ZSET 成员只能等 2 小时 STALE 清理——
    期间前端一直显示「1 个排队中」，而队列里其实什么都没有。
    先让成员活过宽限期再查库，正常任务（秒级完成）永远不会触发 DB 查询。
    """
    suspicious = [(raw, json.loads(raw)) for raw, score in members if now - score > QUEUED_GRACE_S]
    dropped: set[str] = set()
    if suspicious:
        alive = _alive_doc_ids([obj["id"] for _, obj in suspicious])
        if alive is not None:      # None = 查不到真值，宁可显示幽灵也不误删正常任务
            dropped = {raw for raw, obj in suspicious if obj["id"] not in alive}
            if dropped:
                try:
                    r.zrem(key, *dropped)
                except Exception:  # noqa: BLE001
                    pass
    return [json.loads(raw) for raw, _score in members if raw not in dropped]


def _redis_busy_state(backend: str) -> dict:
    r = _redis()
    if r is None:
        raise RuntimeError("Redis 不可用")
    _clear_stale(r)
    now = _now()
    active = _drop_ghosts(r, ACTIVE_KEY, r.zrange(ACTIVE_KEY, 0, -1, withscores=True), now)
    queued = _drop_ghosts(r, QUEUED_KEY, r.zrange(QUEUED_KEY, 0, -1, withscores=True), now)
    return _format_state(active, queued, backend)


def _inline_busy_state(backend: str) -> dict:
    with _inline_lock:
        active = [{"id": k, "filename": v} for k, v in _inline_active.items()]
        queued = list(_inline_queued)
    return _format_state(active, queued, backend)


def _format_state(active: list[dict], queued: list[dict], backend: str) -> dict:
    busy = bool(active) or bool(queued)
    if busy:
        msg = (
            f"上传分析繁忙：{len(active)} 个任务处理中，{len(queued)} 个排队中，"
            "新上传将依次等待。"
        )
    else:
        msg = "系统空闲，可即时分析。"
    return {
        "busy": busy,
        "active_count": len(active),
        "queue_count": len(queued),
        "active": active,
        "queued": queued,
        "message": msg,
        "backend": backend,
    }


def get_busy_state() -> dict:
    """繁忙状态。Redis 读失败时回落进程内，并在 backend 里写明原因。"""
    backend = _backend()
    if backend == "celery":
        try:
            return _redis_busy_state("celery")
        except Exception as exc:  # noqa: BLE001
            log.warning("读取 Redis 队列状态失败，回落到进程内视图：%s", exc)
            return _inline_busy_state("celery->inline(redis 不可用)")
    return _inline_busy_state("inline")
