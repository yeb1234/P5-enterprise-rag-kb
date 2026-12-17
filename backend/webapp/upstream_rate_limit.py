"""外部检索上游（embedding / rerank）的客户端限流与退避工具。

本文件从 P2 的 `backend/app/services/upstream_rate_limit.py` 移植，适配 P5 `webapp`
的零额外依赖约束（只用标准库），供 `providers.py` 的 embedding / rerank 客户端共用。

硅基流动公开限流（2026-12）：
- Embedding：RPM 2000-10000，TPM 500,000-10,000,000
- Reranker：RPM 2000，TPM 500,000
平台按模型实时负载动态限流，实际可用值可能低于表内下限；超限统一返回 HTTP 429。

策略（与 P2 一致）：
1. 客户端按 RPM/TPM 双滑动窗口主动控速，默认取公开下限约 15%-30%；
2. 429 优先看 Retry-After，没有就指数退避 + 抖动；
3. 收到 429 后设置进程内冷却时间，让并发线程一起等，避免持续撞墙；
4. 只重试 408/409/425/429/5xx 与网络异常；4xx 参数/鉴权错误立即失败；
5. `quota_exceeded`（额度耗尽）不重试，避免白烧时间。

配置环境变量（与 P2 同名，未配置时使用保守默认值）：
- EMBEDDING_RPM / EMBEDDING_TPM / EMBEDDING_MAX_RETRIES
  / EMBEDDING_RETRY_BASE_S / EMBEDDING_RETRY_MAX_S
- RERANK_RPM / RERANK_TPM / RERANK_MAX_RETRIES
  / RERANK_RETRY_BASE_S / RERANK_RETRY_MAX_S
"""
from __future__ import annotations

import logging
import os
import random
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# 可以安全重试的 HTTP 状态码
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})

_RATE_REASON_RE = re.compile(r"\b(RPH|RPD|RPM|TPD|TPM|IPM|IPD)\b", re.IGNORECASE)

# 默认值对齐 P2 `.env.example`：约为公开下限的 15%-30%，留足安全余量。
_DEFAULTS = {
    "embedding": {
        "rpm": 300,
        "tpm": 150_000,
        "max_retries": 5,
        "retry_base_s": 1.0,
        "retry_max_s": 30.0,
    },
    "rerank": {
        "rpm": 300,
        "tpm": 100_000,
        "max_retries": 4,
        "retry_base_s": 1.0,
        "retry_max_s": 20.0,
    },
}


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        logger.warning("环境变量 %s=%r 不是整数，回落默认 %s", name, raw, default)
        return default


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        logger.warning("环境变量 %s=%r 不是数字，回落默认 %s", name, raw, default)
        return default


def get_upstream_config(kind: str) -> dict:
    """读取 embedding / rerank 的限速与重试参数。

    每次调用现读环境变量（成本可忽略），便于测试通过 monkeypatch 切换配置；
    也可在运行时用 `reset_shared_limiters()` 清空旧窗口后热更新。
    """
    key = "rerank" if kind == "rerank" else "embedding"
    d = _DEFAULTS[key]
    prefix = "RERANK" if key == "rerank" else "EMBEDDING"
    return {
        "rpm": max(0, _env_int(f"{prefix}_RPM", d["rpm"])),
        "tpm": max(0, _env_int(f"{prefix}_TPM", d["tpm"])),
        "max_retries": max(1, _env_int(f"{prefix}_MAX_RETRIES", d["max_retries"])),
        "retry_base_s": max(0.05, _env_float(f"{prefix}_RETRY_BASE_S", d["retry_base_s"])),
        "retry_max_s": max(0.05, _env_float(f"{prefix}_RETRY_MAX_S", d["retry_max_s"])),
    }


def is_loopback_url(url: str) -> bool:
    """本地回环端点（LM Studio / 自建 TEI）不套用硅基流动的限速窗口。"""
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except Exception:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


