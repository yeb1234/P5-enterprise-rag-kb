"""AgentFlow 的线上入口（FastAPI 子路由）。

单独挂 `include_router`，不塞进 webapp/main.py 的既有路由表：
- 主链路（/api/chat）保持原样，出问题不影响问答；
- 本路由的依赖（LangGraph、checkpointer）是可选的，缺了不该拖垮主服务。

端点：
- POST /api/agentflow/ask      启动一次流程（可能返回 interrupted）
- POST /api/agentflow/resume   人工审批后恢复
- GET  /api/agentflow/state    读某个 thread 的快照
- GET  /api/agentflow/traces   读进程内最近追踪
- GET  /api/agentflow/graph    导出 Mermaid 图
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from agentflow.graph import draw_mermaid
from agentflow.runner import Runner
from agentflow.tracing import recent

router = APIRouter(prefix="/api/agentflow", tags=["agentflow"])

_RUNNER: Runner | None = None


def get_runner() -> Runner:
    """进程级单例：checkpointer 复用，避免每次请求重建连接。"""
    global _RUNNER
    if _RUNNER is None:
        _RUNNER = Runner()
    return _RUNNER


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    actor: str = "anonymous"
    role: str = "user"
    thread_id: str | None = None


class ResumeIn(BaseModel):
    thread_id: str
    decision: str = Field(default="approve", pattern="^(approve|edit|reject)$")
    note: str = ""


def _payload(r) -> dict:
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
        "checkpointer": get_runner().checkpointer_desc,
    }


@router.post("/ask")
def agentflow_ask(body: AskIn) -> dict:
    try:
        r = get_runner().ask(body.question, actor=body.actor, role=body.role,
                             thread_id=body.thread_id)
    except Exception as exc:      # noqa: BLE001 - 图本身崩了要如实报，不伪装成功
        raise HTTPException(status_code=500,
                            detail=f"agentflow_failed: {type(exc).__name__}: {exc}") from exc
    return _payload(r)


@router.post("/resume")
def agentflow_resume(body: ResumeIn) -> dict:
    try:
        r = get_runner().resume(body.thread_id, decision=body.decision, note=body.note)
    except Exception as exc:      # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=f"resume_failed: {type(exc).__name__}: {exc}") from exc
    return _payload(r)


@router.get("/state")
def agentflow_state(thread_id: str) -> dict:
    return get_runner().snapshot(thread_id)


@router.get("/traces")
def agentflow_traces(limit: int = 50) -> dict:
    limit = max(1, min(limit, 200))
    return {"items": recent(limit), "count": limit}


@router.get("/graph")
def agentflow_graph() -> dict:
    return {"mermaid": draw_mermaid()}
