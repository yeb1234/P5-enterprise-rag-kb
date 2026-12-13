"""链路计时的口径测试。

这些数字会被拿去当回归基线，所以「p95 到底是第几个样本」必须钉死，
不能今天插值、明天不插值——那样两次跑出来的数不可比。
"""
from __future__ import annotations

import time

from webapp import perf


def test_stage_accumulates_and_total_is_wall_clock():
    t = perf.StageTimer("t")
    with t.stage("a"):
        time.sleep(0.01)
    with t.stage("a"):
        time.sleep(0.01)
    snap = t.snapshot()
    # 同名阶段累加：两次 10ms 应该是 ~20ms，不是后一次覆盖前一次
    assert snap["stages"]["a"] >= 18
    # 墙钟一定不小于分段之和
    assert snap["total_ms"] >= snap["stages"]["a"] - 0.5
    assert "unaccounted_ms" in snap


def test_add_accumulates_explicit_durations():
    t = perf.StageTimer("t")
    t.add("x", 12.5)
    t.add("x", 7.5)
    assert t.snapshot()["stages"]["x"] == 20.0


def test_point_is_offset_not_duration():
    """TTFT 这类「时刻」不能进 stages：它和 generate 是同一段时间里的两个刻度，
    算进占比会把总时长重复计一次。"""
    t = perf.StageTimer("t")
    t.add("generate", 100.0)
    t.point("ttft", 40.0)
    snap = t.snapshot()
    assert snap["marks"]["ttft"] == 40.0
    assert "ttft" not in snap["stages"]
    assert "ttft" not in snap["share_pct"]


def test_share_pct_stays_within_100():
    t = perf.StageTimer("t")
    with t.stage("a"):
        time.sleep(0.02)
    share = t.snapshot()["share_pct"]["a"]
    assert 0 < share <= 100


def test_percentile_nearest_rank_not_interpolated():
    vals = [float(i) for i in range(1, 101)]  # 1..100
    # 最近秩：p50 → 第 50 个 = 50；p95 → 第 95 个 = 95；p99 → 第 99 个 = 99
    assert perf._percentile(vals, 0.50) == 50
    assert perf._percentile(vals, 0.95) == 95
    assert perf._percentile(vals, 0.99) == 99
    assert perf._percentile([], 0.95) == 0.0


def test_record_and_report_aggregate():
    perf.reset()
    for ms in (10, 20, 30, 40, 50):
        perf.record("unit", {"total_ms": ms, "stages": {"s": ms / 2}})
    rep = perf.report("unit")
    k = rep["kinds"]["unit"]
    assert k["count"] == 5
    assert k["total"]["p50"] == 30
    assert k["stages"]["s"]["p50"] == 15
    perf.reset()


def test_report_unknown_kind_is_empty():
    perf.reset()
    assert perf.report("nope")["kinds"]["nope"]["count"] == 0


def test_window_keeps_recent_only():
    perf.reset()
    for ms in range(1, 11):
        perf.record("w", {"total_ms": float(ms)})
    rep = perf.report("w", window=3)
    assert rep["kinds"]["w"]["count"] == 3
    assert rep["kinds"]["w"]["total"]["max"] == 10
    perf.reset()