def estimate_tokens(texts: str | list[str]) -> int:
    """粗略估算 token 数，用于限速窗口记账。

    中文按 1 字 ≈ 1 token、其余按 4 字符 ≈ 1 token 保守估算；只用于限速，不参与计费。
    """
    if isinstance(texts, str):
        items = [texts]
    else:
        items = list(texts or [])
    if not items:
        return 1
    total = 0.0
    for text in items:
        if not text:
            continue
        cjk = 0
        for ch in text:
            code = ord(ch)
            if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
                cjk += 1
        other = len(text) - cjk
        total += cjk + other / 4.0
    return max(1, int(total) + 2)


def parse_retry_after(headers, body_text: str = "") -> float | None:
    """从响应头 / 响应体里提取建议等待秒数；没有就返回 None。"""
    raw = None
    if headers is not None:
        try:
            raw = headers.get("Retry-After") or headers.get("retry-after")
        except Exception:
            raw = None
    if raw:
        value = str(raw).strip()
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                dt = parsedate_to_datetime(value)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
            except Exception:
                pass
    if body_text:
        # 兼容 JSON 字段与中文提示，例如 "retry_after": 5 / "请等待 5 秒"
        for pattern in (
            r'"?retry_after"?\s*[:：]\s*(\d+(?:\.\d+)?)',
            r'"?retry_after_ms"?\s*[:：]\s*(\d+(?:\.\d+)?)',
            r'(?:请等待|等待|retry after)\s*[:：]?\s*(\d+(?:\.\d+)?)\s*(?:s|秒|ms|毫秒)?',
        ):
            match = re.search(pattern, body_text, re.IGNORECASE)
            if match:
                value = float(match.group(1))
                if "ms" in pattern and "retry_after_ms" in pattern:
                    value /= 1000.0
                return max(0.0, value)
    return None


def classify_rate_limit_reason(body_text: str = "") -> str:
    """从 429 响应里识别被限的是哪类指标，便于日志定位。"""
    if not body_text:
        return "未知指标"
    matched = _RATE_REASON_RE.findall(body_text)
    if matched:
        seen: list[str] = []
        for item in matched:
            upper = item.upper()
            if upper not in seen:
                seen.append(upper)
        return "/".join(seen)
    return "动态限流"


def compute_backoff(
    attempt: int,
    *,
    base_s: float = 1.0,
    max_s: float = 30.0,
    retry_after: float | None = None,
) -> float:
    """计算本次重试等待秒数（attempt 从 0 开始）。

    有 Retry-After 就听服务端的（加一点正向抖动避免闹钟效应）；
    否则按 base_s * 2^attempt 指数退避并加 0.8-1.2 的抖动，上限 max_s。
    """
    max_s = max(0.05, float(max_s))
    if retry_after is not None:
        return min(max_s, max(0.05, float(retry_after)) + random.uniform(0.0, 0.25))
    exp = min(max_s, max(0.05, float(base_s)) * (2 ** min(attempt, 10)))
    return min(max_s, max(0.05, exp * random.uniform(0.8, 1.2)))


