"""队列后端：inline 契约、强制 celery、幂等锁、Redis 状态聚合、失败兜底。

这一层的测试重点不是「Celery 能不能跑」（那是集成测试的事，需要 worker），
而是**后端切换的正确性**和**降级路径**——公司内多人多副本时，
出问题的往往不是主路径，是 broker 抖动那一刻进程做了什么。
"""
import os
import threading
import uuid

import pytest

from webapp import db, queue


@pytest.fixture
def fresh_client():
    queue._reset_client()
    yield
    queue._reset_client()
    os.environ.pop("WEBAPP_REDIS_URL", None)


# ---------------------------------------------------------------- 后端选择

def test_default_backend_is_inline(fresh_client):
    assert queue._backend() == "inline"


def test_forced_celery_backend(fresh_client, monkeypatch):
    monkeypatch.setenv("WEBAPP_QUEUE_BACKEND", "celery")
    assert queue._backend() == "celery"


def test_auto_falls_back_without_redis(fresh_client, monkeypatch):
    """auto 且无 Redis：必须回落 inline，不能挂住。"""
    monkeypatch.setenv("WEBAPP_QUEUE_BACKEND", "auto")
    assert queue._backend() == "inline"


# ---------------------------------------------------------------- 契约

def test_busy_state_keeps_original_contract(fresh_client):
    s = queue.get_busy_state()
    for key in ("busy", "active_count", "queue_count", "active", "queued", "message"):
        assert key in s, f"前端契约字段 {key} 不能少"
    assert isinstance(s["active"], list) and isinstance(s["queued"], list)
    assert s["backend"].startswith("inline")


def test_enqueue_returns_backend_and_runs(fresh_client, monkeypatch):
    done = threading.Event()
    seen = {}

    def fake(doc_id, trace_id=None):
        seen["id"] = doc_id
        done.set()

    monkeypatch.setattr(queue.rag, "analyze_document", fake)
    assert queue.enqueue("doc-enq-1", "a.pdf", None) == "inline"
    assert done.wait(5), "inline 任务没有被执行"
    assert seen["id"] == "doc-enq-1"


# ---------------------------------------------------------------- 幂等

def test_run_ingest_rejects_concurrent_duplicate(fresh_client, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow(doc_id, trace_id=None):
        started.set()
        release.wait(5)

    monkeypatch.setattr(queue.rag, "analyze_document", slow)
    first = {}

    t = threading.Thread(
        target=lambda: first.setdefault("r", queue.run_ingest("doc-dup-1", "a.pdf"))
    )
    t.start()
    assert started.wait(3), "第一个执行者没起来"

    second = queue.run_ingest("doc-dup-1", "a.pdf")
    release.set()
    t.join(5)

    assert second["status"] == "duplicate"
    assert first["r"]["status"] == "done"
    # 锁已释放：同一文档可以再次被处理（重解析/重投递）
    monkeypatch.setattr(queue.rag, "analyze_document", lambda d, trace_id=None: None)
    assert queue.run_ingest("doc-dup-1", "a.pdf")["status"] == "done"


# ---------------------------------------------------------------- 失败兜底

def test_mark_failed_only_touches_unfinished(fresh_client):
    base = "doc-fail-" + uuid.uuid4().hex[:8]
    ids = {st: f"{base}-{st}" for st in ("queued", "analyzing", "ready")}

    conn = db.get_conn()
    try:
        for st, doc_id in ids.items():
            conn.execute(
                "INSERT INTO documents(id,owner_id,filename,status) VALUES (?,?,?,?)",
                (doc_id, "u-test", "x.pdf", st),
            )
        conn.commit()
    finally:
        conn.close()

    for doc_id in ids.values():
        queue.mark_failed(doc_id, "worker 重试耗尽")

    conn = db.get_conn()
    try:
        rows = {
            r["id"]: dict(r)
            for r in conn.execute(
                "SELECT id,status,error_msg FROM documents WHERE id LIKE ?", (f"{base}%",)
            )
        }
        conn.execute("DELETE FROM documents WHERE id LIKE ?", (f"{base}%",))
        conn.commit()
    finally:
        conn.close()

    assert rows[ids["queued"]]["status"] == "error"
    assert rows[ids["analyzing"]]["status"] == "error"
    assert "worker 重试耗尽" in (rows[ids["queued"]]["error_msg"] or "")
    # 已经 ready 的文档不能被失败标记覆盖
    assert rows[ids["ready"]]["status"] == "ready"


# ---------------------------------------------------------------- Redis 状态（本机有才跑）

TEST_REDIS_URL = os.environ.get("WEBAPP_TEST_REDIS_URL", "redis://127.0.0.1:6379/15")


def _redis_up() -> bool:
    try:
        import redis

        c = redis.Redis.from_url(TEST_REDIS_URL, socket_connect_timeout=1)
        c.ping()
        c.flushdb()
        return True
    except Exception:  # noqa: BLE001
        return False


needs_redis = pytest.mark.skipif(not _redis_up(), reason="本机无 Redis（不影响主路径）")


@needs_redis
def test_redis_state_aggregation(fresh_client, monkeypatch):
    monkeypatch.setenv("WEBAPP_REDIS_URL", TEST_REDIS_URL)
    monkeypatch.setenv("WEBAPP_QUEUE_BACKEND", "celery")
    queue._reset_client()

    import redis

    c = redis.Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    c.flushdb()
    try:
        queue._mark(queue.QUEUED_KEY, "d-q", "排队.pdf")
        queue._mark(queue.ACTIVE_KEY, "d-a", "执行中.pdf")

        s = queue.get_busy_state()
        assert s["backend"] == "celery"
        assert s["active_count"] == 1 and s["queue_count"] == 1
        assert s["active"][0]["id"] == "d-a"
        assert s["queued"][0]["filename"] == "排队.pdf"
        assert s["busy"] is True

        # 僵尸清理：两小时前的成员读一次就应被剔除
        c.zadd(queue.QUEUED_KEY, {"stale": 1.0})
        _ = queue.get_busy_state()
        assert c.zscore(queue.QUEUED_KEY, "stale") is None
    finally:
        c.flushdb()


@needs_redis
def test_redis_lock_blocks_second_worker(fresh_client, monkeypatch):
    monkeypatch.setenv("WEBAPP_REDIS_URL", TEST_REDIS_URL)
    monkeypatch.setenv("WEBAPP_QUEUE_BACKEND", "celery")
    queue._reset_client()

    import redis

    c = redis.Redis.from_url(TEST_REDIS_URL, decode_responses=True)
    c.flushdb()
    try:
        token = queue._acquire("d-lock")
        assert token is not None
        # 第二个 worker 拿不到
        assert queue._acquire("d-lock") is None
        queue._release("d-lock", token)
        # 释放后可再拿
        t2 = queue._acquire("d-lock")
        assert t2 is not None
        queue._release("d-lock", t2)
    finally:
        c.flushdb()
