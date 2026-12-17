"""AgentFlow 对外入口：把 webapp 的真实依赖接进来，跑一次完整流程。

分两层：
- `build_default_deps()` 负责「接真实世界」——检索、模型、脱敏、追踪；
- `Runner` 负责「跑图」——启动、中断、恢复、读状态。

这样分是因为两者的失败模式完全不同：前者怕配置错（DSN、API key），
后者怕状态错（thread 不存在、重复 resume）。混在一起排查会很痛苦。
"""
from __future__ import annotations

import os
import threading
import uuid
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from langgraph.errors import GraphRecursionError

from agentflow.graph import build_graph
from agentflow.nodes import (Deps, reset_current_tracer, set_current_tracer)
from agentflow.state import new_state
from agentflow.tracing import Tracer, build_trace

# ---- 跑飞的闸 -------------------------------------------------------------
# 两道，都在「烧完之前」拦：
#   1. recursion_limit：LangGraph 自带的硬闸，按节点执行步数计。超了抛异常，不是静默继续。
#   2. 节点重复检测：同一个节点在 steps 里出现超过 LOOP_REPEAT_MAX 次，判为循环。
#
# 为什么两个都要：recursion_limit 只数总步数，挡不住「A→B→A→B」这种短循环
# 一路走到上限才停；重复检测能更早认出「同一个节点在打转」。
#
# 默认 12 是照当前图形状算的：正常路径 7 步（plan/retrieve/grade/answer/
# guard/review_gate/finalize），加一次改写 9 步，留 3 步余量。
# 以后加节点要同步调这个值，否则正常流程会被自己的闸拦住。
MAX_STEPS_DEFAULT = 12
LOOP_REPEAT_MAX = 3


def _max_steps() -> int:
    raw = os.environ.get("AGENTFLOW_MAX_STEPS", "")
    try:
        return max(1, int(raw)) if raw else MAX_STEPS_DEFAULT
    except ValueError:
        return MAX_STEPS_DEFAULT



# ---- 真实依赖 -------------------------------------------------------------
# LangGraph 的 CallbackHandler 只能看到「图节点」这一层；节点内部打裸 HTTP 的
# 检索/模型调用不是 LangChain Runnable，callback 抓不到——那正是控制台里
# Models / Retriever 维度一直是空的原因。这里用项目统一的 tracer 再包一层，
# 这些调用才会作为独立 observation 挂到节点下面。
# 没配 Langfuse 凭证时 tracer 是 no-op，不影响本地运行。
from webapp import tracer as _tracer


# 注意：这里**不再**包 retriever。`webapp.rag.retrieve` 自己已经埋了 retriever
# observation，外面再包一层会在同一条 trace 里出现两个同名 RETRIEVER，
# 看延迟和耗时都会翻倍。generator 与 guard 仍要包——它们直接打裸 HTTP /
# 调 guardrails，没有自己的埋点。
def _real_retriever(query: str, top_k: int) -> tuple[list[dict], dict]:
    from webapp import rag
    # top_k=None：交给当前生效档案决定（本地 LLM 档 3 条 / 外部档 5 条），
    # 不再让 AgentFlow 默认顶部的 top_k=5 把本地已收敛的 3 条覆盖掉。
    hits, meta = rag.retrieve(query, top_k=None, with_meta=True)
    return hits, (meta or {})


@_tracer.traced("generation", "llm.chat",
                inputs=lambda question, hits: {"retrieved": len(hits or [])},
                outputs=lambda s: {"chars": len(s or "")},
                model=lambda *a, **kw: _model_label())
def _real_generator(question: str, hits: list[dict]) -> str:
    from webapp import providers
    # 显式走上游流式接口再聚合：保持连接活跃（本地 128K 慢模型首字长），
    # 也避免非流式一次性长响应被网关/代理超时切断。
    llm = providers.get_llm()
    usage_sink: dict = {}
    parts: list[str] = []
    for tok in llm.stream(question, hits, usage_sink=usage_sink):
        parts.append(tok)
    return "".join(parts)


@_tracer.traced("guardrail", "guardrails.output",
                inputs=lambda text: {"chars": len(text or "")},
                outputs=lambda r: {"findings": len((r[1] or {}).get("findings", []))})
def _real_guard(text: str) -> tuple[str, dict]:
    from guardrails import default as guard_default
    res = guard_default().output(text)
    findings = []
    for f in getattr(res, "findings", []) or []:
        findings.append({
            "rule": getattr(f, "rule", None),
            "action": getattr(f, "action", None),
            "count": getattr(f, "count", 1),
        })
    return getattr(res, "text", text), {"ok": True, "findings": findings}


def _model_label() -> str:
    try:
        from webapp import rag
        return rag.get_model_label()
    except Exception:              # noqa: BLE001
        return "unknown"