class SlidingWindowLimiter:
    """线程安全的 RPM + TPM 双滑动窗口限速器。

    进程内共享：同一时刻有多条检索线程，必须一起排队，否则单线程限速没用。
    """

    def __init__(
        self,
        name: str,
        *,
        rpm: int,
        tpm: int,
        window_s: float = 60.0,
        clock=time.monotonic,
        sleeper=time.sleep,
    ):
        self.name = name
        self.rpm = max(1, int(rpm or 0)) if rpm and rpm > 0 else 0
        self.tpm = max(1, int(tpm or 0)) if tpm and tpm > 0 else 0
        self.window_s = max(0.05, float(window_s))
        self._clock = clock
        self._sleeper = sleeper
        self._lock = threading.Lock()
        self._requests: deque[float] = deque()
        self._tokens_log: deque[tuple[float, int]] = deque()
        self._tokens_used = 0
        self._cooldown_until = 0.0
        # 简单统计，便于测试和排查
        self.total_requests = 0
        self.total_tokens = 0
        self.total_wait_s = 0.0
        self.penalty_events = 0

    def _purge(self, now: float) -> None:
        cutoff = now - self.window_s
        while self._requests and self._requests[0] <= cutoff:
            self._requests.popleft()
        while self._tokens_log and self._tokens_log[0][0] <= cutoff:
            _, tok = self._tokens_log.popleft()
            self._tokens_used = max(0, self._tokens_used - tok)

    def _wait_needed(self, now: float, tokens: int) -> float:
        wait = 0.0
        if self._cooldown_until > now:
            wait = max(wait, self._cooldown_until - now)
        if self.rpm and len(self._requests) >= self.rpm:
            wait = max(wait, self._requests[0] + self.window_s - now)
        if self.tpm and self._tokens_used + tokens > self.tpm:
            need = self._tokens_used + tokens - self.tpm
            freed = 0
            for ts, tok in self._tokens_log:
                freed += tok
                if freed >= need:
                    wait = max(wait, ts + self.window_s - now)
                    break
            else:
                wait = max(wait, self.window_s)
        return max(0.0, wait)

    def acquire(self, tokens: int = 1) -> None:
        """阻塞直到窗口允许发一个请求，并记入窗口。"""
        tokens = max(1, int(tokens))
        # 单次请求本身超过整分钟预算时不至于永久阻塞：允许单独放行，由服务端兜底
        effective_tokens = tokens
        if self.tpm and tokens > self.tpm:
            logger.warning(
                "%s 单请求估算 token=%s 超过 TPM=%s，仍放行并交由服务端限流兜底",
                self.name,
                tokens,
                self.tpm,
            )
            effective_tokens = self.tpm
        waited_total = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._purge(now)
                wait = self._wait_needed(now, effective_tokens)
                if wait <= 0:
                    self._requests.append(now)
                    self._tokens_log.append((now, effective_tokens))
                    self._tokens_used += effective_tokens
                    self.total_requests += 1
                    self.total_tokens += tokens
                    self.total_wait_s += waited_total
                    return
            sleep_s = min(max(wait, 0.01), 1.0)
            self._sleeper(sleep_s)
            waited_total += sleep_s

    def penalize(self, seconds: float) -> None:
        """收到 429 后让所有线程一起冷却，避免继续撞限流。"""
        seconds = max(0.05, float(seconds))
        with self._lock:
            target = self._clock() + seconds
            if target > self._cooldown_until:
                self._cooldown_until = target
            self.penalty_events += 1

    def stats(self) -> dict:
        with self._lock:
            return {
                "name": self.name,
                "rpm": self.rpm,
                "tpm": self.tpm,
                "total_requests": self.total_requests,
                "total_tokens": self.total_tokens,
                "total_wait_s": round(self.total_wait_s, 3),
                "penalty_events": self.penalty_events,
            }


_limiters: dict[str, SlidingWindowLimiter] = {}
_limiters_lock = threading.Lock()


def get_shared_limiter(name: str, *, rpm: int, tpm: int, window_s: float = 60.0) -> SlidingWindowLimiter:
    """按 name+rpm+tpm 复用进程内限速器，保证多线程/多客户端共享额度。"""
    key = f"{name}:{rpm}:{tpm}:{window_s}"
    with _limiters_lock:
        limiter = _limiters.get(key)
        if limiter is None:
            limiter = SlidingWindowLimiter(name, rpm=rpm, tpm=tpm, window_s=window_s)
            _limiters[key] = limiter
        return limiter


def reset_shared_limiters() -> None:
    """测试或配置热重载时清空进程内限速器。"""
    with _limiters_lock:
        _limiters.clear()