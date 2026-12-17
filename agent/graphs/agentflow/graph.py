"""AgentFlow 状态图：检索 → 判定 → (改写重检索) → 生成 → 安全出口 → 人工复核。

图的形状刻意保守：

    START → plan ─┬─(空问题)→ END
                  └→ retrieve → grade ─┬─(够)──────────────→ answer ─┐
                                       ├─(不够,还有改写额度)→ rewrite ──┤
                                       └─(不够,额度用完)────→ degraded ─┤
                                                                        ↓
                                                    guard → review_gate ─┬→ human_review → finalize → END
                                                                         └→ finalize → END

四条出口分别对应四种真实结局：答了 / 改写后答了 / 明确说不知道 / 拦住转人工。
没有「静默失败」的路径——出错也有状态可读，这是能不能上生产的分界线。
"""
from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from agentflow.nodes import (Deps, current_tracer, make_answer, make_degraded_answer,
                             make_grade, make_guard, make_plan, make_prepare_review,
                             make_retrieve, make_rewrite)
from agentflow.state import FdeState, step


# ---- human-in-the-loop ---------------------------------------------------

def make_human_review(deps: Deps):
    """人工审批节点。

    LangGraph 的 `interrupt()` 会把当前状态整图落进 checkpointer 并**挂起**，
    进程重启后用 `Command(resume=...)` 仍能续跑——这正是「状态持久化 + 失败恢复」
    的落点，也是自研编排最难做对的部分（尤其是跨进程恢复）。
    """

    def human_review(state: FdeState) -> dict:
        payload = {
            "type": "review_required",
            "thread_id": state.get("thread_id"),
            "question": state.get("question"),
            "answer": state.get("answer"),
            "grade_reason": state.get("grade_reason"),
            "degraded": bool(state.get("degraded")),
            "citations": state.get("citations") or [],
        }
        with current_tracer(deps).span("human_review", wait=True):
            decision = interrupt(payload)

        # interrupt 的返回值是 resume 传进来的任意结构，必须容错解析：
        # 客户端传字符串、传 dict、传 None 都可能，不能因为格式不对就崩。
        if isinstance(decision, dict):
            verdict = str(decision.get("decision") or "approve").lower()
            note = decision.get("note") or ""
        elif isinstance(decision, str):
            verdict = decision.lower()
            note = ""
        else:
            verdict, note = "approve", ""

        if verdict not in {"approve", "edit", "reject"}:
            verdict = "approve"
        return {
            "review_decision": verdict,
            "review_note": note,
            "steps": [step("human_review", decision=verdict, note=note[:200])],
        }

    return human_review


def make_finalize(deps: Deps):
    def finalize(state: FdeState) -> dict:
        decision = state.get("review_decision")
        out: dict[str, Any] = {"steps": [step("finalize", decision=decision)]}
        if decision == "reject":
            out["answer"] = "该回答已被审核驳回，不予输出。"
            out["citations"] = []
            out["status"] = "rejected"
        elif state.get("status") in {"degraded", "failed"}:
            out["status"] = state["status"]
        else:
            out["status"] = "done"
        with current_tracer(deps).span("finalize", status=out["status"]):
            return out

    return finalize


# ---- 路由 ----------------------------------------------------------------

def _after_plan(deps: Deps):
    def route(state: FdeState) -> str:
        return "fail" if state.get("status") == "failed" else "ok"
    return route


def _after_grade(deps: Deps):
    def route(state: FdeState) -> str:
        if state.get("context_ok"):
            return "answer"
        # round 由 retrieve 自增；第 1 轮失败后还能改写一次（max_rewrite=1）
        if state.get("round", 0) <= deps.max_rewrite and not state.get("error"):
            return "rewrite"
        return "degraded"
    return route


def _after_review_gate(deps: Deps):
    def route(state: FdeState) -> str:
        return "review" if state.get("needs_review") else "skip"
    return route


# ---- 组装 ----------------------------------------------------------------

def build_graph(deps: Deps, checkpointer: Any = None):
    """编译状态图。checkpointer 传 None 时是无状态运行（单测用）。"""
    g = StateGraph(FdeState)

    g.add_node("plan", make_plan(deps))
    g.add_node("retrieve", make_retrieve(deps))
    g.add_node("grade", make_grade(deps))
    g.add_node("rewrite", make_rewrite(deps))
    g.add_node("answer", make_answer(deps))
    g.add_node("degraded", make_degraded_answer(deps))
    g.add_node("guard", make_guard(deps))
    g.add_node("review_gate", make_prepare_review(deps))
    g.add_node("human_review", make_human_review(deps))
    g.add_node("finalize", make_finalize(deps))

    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", _after_plan(deps),
                            {"ok": "retrieve", "fail": END})
    g.add_edge("retrieve", "grade")
    g.add_conditional_edges("grade", _after_grade(deps),
                            {"answer": "answer", "rewrite": "rewrite",
                             "degraded": "degraded"})
    g.add_edge("rewrite", "retrieve")
    g.add_edge("answer", "guard")
    g.add_edge("degraded", "guard")
    g.add_edge("guard", "review_gate")
    g.add_conditional_edges("review_gate", _after_review_gate(deps),
                            {"review": "human_review", "skip": "finalize"})
    g.add_edge("human_review", "finalize")
    g.add_edge("finalize", END)

    # interrupt 必须配 checkpointer 才能停住，否则 LangGraph 直接报错；
    # 这里不替用户兜底——静默降级成「不中断」会让人以为审批生效了。
    return g.compile(checkpointer=checkpointer)


def draw_mermaid() -> str:
    """给文档/面试用的图。LangGraph 自带导出，但这里固定成可读版本。"""
    return """graph TD
    START([START]) --> plan
    plan -->|空问题| END1([END])
    plan -->|ok| retrieve
    retrieve --> grade
    grade -->|检索充分| answer
    grade -->|不足且可改写| rewrite
    grade -->|不足且额度用完| degraded
    rewrite --> retrieve
    answer --> guard
    degraded --> guard
    guard --> review_gate
    review_gate -->|需审批| human_review
    review_gate -->|免审批| finalize
    human_review -->|approve / edit / reject| finalize
    finalize --> END2([END])
"""
