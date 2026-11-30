"""AgentFlow 单元测试：不依赖数据库、不依赖模型 API。

分组说明：
- Graph   ：图的路由与状态迁移（正常 / 降级 / 改写 / 审批）
- Rewrite ：确定性改写规则
- Review  ：审批触发条件
- Tracing ：追踪后端选择与落盘

这个文件**故意不引入 webapp**：如果哪天有人把 DB 连接写进图里，
这里会先挂，比线上挂好。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

try:
    from langgraph.checkpoint.memory import InMemorySaver
except ImportError:                       # 兼容旧版命名
    from langgraph.checkpoint.memory import MemorySaver as InMemorySaver

from langgraph.types import Command

from agentflow import tracing
from agentflow.graph import build_graph
from agentflow.nodes import Deps, decide_review, rewrite_query
from agentflow.state import new_state
from agentflow.tracing import Tracer, build_trace


# ---- 夹具 ----------------------------------------------------------------

def _deps(*, hits=None, gen_text="这是答案。", retriever=None, guard=None):
    return Deps(
        tracer=build_trace(override="off").tracer,   # 单测不落盘
        retriever=retriever or (lambda q, k: (hits or [], {"retrieval_mode": "fake"})),
        generator=lambda q, h: gen_text,
        guard=guard or (lambda t: (t, {"ok": True, "findings": []})),
    )


def _hit(score=0.8, title="sop.txt"):
    return {"doc_id": "d1", "doc_title": title, "chunk_id": "c1", "idx": 0,
            "score": score, "snippet": "片段", "text": "片段正文"}


def _run(deps, question="报销流程怎么走", role="user", checkpointer=None):
    g = build_graph(deps, checkpointer)
    cfg = {"configurable": {"thread_id": "t-test"}}
    return g, cfg, g.invoke(new_state(question, role=role, thread_id="t-test"), cfg)


# ---- Graph ---------------------------------------------------------------

def test_happy_path():
    deps = _deps(hits=[_hit(0.8)])
    _, _, out = _run(deps)
    assert out["status"] == "done"
    assert out["answer"] == "这是答案。"
    assert out["context_ok"] is True
    assert len(out["citations"]) == 1
    nodes = [s["node"] for s in out["steps"]]
    assert nodes[:3] == ["plan", "retrieve", "grade"]
    assert "finalize" in nodes


def test_empty_question_short_circuits():
    deps = _deps(hits=[_hit()])
    _, _, out = _run(deps, question="   ")
    assert out["status"] == "failed"
    assert out["error"] == "empty_question"
    assert [s["node"] for s in out["steps"]] == ["plan"]


def test_degraded_when_no_hits():
    deps = _deps(hits=[])
    _, _, out = _run(deps)
    assert out["degraded"] is True
    assert out["status"] == "degraded"
    assert "没有找到" in out["answer"]
    assert "sop.txt" not in out["answer"]


def test_degraded_when_low_score():
    deps = _deps(hits=[_hit(score=0.05)])       # 低于默认阈值 0.35
    _, _, out = _run(deps)
    assert out["degraded"] is True
    assert "low_score" in out["grade_reason"]


def test_retriever_error_is_degraded_not_crash():
    def boom(q, k):
        raise RuntimeError("pg down")

    deps = _deps(retriever=boom)
    _, _, out = _run(deps)
    assert out["status"] in {"degraded", "failed"}
    # 检索器报错 → grade 判 empty → 走降级，但错误原因要留下
    assert [s["node"] for s in out["steps"]].count("retrieve") == 1


def test_rewrite_retry_then_success():
    """首轮没命中、第二轮命中：验证改写边真的会重检索，且只重试一次。"""
    calls = {"n": 0}

    def flaky(q, k):
        calls["n"] += 1
        if calls["n"] == 1:
            return [], {"retrieval_mode": "fake"}
        return [_hit(0.9)], {"retrieval_mode": "fake"}

    deps = _deps(retriever=flaky)
    _, _, out = _run(deps)
    assert calls["n"] == 2
    assert out["status"] == "done"
    assert "rewrite" in [s["node"] for s in out["steps"]]


def test_rewrite_capped():
    """一直不命中也不许无限循环：max_rewrite=1 → 最多两轮检索。"""
    calls = {"n": 0}

    def never(q, k):
        calls["n"] += 1
        return [], {}

    deps = _deps(retriever=never)
    _, _, out = _run(deps)
    assert calls["n"] == 2
    assert out["degraded"] is True


def test_guard_failure_blocks_output():
    def bad_guard(text):
        raise RuntimeError("guard broken")

    deps = _deps(hits=[_hit()], guard=bad_guard)
    _, _, out = _run(deps)
    assert out["status"] == "failed"
    assert "阻断" in out["answer"]


# ---- Review / interrupt --------------------------------------------------

def test_sensitive_question_triggers_interrupt():
    deps = _deps(hits=[_hit(0.9)])
    g = build_graph(deps, InMemorySaver())
    cfg = {"configurable": {"thread_id": "t-rev"}}
    out = g.invoke(new_state("这张图纸的工艺参数是什么", role="user",
                             thread_id="t-rev"), cfg)
    assert out.get("__interrupt__")
    payload = out["__interrupt__"][0].value
    assert payload["type"] == "review_required"
    assert payload["thread_id"] == "t-rev"


def test_interrupt_resume_approve():
    deps = _deps(hits=[_hit(0.9)])
    g = build_graph(deps, InMemorySaver())
    cfg = {"configurable": {"thread_id": "t-ok"}}
    g.invoke(new_state("这张图纸的工艺参数是什么", role="user", thread_id="t-ok"), cfg)
    out = g.invoke(Command(resume={"decision": "approve", "note": "看过，可以出"}), cfg)
    assert out["review_decision"] == "approve"
    assert out["status"] == "done"
    assert out["answer"] == "这是答案。"


def test_interrupt_resume_reject():
    deps = _deps(hits=[_hit(0.9)])
    g = build_graph(deps, InMemorySaver())
    cfg = {"configurable": {"thread_id": "t-no"}}
    g.invoke(new_state("这张图纸的工艺参数是什么", role="user", thread_id="t-no"), cfg)
    out = g.invoke(Command(resume={"decision": "reject"}), cfg)
    assert out["status"] == "rejected"
    assert "驳回" in out["answer"]
    assert out["citations"] == []


def test_resume_accepts_plain_string():
    """客户端只传一个字符串也要能跑——容错在节点里，不在调用方。"""
    deps = _deps(hits=[_hit(0.9)])
    g = build_graph(deps, InMemorySaver())
    cfg = {"configurable": {"thread_id": "t-str"}}
    g.invoke(new_state("图纸工艺参数", role="user", thread_id="t-str"), cfg)
    out = g.invoke(Command(resume="reject"), cfg)
    assert out["review_decision"] == "reject"


def test_admin_role_skips_review():
    """管理员看同一类问题不该被卡住（角色维度显式可配）。"""
    deps = _deps(hits=[_hit(0.9)])
    _, _, out = _run(deps, question="这张图纸的工艺参数是什么", role="admin")
    assert out["needs_review"] is False
    assert out["status"] == "done"


def test_degraded_always_needs_review():
    deps = _deps(hits=[])
    st = new_state("随便问问", role="admin")
    st["degraded"] = True
    assert decide_review(st, deps) is True


# ---- Rewrite 规则 --------------------------------------------------------

@pytest.mark.parametrize("raw,expect_contains", [
    ("报销怎么走？", "报销"),
    ("请问差旅标准是什么", "差旅标准"),
    ("帮我看看采购流程", "采购流程"),
])
def test_rewrite_strips_fillers(raw, expect_contains):
    out = rewrite_query(raw)
    assert expect_contains in out
    assert "请问" not in out
    assert "？" not in out and "?" not in out


def test_rewrite_adds_anchor():
    assert "流程" in rewrite_query("报销")


def test_rewrite_is_idempotent():
    once = rewrite_query("报销怎么走")
    assert rewrite_query(once) == once


# ---- Tracing -------------------------------------------------------------

def test_backend_defaults_to_local(monkeypatch):
    for k in ("AGENTFLOW_TRACE", "LANGSMITH_API_KEY", "LANGCHAIN_API_KEY",
              "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    bundle = build_trace(question="q")
    assert bundle.tracer.backend == "local"


def test_backend_autodetect_langsmith(monkeypatch):
    for k in ("AGENTFLOW_TRACE", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test")
    bundle = build_trace()
    assert bundle.tracer.backend == "langsmith"
    assert "LANGCHAIN_TRACING_V2" in __import__("os").environ


def test_backend_explicit_off(monkeypatch):
    monkeypatch.setenv("AGENTFLOW_TRACE", "off")
    bundle = build_trace()
    assert bundle.tracer.backend == "off"
    assert bundle.tracer.emit_local is False


def test_langfuse_without_key_degrades(monkeypatch):
    """没凭证时不能假装接上了：后端回落 local 并留痕。"""
    monkeypatch.setenv("AGENTFLOW_TRACE", "langfuse")
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    bundle = build_trace()
    assert bundle.tracer.backend == "local"
    assert bundle.tracer.tags.get("fallback") == "langfuse_missing_key"


def test_langfuse_missing_sdk_degrades(monkeypatch):
    """有凭证但 SDK 不可用，同样回落，原因要区分开。"""
    monkeypatch.setenv("AGENTFLOW_TRACE", "langfuse")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setattr(tracing, "_langfuse_handler", lambda: None)
    bundle = build_trace()
    assert bundle.tracer.backend == "local"
    assert bundle.tracer.tags.get("fallback") == "langfuse_unavailable"


def test_langsmith_without_key_degrades(monkeypatch):
    monkeypatch.setenv("AGENTFLOW_TRACE", "langsmith")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)
    bundle = build_trace()
    assert bundle.tracer.backend == "local"
    assert bundle.tracer.tags.get("fallback") == "langsmith_missing_key"


def test_span_writes_jsonl(tmp_path, monkeypatch):
    tr = Tracer(backend="local", trace_id="abc123", sink_dir=tmp_path,
                emit_local=True, tags={})
    with tr.span("retrieve", query="报销", hits=3):
        pass
    files = list(Path(tmp_path).glob("agentflow-*.jsonl"))
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert rec["span"] == "retrieve"
    assert rec["hits"] == 3
    assert rec["trace_id"] == "abc123"
    assert rec["elapsed_ms"] >= 0


def test_span_records_error_without_swallowing(tmp_path):
    tr = Tracer(backend="local", trace_id="e1", sink_dir=tmp_path,
                emit_local=True, tags={})
    with pytest.raises(ValueError):
        with tr.span("boom"):
            raise ValueError("x")
    rec = json.loads(list(Path(tmp_path).glob("*.jsonl"))[0]
                     .read_text(encoding="utf-8").strip())
    assert "ValueError" in rec["error"]
