"""P5 upstream embedding / rerank 限流退避单测（不触网）。

覆盖从 P2 移植的退避算法：
- 双滑动窗口 RPM/TPM + 共享冷却；
- Retry-After / 指数退避 + 抖动 / 状态码分类；
- embedding：429 重试、配额不重试、4xx 立即失败、网络异常重试；
- rerank：重试成功后排序、耗尽返回 None 优雅降级、TEI 形态回落。
"""
from __future__ import annotations

import pytest

from webapp import providers
from webapp import upstream_rate_limit as up


class FakeLimiter:
    def __init__(self):
        self.acquired: list[int] = []
        self.penalized: list[float] = []

    def acquire(self, tokens: int = 1) -> None:
        self.acquired.append(tokens)

    def penalize(self, seconds: float) -> None:
        self.penalized.append(seconds)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def _reset_limiters():
    up.reset_shared_limiters()
    yield
    up.reset_shared_limiters()


def _disable_windows(monkeypatch, prefix: str, retries: int = 4):
    monkeypatch.setenv(f"{prefix}_RPM", "0")
    monkeypatch.setenv(f"{prefix}_TPM", "0")
    monkeypatch.setenv(f"{prefix}_MAX_RETRIES", str(retries))
    monkeypatch.setenv(f"{prefix}_RETRY_BASE_S", "1")
    monkeypatch.setenv(f"{prefix}_RETRY_MAX_S", "10")


# ---------------------------------------------------------------------------
# 纯算法
# ---------------------------------------------------------------------------

def test_compute_backoff_respects_retry_after_and_caps():
    assert 5.0 <= up.compute_backoff(0, retry_after=5.0) <= 5.25
    assert up.compute_backoff(5, retry_after=999, max_s=30) == 30.0
    for attempt, base in ((0, 1), (1, 2), (2, 4), (3, 8), (5, 30)):
        value = up.compute_backoff(attempt, base_s=1.0, max_s=30.0)
        assert base * 0.8 <= value <= min(30.0, base * 1.2)


def test_parse_retry_after_header_and_body():
    assert up.parse_retry_after({"Retry-After": "1.5"}) == 1.5
    assert up.parse_retry_after({"retry-after": "2"}) == 2.0
    assert up.parse_retry_after({}, '{"retry_after": 3.5}') == 3.5
    assert up.parse_retry_after({}, '{"retry_after_ms": 750}') == 0.75
    assert up.parse_retry_after({}, "请等待 4 秒") == 4.0
    assert up.parse_retry_after({}, "no hint") is None


def test_estimate_tokens_counts_cjk_and_ascii():
    assert up.estimate_tokens("设备配网") >= 4
    assert up.estimate_tokens("hello world") >= 2
    assert up.estimate_tokens([]) == 1


def test_sliding_window_rpm_blocks_until_window_frees():
    clock = FakeClock()
    limiter = up.SlidingWindowLimiter(
        "test-rpm", rpm=2, tpm=0, window_s=1.0,
        clock=clock.clock, sleeper=clock.sleep,
    )
    limiter.acquire(1)
    limiter.acquire(1)
    assert clock.now == 100.0
    limiter.acquire(1)  # 第 3 次触发等待，直到第 1 次滑出 1s 窗口
    assert clock.now >= 101.0
    assert limiter.total_requests == 3
    assert limiter.total_wait_s >= 1.0


def test_sliding_window_tpm_and_penalize_shared_cooldown():
    clock = FakeClock()
    limiter = up.SlidingWindowLimiter(
        "test-tpm", rpm=0, tpm=100, window_s=1.0,
        clock=clock.clock, sleeper=clock.sleep,
    )
    limiter.acquire(60)
    limiter.acquire(60)  # 60+60>100，需等前面 60 滑出
    assert clock.now >= 101.0

    limiter.penalize(2.0)  # 模拟 429 共享冷却
    before = clock.now
    limiter.acquire(1)
    assert clock.now >= before + 2.0
    stats = limiter.stats()
    assert stats["penalty_events"] == 1
    assert stats["total_requests"] == 3


# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------

def _ok_embed(data=(0.1, 0.2)):
    return 200, {"data": [{"index": 0, "embedding": list(data)}]}, {}


def test_embedding_retries_429_then_500_then_success(monkeypatch):
    _disable_windows(monkeypatch, "EMBEDDING", retries=4)
    seq = [
        (429, {"error": "Request was rejected due to rate limiting"}, {"retry-after": "0.5"}),
        (500, "upstream error", {}),
        _ok_embed(),
    ]
    calls = []

    def fake_post(url, payload, api_key="", timeout=60):
        calls.append(payload)
        return seq.pop(0)

    sleeps = []
    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    monkeypatch.setattr(providers.time, "sleep", lambda s: sleeps.append(s))
    p = providers.OpenAILikeEmbeddingProvider(
        "https://x.test/v1", "BAAI/bge-m3", "k", name="external:BAAI/bge-m3",
    )
    vecs = p.embed(["设备配网步骤"])
    assert vecs == [[0.1, 0.2]]
    assert len(calls) == 3
    assert len(sleeps) == 2
    assert 0.5 <= sleeps[0] <= 0.75
    assert 1.6 <= sleeps[1] <= 2.4


def test_embedding_429_penalizes_shared_limiter(monkeypatch):
    monkeypatch.setenv("EMBEDDING_RPM", "300")
    monkeypatch.setenv("EMBEDDING_TPM", "150000")
    monkeypatch.setenv("EMBEDDING_MAX_RETRIES", "2")
    monkeypatch.setenv("EMBEDDING_RETRY_MAX_S", "10")
    seq = [
        (429, {"error": "rate limiting"}, {"retry-after": "0.5"}),
        _ok_embed(),
    ]
    monkeypatch.setattr(providers, "_post_json_ex", lambda *a, **k: seq.pop(0))
    p = providers.OpenAILikeEmbeddingProvider(
        "https://x.test/v1", "BAAI/bge-m3", "k", name="external:BAAI/bge-m3",
    )
    fake = FakeLimiter()
    p.limiter = fake
    assert p.embed(["q"]) == [[0.1, 0.2]]
    assert len(fake.acquired) == 2
    assert len(fake.penalized) == 1
    assert 0.5 <= fake.penalized[0] <= 0.75


def test_embedding_quota_429_fails_fast_without_retry(monkeypatch):
    _disable_windows(monkeypatch, "EMBEDDING", retries=4)
    calls = []
    sleeps = []

    def fake_post(*a, **k):
        calls.append(1)
        return 429, {"error": {"type": "quota_exceeded", "code": "quota_exceeded"}}, {}

    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    monkeypatch.setattr(providers.time, "sleep", lambda s: sleeps.append(s))
    p = providers.OpenAILikeEmbeddingProvider(
        "https://x.test/v1", "BAAI/bge-m3", "k", name="external:BAAI/bge-m3",
    )
    with pytest.raises(RuntimeError) as ei:
        p.embed(["q"])
    assert "配额耗尽" in str(ei.value)
    assert len(calls) == 1
    assert sleeps == []


def test_embedding_400_fails_fast(monkeypatch):
    _disable_windows(monkeypatch, "EMBEDDING", retries=4)
    calls = []

    def fake_post(*a, **k):
        calls.append(1)
        return 400, {"error": "bad request"}, {}

    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    p = providers.OpenAILikeEmbeddingProvider(
        "https://x.test/v1", "BAAI/bge-m3", "k", name="external:BAAI/bge-m3",
    )
    with pytest.raises(RuntimeError) as ei:
        p.embed(["q"])
    assert "HTTP 400" in str(ei.value)
    assert len(calls) == 1


