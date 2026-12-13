"""AgentFlow —— 面向制造业 FDE 场景的状态化 Agent 编排层。

定位：**可选能力，不污染主链路**。webapp 的 SSE 问答走的是原来的
`routers_chat.py`（检索 → 脱敏 → 流式生成），本包是并行的第二条路径，
用 LangGraph 提供「多步 + 可中断 + 可恢复 + 可审批」的编排能力。

对外只有四个名字：`ask` / `resume` / `Runner` / `build_graph`。
"""
from agentflow.graph import build_graph, draw_mermaid
from agentflow.runner import AskResult, Runner, ask, build_checkpointer, build_default_deps
from agentflow.state import FdeState, new_state
from agentflow.tracing import build_trace, recent

__all__ = [
    "FdeState", "new_state",
    "Runner", "AskResult", "ask", "build_graph",
    "build_checkpointer", "build_default_deps",
    "build_trace", "recent", "draw_mermaid",
]

__version__ = "0.1.0"
