"""AgentFlow 的线上入口（FastAPI 子路由）。

单独挂 `include_router`，不塞进 webapp/main.py 的既有路由表：
- 主链路（/api/chat）保持原样，出问题不影响问答；
- 本路由的依赖（LangGraph、checkpointer）是可选的，缺了不该拖垮主服务。

并发模型（性能修复）：
- 专用固定大小线程池执行图，不占用 FastAPI/AnyIO 默认线程池；
- 每个工作线程持有独立 Runner（独立 checkpointer 连接），避免单条 PostgresSaver
  连接被并发请求踩坏；PG checkpointer 通过数据库共享 thread 状态，可跨线程 resume；
- memory checkpointer 退化为进程内单例 + Runner 内锁，保证同一份内存状态可 resume。
端点：
- POST /api/agentflow/ask      启动一次流程（可能返回 interrupted）
- POST /api/agentflow/resume   人工审批后恢复
- GET  /api/agentflow/state    读某个 thread 的快照
- GET  /api/agentflow/traces   读进程内最近追踪
- GET  /api/agentflow/graph    导出 Mermaid 图
"""
from __future__ import annotations

import asyncio
import functools
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agentflow.graph import draw_mermaid
from agentflow.runner import Runner
from agentflow.tracing import recent

router = APIRouter(prefix="/api/agentflow", tags=["agentflow"])

_LOCAL = threading.local()
_SHARED_MEM_RUNNER: Runner | None = None
_SHARED_MEM_LOCK = threading.Lock()


def _max_workers() -> int:
    try:
        return max(1, int(os.environ.get("AGENTFLOW_MAX_WORKERS") or 4))
    except ValueError:
        return 4


_EXECUTOR = ThreadPoolExecutor(max_workers=_max_workers(),
                               thread_name_prefix="agentflow")


def get_runner() -> Runner:
    """每线程一个 Runner（独立 checkpointer 连接）；memory 模式共享同一实例。"""
    mode = (os.environ.get("AGENTFLOW_CHECKPOINTER") or "auto").lower()
    if mode in {"memory", "none"}:
        global _SHARED_MEM_RUNNER
        with _SHARED_MEM_LOCK:
            if _SHARED_MEM_RUNNER is None:
                _SHARED_MEM_RUNNER = Runner()
            return _SHARED_MEM_RUNNER
    runner = getattr(_LOCAL, "runner", None)
    if runner is None:
        runner = Runner()
        _LOCAL.runner = runner
    return runner


async def _in_agent_thread(fn, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_EXECUTOR, functools.partial(fn, *args, **kwargs))


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    actor: str = "anonymous"
    role: str = "user"
    thread_id: str | None = None


class ResumeIn(BaseModel):
    thread_id: str
    decision: str = Field(default="approve", pattern="^(approve|edit|reject)$")
    note: str = ""


def _payload(r, checkpointer: str = "") -> dict:
    return {
        "thread_id": r.thread_id,
        "status": r.status,
        "answer": r.answer,
        "citations": r.citations,
        "interrupted": r.interrupted,
        "review": r.review_payload,
        "trace_id": r.trace_id,
        "steps": r.state.get("steps") or [],
        "grade_reason": r.state.get("grade_reason"),
        "retrieval_meta": r.state.get("retrieval_meta"),
        "checkpointer": checkpointer or get_runner().checkpointer_desc,
    }


def _ask_job(question: str, actor: str, role: str, thread_id: str | None):
    runner = get_runner()
    r = runner.ask(question, actor=actor, role=role, thread_id=thread_id)
    return r, runner.checkpointer_desc


def _resume_job(thread_id: str, decision: str, note: str):
    runner = get_runner()
    r = runner.resume(thread_id, decision=decision, note=note)
    return r, runner.checkpointer_desc


@router.post("/ask")
async def agentflow_ask(body: AskIn) -> dict:
    try:
        r, cp_desc = await _in_agent_thread(
            _ask_job, body.question, body.actor, body.role, body.thread_id)
    except Exception as exc:      # noqa: BLE001 - 图本身崩了要如实报，不伪装成功
        raise HTTPException(status_code=500,
                            detail=f"agentflow_failed: {type(exc).__name__}: {exc}") from exc
    return _payload(r, cp_desc)


@router.post("/resume")
async def agentflow_resume(body: ResumeIn) -> dict:
    try:
        r, cp_desc = await _in_agent_thread(
            _resume_job, body.thread_id, body.decision, body.note)
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=f"resume_failed: {type(exc).__name__}: {exc}") from exc
    return _payload(r, cp_desc)


@router.get("/state")
async def agentflow_state(thread_id: str) -> dict:
    return await _in_agent_thread(lambda: get_runner().snapshot(thread_id))


@router.get("/traces")
def agentflow_traces(limit: int = 50) -> dict:
    limit = max(1, min(limit, 200))
    return {"items": recent(limit), "count": limit}


@router.get("/graph")
def agentflow_graph() -> dict:
    return {"mermaid": draw_mermaid()}