def _current_top_k(default: int = 5) -> int:
    try:
        from webapp import settings
        return int(settings.effective_profile(settings.get_all()).get("top_k") or default)
    except Exception:              # noqa: BLE001 - 配置读不到就用默认值
        return default


def build_default_deps(tracer: Tracer | None = None) -> Deps:
    tr = tracer or build_trace().tracer
    return Deps(tracer=tr, retriever=_real_retriever,
                generator=_real_generator, guard=_real_guard,
                top_k=_current_top_k())


# ---- checkpointer ---------------------------------------------------------

def build_checkpointer(kind: str | None = None) -> Any:
    """返回 (checkpointer, 描述)。pg 不可用时**显式降级**到内存，并把原因带回。

    为什么允许降级：本地演示环境没起 PG 也要能跑图。但降级必须可见——
    内存态在进程重启后丢掉所有中断点，这个差异必须让人知道，不能悄悄发生。
    """
    kind = (kind or os.environ.get("AGENTFLOW_CHECKPOINTER") or "auto").lower()

    if kind in {"memory", "none"}:
        from langgraph.checkpoint.memory import InMemorySaver
        return InMemorySaver(), "memory（进程内，重启即丢）"

    if kind in {"auto", "pg", "postgres"}:
        try:
            from langgraph.checkpoint.postgres import PostgresSaver
            import psycopg
            from psycopg.rows import dict_row

            dsn = (os.environ.get("AGENTFLOW_PG_DSN")
                   or os.environ.get("WEBAPP_DATABASE_URL")
                   or "").strip()
            if not dsn:
                raise RuntimeError("缺少 AGENTFLOW_PG_DSN / WEBAPP_DATABASE_URL")

            # 不能用 `with PostgresSaver.from_conn_string(...)`：那个上下文管理器
            # 退出时会把连接关掉，而 checkpointer 要活到进程结束。必须自己持有 conn。
            conn = psycopg.connect(dsn, autocommit=True, prepare_threshold=0,
                                   row_factory=dict_row)
            schema = (os.environ.get("AGENTFLOW_PG_SCHEMA") or "").strip()
            if schema:
                # 独立 schema，避免 checkpoint 表混进业务库的 public
                with conn.cursor() as cur:
                    cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                    cur.execute(f'SET search_path TO "{schema}", public')
            saver = PostgresSaver(conn)
            saver.setup()
            return saver, f"postgres（{_safe_dsn(dsn)}{' schema=' + schema if schema else ''}）"
        except Exception as exc:      # noqa: BLE001
            from langgraph.checkpoint.memory import InMemorySaver
            return InMemorySaver(), f"memory（pg 不可用：{type(exc).__name__}: {exc}）"

    raise ValueError(f"未知 checkpointer: {kind}")


def _safe_dsn(dsn: str) -> str:
    """日志/返回值里不能出现密码。"""
    for marker in ("://",):
        if marker in dsn:
            head, tail = dsn.split(marker, 1)
            if "@" in tail:
                cred, host = tail.split("@", 1)
                user = cred.split(":", 1)[0]
                return f"{head}://{user}:***@{host}"
    return dsn


# ---- Runner ---------------------------------------------------------------

@dataclass
class AskResult:
    thread_id: str
    status: str
    answer: str
    citations: list[dict]
    interrupted: bool
    review_payload: dict | None
    trace_id: str
    state: dict


