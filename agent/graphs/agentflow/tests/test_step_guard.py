"""跑飞的闸：步数上限 + 节点重复检测。

这两个不是「优化」，是「别把钱烧完」。测的是判定逻辑本身，
不真跑图——真跑图的路径由 test_graph / test_runner 覆盖。
"""
from __future__ import annotations

from agentflow.runner import (
    LOOP_REPEAT_MAX,
    MAX_STEPS_DEFAULT,
    Runner,
    _max_steps,
)


def _steps(*names: str) -> list[dict]:
    return [{"node": n} for n in names]


def test_default_step_budget():
    assert _max_steps() == MAX_STEPS_DEFAULT


def test_env_override(monkeypatch):
    monkeypatch.setenv("AGENTFLOW_MAX_STEPS", "5")
    assert _max_steps() == 5


def test_bad_env_falls_back(monkeypatch):
    """配错了不该让整条链路起不来，退回默认值。"""
    monkeypatch.setenv("AGENTFLOW_MAX_STEPS", "not-a-number")
    assert _max_steps() == MAX_STEPS_DEFAULT


def test_floor_is_one(monkeypatch):
    monkeypatch.setenv("AGENTFLOW_MAX_STEPS", "0")
    assert _max_steps() == 1


def test_normal_path_has_no_violation():
    r = Runner.__new__(Runner)  # 只测纯函数，不触发 _ensure 连库
    normal = _steps("plan", "retrieve", "grade", "answer", "guard", "review_gate", "finalize")
    assert r._guard_steps({"steps": normal}) is None


def test_step_overflow_detected():
    r = Runner.__new__(Runner)
    too_many = [{"node": f"n{i}"} for i in range(MAX_STEPS_DEFAULT + 1)]
    v = r._guard_steps({"steps": too_many})
    assert v is not None and "步数" in v


def test_loop_detected_even_when_total_steps_ok():
    """这是加重复检测的理由：总步数没超，但同一个节点在打转。"""
    r = Runner.__new__(Runner)
    looping = _steps("plan", *(["retrieve"] * (LOOP_REPEAT_MAX + 1)))
    assert len(looping) < MAX_STEPS_DEFAULT
    v = r._guard_steps({"steps": looping})
    assert v is not None and "循环" in v


def test_repeat_at_threshold_is_fine():
    """到阈值但没超，不算循环——正常改写路径本来就会重复调用 retrieve。"""
    r = Runner.__new__(Runner)
    ok = _steps(*(["retrieve"] * LOOP_REPEAT_MAX))
    assert r._guard_steps({"steps": ok}) is None


def test_empty_steps_ok():
    r = Runner.__new__(Runner)
    assert r._guard_steps({}) is None
    assert r._guard_steps({"steps": []}) is None
