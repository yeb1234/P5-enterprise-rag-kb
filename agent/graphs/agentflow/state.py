"""AgentFlow 的图状态定义。

设计取舍：
- 状态是**纯数据**（TypedDict），不持有连接、不持有锁，才能被 checkpointer 序列化落库；
- `steps` 用 `operator.add` 归约，节点只追加自己的那一段，不做读改写，避免并发分支互相覆盖；
- 所有字段 `total=False`：不同分支（正常 / 降级 / 驳回）经过的节点不同，不该要求全字段存在；
- 不在这里放 prompt 或模型名：它们属于节点配置，进状态会让 checkpoint 变小且难迁移。
"""
from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class FdeState(TypedDict, total=False):
    # ---- 输入 ----
    question: str          # 用户原始问题
    actor: str             # 发起人（审计用）
    role: str              # 角色（决定是否需要人工审批）
    thread_id: str         # 会话/流程标识，与 checkpointer 的 thread 对齐

    # ---- 检索 ----
    query: str             # 当前实际用于检索的 query（改写后会变）
    hits: list[dict]       # 命中分块
    round: int             # 已检索轮次，用于限制改写次数
    context_ok: bool       # 检索是否足以支撑作答
    grade_reason: str      # 判定理由（empty / low_score / ok / ...）
    retrieval_meta: dict   # 检索侧留痕（mode / rerank / 耗时）

    # ---- 生成 ----
    answer: str
    citations: list[dict]  # 引用溯源，逐条对应 hits
    degraded: bool
    degrade_reason: str | None

    # ---- 安全 ----
    guard: dict            # 出口脱敏与规则命中摘要

    # ---- 人工审批（LangGraph interrupt 的落点）----
    needs_review: bool
    review_decision: str | None   # approve / edit / reject
    review_note: str | None

    # ---- 留痕与错误 ----
    steps: Annotated[list[dict], operator.add]
    error: str | None
    status: str            # done / degraded / rejected / failed


def new_state(question: str, *, actor: str = "anonymous", role: str = "user",
              thread_id: str = "") -> FdeState:
    """构造一个干净的初始状态。

    显式列出默认值而不是留空：LangGraph 的条件边会读这些字段，
    缺 key 和「值为 0」在 `state.get(k)` 上是同一个结果，但在调试时完全不同。
    """
    return FdeState(
        question=question,
        actor=actor,
        role=role,
        thread_id=thread_id,
        query=question,
        hits=[],
        round=0,
        context_ok=False,
        grade_reason="",
        retrieval_meta={},
        answer="",
        citations=[],
        degraded=False,
        degrade_reason=None,
        guard={},
        needs_review=False,
        review_decision=None,
        review_note=None,
        steps=[],
        error=None,
        status="running",
    )


def step(name: str, **attrs: Any) -> dict:
    """节点留痕的一条记录。时间戳由节点自己填，这里只管结构与语义。"""
    return {"node": name, **attrs}
