"""链路耗时分段与滑窗分位统计。

回答的是两个不同的问题，别混在一起看：

- **这一次请求慢在哪**：`StageTimer` 把一次请求切成若干段，`done` 事件里带出去，
  用户/排障的人能直接看到「检索 180ms、生成 620ms、落库 8ms」。
- **最近一批请求稳不稳**：环形缓冲 + p50/p95/p99，`GET /api/system/latency` 读。

三条刻意取舍：

1. **不落库**。指标写库本身就是性能问题；500 条样本看趋势够用。要长期留存应该接
   Prometheus / OTLP，而不是自己再造一张时序表——那会把「可观测」做成第二个业务库。
2. **不记问题内容**。只记「阶段名 + 毫秒」。问题里可能有业务信息与用户输入，
   指标系统不该成为第二份 PII 副本。
3. **不引 numpy**。sorted + 取下标能算完的分位数，不值得多一个二进制依赖。

边界：进程内内存。多副本时每个副本各算各的，读到的不是全局视图——这也是为什么
它只用来做「本机回归对比」，不是 SLO 仪表盘。
"""
from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from typing import Iterator

# 每个 kind 留多少条：够算有意义的 p99（至少 100 条），又不至于把内存吃成变量。
WINDOW = 500

_LOCK = threading.Lock()
_RING: dict[str, deque] = defaultdict(lambda: deque(maxlen=WINDOW))


class StageTimer:
    """一次请求内的分段计时。

    区分**时长**和**时刻**，这两者混在一个字典里会让占比算出天文数字：

    - `stage()` / `add()`：时长，参与 `share_pct` 与 `unaccounted_ms`；
    - `point()`：时刻（距起点的偏移），比如首字时间 `ttft`。它本身不是一段耗时，
      不能拿去算占比，单独放 `marks`。

    `snapshot()` 的 total 是**墙钟**，stages 之和不等于 total 是正常的——
    差额是没被显式计时的代码，如实报成 `unaccounted_ms`，不强行凑数。
    """

    __slots__ = ("_t0", "kind", "stages", "marks")

    def __init__(self, kind: str = ""):
        self._t0 = time.perf_counter()
        self.kind = kind
        self.stages: dict[str, float] = {}
        self.marks: dict[str, float] = {}

    @contextmanager
    def stage(self, name: str) -> Iterator[None]:
        t = time.perf_counter()
        try:
            yield
        finally:
            self.stages[name] = self.stages.get(name, 0.0) + (time.perf_counter() - t) * 1000

    def add(self, name: str, ms: float) -> None:
        """补记一段已经量好的时长（比如生成循环的 finally 里）。"""
        self.stages[name] = self.stages.get(name, 0.0) + float(ms)

    def point(self, name: str, ms: float | None = None) -> None:
        """记一个时刻（距 timer 起点的毫秒偏移）。不传 ms 就取当前时刻。"""
        self.marks[name] = self.elapsed_ms() if ms is None else float(ms)

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self._t0) * 1000

    def snapshot(self) -> dict:
        total = self.elapsed_ms()
        stages = {k: round(v, 1) for k, v in self.stages.items()}
        # 占比封顶 100：调用方补记的时长若超过墙钟（跨线程/漏计时），
        # 报 100% 是「这段几乎占满」，报 2700000% 只会让人以为代码坏了。
        share = {k: round(min(100.0, v / total * 100), 1) if total > 0 else 0.0
                 for k, v in stages.items()}
        return {
            "total_ms": round(total, 1),
            "stages": stages,
            "share_pct": share,
            "marks": {k: round(v, 1) for k, v in self.marks.items()},
            "unaccounted_ms": round(max(total - sum(stages.values()), 0.0), 1),
        }


def _percentile(sorted_vals: list[float], q: float) -> float:
    """最近秩法（nearest-rank）：第 ceil(q·n) 个样本。

    不插值。延迟是长尾分布，插值会造出一个实际不存在的「p99」，
    看板好看但对排障没用。
    """
    if not sorted_vals:
        return 0.0
    n = len(sorted_vals)
    idx = max(0, min(n - 1, math.ceil(q * n) - 1))
    return sorted_vals[idx]


def _summary(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    s = sorted(values)
    return {
        "count": len(s),
        "p50": round(_percentile(s, 0.50), 1),
        "p95": round(_percentile(s, 0.95), 1),
        "p99": round(_percentile(s, 0.99), 1),
        "max": round(s[-1], 1),
        "mean": round(sum(s) / len(s), 1),
    }


def record(kind: str, snap: dict) -> None:
    """记一条样本。写失败一律吞掉——指标不能反过来把业务打挂。"""
    try:
        with _LOCK:
            _RING[kind].append({"ts": time.time(), **snap})
    except Exception:  # noqa: BLE001
        pass


def report(kind: str | None = None, window: int = 200) -> dict:
    """按 kind 出分位表。`window` 取最近 N 条，避免把很久以前的样本混进来。"""
    with _LOCK:
        kinds = [kind] if kind else sorted(_RING)
        data = {k: list(_RING[k])[-window:] for k in kinds}

    out: dict[str, dict] = {}
    for k, rows in data.items():
        if not rows:
            out[k] = {"count": 0}
            continue
        stage_names = sorted({n for r in rows for n in (r.get("stages") or {})})
        stages = {}
        for name in stage_names:
            vals = [(r.get("stages") or {}).get(name) for r in rows]
            stages[name] = _summary([v for v in vals if isinstance(v, (int, float))])
        out[k] = {
            "count": len(rows),
            "total": _summary([r["total_ms"] for r in rows if "total_ms" in r]),
            "stages": stages,
            "last_ts": rows[-1].get("ts"),
        }
    return {"generated_at": time.time(), "window": window,
            # 多 worker 时环形缓冲各存各的，带上 pid 才能解释「为什么数字比我刚跑的小」：
            # 不是采样丢了，是你这次打到了另一个进程。
            "worker_pid": os.getpid(), "kinds": out}


def reset() -> None:
    """清空。单测用，不暴露成接口——删样本容易，解释「为什么 p99 突然变好」很难。"""
    with _LOCK:
        _RING.clear()