class Runner:
    def __init__(self, deps: Deps | None = None, checkpointer: Any = None,
                 trace_backend: str | None = None) -> None:
        self._deps = deps
        self._checkpointer = checkpointer
        self._trace_backend = trace_backend
        self._graph = None
        self._cp_desc = ""
        self._ensure_lock = threading.Lock()
        # 同一个 Runner 的 checkpointer 连接不保证线程安全；
        # 线上 Router 每个工作线程持有独立 Runner（各自连接池/Tracer），此锁仅兜底串行。
        self._invoke_lock = threading.Lock()

    # 惰性构建：import 时不去连库，单测才能只测 state/tracing
    def _ensure(self) -> None:
        if self._graph is not None:
            return
        with self._ensure_lock:
            if self._graph is not None:
                return
            if self._deps is None:
                bundle = build_trace(override=self._trace_backend)
                self._deps = build_default_deps(bundle.tracer)
            if self._checkpointer is None:
                self._checkpointer, self._cp_desc = build_checkpointer()
            self._graph = build_graph(self._deps, self._checkpointer)

    @property
    def checkpointer_desc(self) -> str:
        self._ensure()
        return self._cp_desc

    def _cfg(self, thread_id: str, tracer: Tracer | None = None) -> dict:
        cfg: dict = {"configurable": {"thread_id": thread_id},
                     # 硬闸：LangGraph 数到这一步就抛 GraphRecursionError
                     "recursion_limit": _max_steps()}
        if tracer and tracer.callbacks:
            cfg["callbacks"] = tracer.callbacks
        return cfg

    def ask(self, question: str, *, actor: str = "anonymous", role: str = "user",
            thread_id: str | None = None) -> AskResult:
        self._ensure()
        tid = thread_id or f"af-{uuid.uuid4().hex[:12]}"
        bundle = build_trace(question=question, thread_id=tid,
                             override=self._trace_backend)
        # 每次运行的 tracer 通过 ContextVar 注入（当前线程/协程上下文内生效），
        # 不修改共享 deps，避免并发请求互相串 trace。
        token = set_current_tracer(bundle.tracer)
        init = new_state(question, actor=actor, role=role, thread_id=tid)
        try:
            with self._invoke_lock:
                out = self._graph.invoke(init, self._cfg(tid, bundle.tracer))
        except GraphRecursionError:
            return self._aborted(tid, bundle.tracer.trace_id,
                                 f"步数超过上限 {_max_steps()}，已中止")
        finally:
            reset_current_tracer(token)
        return self._to_result(tid, out, bundle.tracer.trace_id)

    def resume(self, thread_id: str, *, decision: str = "approve",
               note: str = "") -> AskResult:
        """从人工审批处续跑。thread 不存在时 LangGraph 会从头开始，这里要挡住。"""
        self._ensure()
        from langgraph.types import Command
        bundle = build_trace(thread_id=thread_id, override=self._trace_backend)
        token = set_current_tracer(bundle.tracer)
        try:
            with self._invoke_lock:
                out = self._graph.invoke(Command(resume={"decision": decision, "note": note}),
                                         self._cfg(thread_id, bundle.tracer))
        except GraphRecursionError:
            return self._aborted(thread_id, bundle.tracer.trace_id,
                                 f"步数超过上限 {_max_steps()}，已中止")
        finally:
            reset_current_tracer(token)
        return self._to_result(thread_id, out, bundle.tracer.trace_id)

    def _aborted(self, thread_id: str, trace_id: str, reason: str) -> AskResult:
        """被闸拦下时的统一出口：不抛异常，返回一个可读的失败结果。

        抛异常会让调用方各自 try/except，最后总有一处忘了接而成 500；
        返回结构化结果，前端能直接显示「为什么没答」。
        """
        return AskResult(
            thread_id=thread_id,
            status="failed",
            answer="",
            citations=[],
            interrupted=False,
            review_payload=None,
            trace_id=trace_id,
            state={"status": "failed", "error": reason, "steps": []},
        )

    def _guard_steps(self, out: dict) -> str | None:
        """跑完之后再看一眼：步数有没有超，有没有节点在原地打转。"""
        steps = out.get("steps") or []
        if len(steps) > _max_steps():
            return f"步数 {len(steps)} 超过上限 {_max_steps()}"
        counts = Counter(s.get("node") for s in steps if isinstance(s, dict))
        for node, n in counts.items():
            if node and n > LOOP_REPEAT_MAX:
                return f"节点 {node} 重复 {n} 次，判定为循环"
        return None

    def _to_result(self, thread_id: str, out: dict, trace_id: str) -> AskResult:
        intr = out.get("__interrupt__") or []
        payload = None
        if intr:
            first = intr[0]
            payload = getattr(first, "value", None) or (first if isinstance(first, dict) else None)

        # 后置守卫：图跑完了也要复核一遍，异常路径（比如节点自己吞了异常继续往下走）
        # 可能绕过 recursion_limit 却仍然留下超量 steps。
        violation = self._guard_steps(out)
        status = out.get("status") or "unknown"
        error = out.get("error")
        if violation and status not in {"failed", "rejected"}:
            status = "failed"
            error = violation

        state = {k: v for k, v in out.items() if k != "__interrupt__"}
        if error:
            state["error"] = error
            state["status"] = status

        return AskResult(
            thread_id=thread_id,
            status=status,
            answer=out.get("answer") or "",
            citations=out.get("citations") or [],
            interrupted=bool(intr),
            review_payload=payload,
            trace_id=trace_id,
            state=state,
        )

    # 只读查询，给运维面板 / 前端轮询用
    def snapshot(self, thread_id: str) -> dict:
        self._ensure()
        snap = self._graph.get_state({"configurable": {"thread_id": thread_id}})
        return {
            "thread_id": thread_id,
            "next": list(snap.next or ()),
            "values": snap.values,
            "interrupted": bool(snap.next),
        }


def ask(question: str, **kw: Any) -> AskResult:
    """便捷入口：一次性的进程内调用。"""
    return Runner().ask(question, **kw)