def test_embedding_network_error_retries_then_succeeds(monkeypatch):
    _disable_windows(monkeypatch, "EMBEDDING", retries=3)
    seq = [ConnectionError("reset"), _ok_embed()]

    def fake_post(*a, **k):
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    sleeps = []
    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    monkeypatch.setattr(providers.time, "sleep", lambda s: sleeps.append(s))
    p = providers.OpenAILikeEmbeddingProvider(
        "https://x.test/v1", "BAAI/bge-m3", "k", name="external:BAAI/bge-m3",
    )
    assert p.embed(["q"]) == [[0.1, 0.2]]
    assert len(sleeps) == 1


def test_embedding_local_provider_has_no_rate_window(monkeypatch):
    monkeypatch.setenv("EMBEDDING_RPM", "300")
    monkeypatch.setenv("EMBEDDING_TPM", "150000")
    p = providers.OpenAILikeEmbeddingProvider(
        "http://127.0.0.1:1234/v1", "text-embedding-bge-m3", "",
        name="local:text-embedding-bge-m3",
    )
    assert p.limiter is None


# ---------------------------------------------------------------------------
# Rerank
# ---------------------------------------------------------------------------

def test_rerank_retries_429_and_sorts_scores(monkeypatch):
    _disable_windows(monkeypatch, "RERANK", retries=3)
    seq = [
        (429, {"error": "rate limiting"}, {"retry-after": "0.2"}),
        (200, {"results": [
            {"index": 1, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.1},
        ]}, {}),
    ]
    calls = []

    def fake_post(url, payload, api_key="", timeout=60):
        calls.append(payload)
        return seq.pop(0)

    sleeps = []
    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    monkeypatch.setattr(providers.time, "sleep", lambda s: sleeps.append(s))
    scores = providers.rerank(
        "https://x.test/v1", "BAAI/bge-reranker-v2-m3", "配网",
        ["配网步骤", "账号绑定"], "k",
    )
    assert scores == [0.1, 0.9]
    assert len(calls) == 2
    assert len(sleeps) == 1 and 0.2 <= sleeps[0] <= 0.45


def test_rerank_exhausted_returns_none_without_tei_double_call(monkeypatch):
    _disable_windows(monkeypatch, "RERANK", retries=2)
    calls = []

    def fake_post(url, payload, api_key="", timeout=60):
        calls.append(payload)
        return 429, {"error": "rate limiting"}, {}

    sleeps = []
    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    monkeypatch.setattr(providers.time, "sleep", lambda s: sleeps.append(s))
    scores = providers.rerank(
        "https://x.test/v1", "m", "q", ["a", "b"], "k",
    )
    assert scores is None
    assert len(calls) == 2  # 不应再发一次 TEI payload
    assert len(sleeps) == 1


def test_rerank_quota_429_no_retry_no_tei(monkeypatch):
    _disable_windows(monkeypatch, "RERANK", retries=3)
    calls = []

    def fake_post(url, payload, api_key="", timeout=60):
        calls.append(payload)
        return 429, {"error": {"code": "quota_exceeded", "message": "quota exceeded"}}, {}

    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    msgs = []
    monkeypatch.setattr(providers.log, "warning", lambda fmt, *a, **k: msgs.append(fmt % a))
    assert providers.rerank("https://x.test/v1", "m", "q", ["a", "b"], "k") is None
    assert len(calls) == 1


def test_rerank_tei_fallback_and_doc_truncation(monkeypatch):
    _disable_windows(monkeypatch, "RERANK", retries=2)
    seq = [
        (400, {"error": "invalid payload"}, {}),
        (200, [{"index": 0, "score": 0.2}, {"index": 1, "score": 0.8}], {}),
    ]
    payloads = []

    def fake_post(url, payload, api_key="", timeout=60):
        payloads.append(payload)
        return seq.pop(0)

    monkeypatch.setattr(providers, "_post_json_ex", fake_post)
    long_doc = "x" * 2000
    scores = providers.rerank("https://x.test/v1", "m", "q", [long_doc, "短文档"], "k")
    assert scores == [0.2, 0.8]
    assert len(payloads) == 2
    assert len(payloads[0]["documents"][0]) == 1200
    assert "texts" in payloads[1] and len(payloads[1]["texts"][0]) == 1200