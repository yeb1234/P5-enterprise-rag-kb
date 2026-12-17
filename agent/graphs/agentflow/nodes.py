"""AgentFlow 的节点实现。

每个节点都是 `state -> dict` 的纯函数语义：读状态、算结果、返回**增量**。
副作用只允许出现在 `retrieve`（查库）、`answer`（调模型）、`guard`（脱敏）三处，
其余节点是确定性的——这条边界是刻意划的：能算的不要问模型。

依赖通过闭包注入（`Deps`），不在节点内部直接 import webapp。
这样单测可以塞假检索器和假模型，跑图不需要数据库和 API key。
"""
from __future__ import annotations

import contextvars
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from agentflow.state import FdeState, step
from agentflow.tracing import Tracer

# 每次请求的 tracer 走 ContextVar 注入，绝不改共享 Deps 上的字段：
# 单例 Runner 被多个并发请求复用时，改 deps.tracer 会让 A 请求的 span 记到 B 的 trace 下。
_CURRENT_TRACER: contextvars.ContextVar[Tracer | None] = contextvars.ContextVar(
    "agentflow_current_tracer", default=None)


def current_tracer(deps: "Deps") -> Tracer:
    return _CURRENT_TRACER.get() or deps.tracer


def set_current_tracer(tracer: Tracer):
    return _CURRENT_TRACER.set(tracer)


def reset_current_tracer(token) -> None:
    _CURRENT_TRACER.reset(token)

# ---- 依赖容器 -------------------------------------------------------------

Retriever = Callable[[str, int], "tuple[list[dict], dict]"]
Generator = Callable[[str, list[dict]], str]
GuardFn = Callable[[str], "tuple[str, dict]"]


@dataclass
class Deps:
    """图运行需要的外部依赖，全部可替换。"""

    tracer: Tracer
    retriever: Retriever
    generator: Generator
    guard: GuardFn
    top_k: int = 5
    score_threshold: float = 0.35     # 低于此最高分视为「检索不足」
    max_rewrite: int = 1              # 改写重试上限，超过就降级，不无限循环
    sensitive_terms: tuple[str, ...] = field(default_factory=lambda: (
        "图纸", "工艺参数", "BOM", "配方", "成本价", "报价", "供应商价",
        "良率", "不良率", "客诉", "8D", "FMEA",
    ))
    review_roles: tuple[str, ...] = ("user", "viewer")   # 这些角色触发审批


# ---- plan ----------------------------------------------------------------

_FILLERS = ("请问", "麻烦", "帮我", "帮忙", "我想知道", "想问", "一下", "谢谢")


def make_plan(deps: Deps):
    def plan(state: FdeState) -> dict:
        with current_tracer(deps).span("plan", question=state["question"][:120],
                              role=state.get("role")) as sp:
            q = (state.get("question") or "").strip()
            if not q:
                return {"status": "failed", "error": "empty_question",
                        "steps": [step("plan", ok=False, reason="empty_question")]}
            out = {
                "query": q,
                "round": 0,
                "steps": [step("plan", ok=True, qlen=len(q))],
            }
            sp.attrs["ok"] = True
            return out

    return plan


# ---- retrieve -------------------------------------------------------------

def make_retrieve(deps: Deps):
    def retrieve(state: FdeState) -> dict:
        query = state.get("query") or state["question"]
        t0 = time.perf_counter()
        with current_tracer(deps).span("retrieve", query=query[:120],
                              round=state.get("round", 0)) as sp:
            try:
                hits, meta = deps.retriever(query, deps.top_k)
            except Exception as exc:      # noqa: BLE001 - 检索失败要走降级，不是 500
                sp.attrs["error"] = type(exc).__name__
                return {
                    "hits": [], "context_ok": False, "grade_reason": "retriever_error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "retrieval_meta": {"elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)},
                    "steps": [step("retrieve", ok=False, error=type(exc).__name__)],
                }
            elapsed = round((time.perf_counter() - t0) * 1000, 1)
            sp.attrs.update({"hits": len(hits), "elapsed_ms": elapsed})
            return {
                "hits": hits,
                "retrieval_meta": {
                    "mode": (meta or {}).get("retrieval_mode") or (meta or {}).get("mode"),
                    "rerank": (meta or {}).get("rerank"),
                    "elapsed_ms": elapsed,
                },
                "round": state.get("round", 0) + 1,
                "steps": [step("retrieve", ok=True, hits=len(hits), elapsed_ms=elapsed)],
            }

    return retrieve


# ---- grade ---------------------------------------------------------------

def make_grade(deps: Deps):
    def grade(state: FdeState) -> dict:
        hits = state.get("hits") or []
        if not hits:
            reason, ok = "empty", False
        else:
            top = max(float(h.get("score") or 0) for h in hits)
            if top < deps.score_threshold:
                reason, ok = f"low_score:{top:.3f}", False
            else:
                reason, ok = f"ok:top={top:.3f}", True
        with current_tracer(deps).span("grade", need=ok, reason=reason) as sp:
            sp.attrs["reason"] = reason
            return {
                "context_ok": ok,
                "grade_reason": reason,
                "steps": [step("grade", ok=ok, reason=reason)],
            }

    return grade


# ---- rewrite -------------------------------------------------------------

_PUNCT = re.compile(r"[？?。！!，,、\s]+$")
_TRIM = re.compile(r"(怎么走|怎么办|怎么弄|如何|是什么|有哪些)")


def rewrite_query(q: str) -> str:
    """确定性改写：去口语、去疑问尾巴、补检索锚词。

    刻意不用 LLM：改写这一步的收益是「把口语问题变成检索句式」，规则就够；
    让模型改写的代价是每次多一次调用、多一份不可控，且评测时会引入变量。
    这条规则是可测的——单测能断言输出，模型改写不能。
    """
    out = q.strip()
    for f in _FILLERS:
        out = out.replace(f, "")
    out = _PUNCT.sub("", out)
    out = _TRIM.sub("", out).strip() or q.strip()
    if not any(k in out for k in ("流程", "规定", "标准", "规范", "说明", "制度")):
        out = f"{out} 流程 规定"
    return out


def make_rewrite(deps: Deps):
    def rewrite(state: FdeState) -> dict:
        prev = state.get("query") or state["question"]
        nxt = rewrite_query(prev)
        with current_tracer(deps).span("rewrite", frm=prev[:80], to=nxt[:80]):
            return {
                "query": nxt,
                "steps": [step("rewrite", frm=prev[:80], to=nxt[:80])],
            }

    return rewrite


# ---- answer --------------------------------------------------------------

def _citations(hits: list[dict]) -> list[dict]:
    out = []
    for h in hits[:5]:
        out.append({
            "doc_id": h.get("doc_id"),
            "doc_title": h.get("doc_title"),
            "chunk_id": h.get("chunk_id"),
            "idx": h.get("idx"),
            "score": h.get("score"),
            "snippet": (h.get("snippet") or h.get("text") or "")[:160],
        })
    return out


def make_answer(deps: Deps):
    def answer(state: FdeState) -> dict:
        hits = state.get("hits") or []
        with current_tracer(deps).span("answer", hits=len(hits)) as sp:
            try:
                text = deps.generator(state["question"], hits)
                ok = True
            except Exception as exc:      # noqa: BLE001 - 模型挂了给降级话术，不抛 500
                sp.attrs["error"] = type(exc).__name__
                text = ("当前无法调用生成模型，以下为检索到的原文片段，请人工判读。")
                ok = False
            sp.attrs["chars"] = len(text)
            return {
                "answer": text,
                "citations": _citations(hits),
                "status": "running" if ok else "degraded",
                "error": None if ok else f"generator_error:{state.get('error') or ''}".strip(":"),
                "steps": [step("answer", ok=ok, chars=len(text))],
            }

    return answer


def make_degraded_answer(deps: Deps):
    """检索不足时的确定性兜底：不编答案，只给事实与下一步建议。"""

    def degraded(state: FdeState) -> dict:
        reason = state.get("grade_reason") or "unknown"
        top_titles = []
        for h in (state.get("hits") or [])[:3]:
            t = h.get("doc_title")
            if t and t not in top_titles:
                top_titles.append(t)
        lines = [
            "知识库中没有找到足以支撑作答的内容。",
            f"判定依据：{reason}，已检索 {state.get('round', 0)} 轮。",
        ]
        if top_titles:
            lines.append("最接近的文档：" + "、".join(top_titles) + "（仅供参考，未作为依据）。")
        lines.append("建议：补充该主题的文档后重试，或转人工确认。")
        text = "\n".join(lines)
        with current_tracer(deps).span("degraded", reason=reason):
            return {
                "answer": text,
                "citations": _citations(state.get("hits") or []),
                "degraded": True,
                "degrade_reason": reason,
                "status": "degraded",
                "steps": [step("degraded", reason=reason)],
            }

    return degraded


# ---- guard ---------------------------------------------------------------

def make_guard(deps: Deps):
    def guard(state: FdeState) -> dict:
        text = state.get("answer") or ""
        with current_tracer(deps).span("guard", chars=len(text)) as sp:
            try:
                safe, report = deps.guard(text)
            except Exception as exc:      # noqa: BLE001 - 脱敏失败宁可不出话
                sp.attrs["error"] = type(exc).__name__
                return {
                    "answer": "输出安全检查失败，已阻断本次回答。",
                    "guard": {"ok": False, "error": type(exc).__name__},
                    "status": "failed",
                    "steps": [step("guard", ok=False, error=type(exc).__name__)],
                }
            sp.attrs["hits"] = len(report.get("findings", []))
            return {
                "answer": safe,
                "guard": report,
                "steps": [step("guard", ok=True, findings=len(report.get("findings", [])))],
            }

    return guard


# ---- 审批判定 -------------------------------------------------------------

def _touches_sensitive(q: str, terms: tuple[str, ...]) -> bool:
    up = (q or "").upper()
    return any(t.upper() in up for t in terms)


def decide_review(state: FdeState, deps: Deps) -> bool:
    """是否需要人工复核。规则是显式的，便于审计与单测。

    触发条件（任一）：
    - 回答是降级态（没有依据却要出话）；
    - 问题触及敏感域（图纸 / 工艺参数 / BOM / 成本价 …）且发起人是受限角色。
    """
    if state.get("degraded"):
        return True
    if _touches_sensitive(state.get("question", ""), deps.sensitive_terms):
        return (state.get("role") or "user") in deps.review_roles
    return False


def make_prepare_review(deps: Deps):
    def prepare_review(state: FdeState) -> dict:
        need = decide_review(state, deps)
        return {
            "needs_review": need,
            "steps": [step("review_gate", need=need)],
        }

    return prepare_review
