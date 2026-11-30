"""Agent 工具层端点：JSON-RPC 2.0 over HTTP **子集** + 工具声明 + 调用指标。

## 这一层现在管什么

1. `POST /api/mcp` —— JSON-RPC 分发（`initialize` / `ping` / `tools/list` / `tools/call`）。
2. `GET  /api/mcp/tools` —— 工具声明视图（四个字段：schema / 角色 / 超时 / 副作用）。
3. `GET  /api/mcp/stats` —— 工具调用成功率、P95、失败原因分布（仅 admin）。

工具本身不在这里实现：检索类在 `_register_search_tools()`，业务类在
`webapp/tools_business.py`。本文件只做协议编解码，**加工具不用改这里**——
这是把硬编码 4 个检索工具改成注册表的主要理由。

## 边界（照旧说清楚）

- 不是完整 MCP：没有 stdio / SSE 传输、能力协商、会话管理、resources / prompts、增量通知；
  只实现 Streamable-HTTP 风格的一个 POST 端点。
- 不引入 `mcp` SDK：四路取证全部走 `rag.retrieve` 的公开结果，不读 `kb_routes` 内部状态。
- 工具层已具备 `input_schema / required_role / timeout_s / side_effect` 与调用审计；
  但**超时杀不掉执行中的线程**（见 `toolregistry` 模块注释的边界）。
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from webapp import rag, settings, toolregistry
from webapp.deps import get_current_user, require_admin
from webapp.toolregistry import ToolSpec, register

router = APIRouter(prefix="/api/mcp", tags=["mcp"])

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "p5-kb-mcp-demo"

_SEARCH_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "minLength": 1, "maxLength": 2000},
        "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
    },
    "required": ["question"],
}


def _search_handler(routes: list[str] | None):
    """把一路（或「当前已开启的几路」）包成工具 handler。

    `routes=None` 表示 `fusion_search`：取配置里已开启的路，不擅自打开关着的路——
    默认只有向量开，所以默认融合结果等价于向量检索，这是如实反映开关。
    """

    def _handler(user: dict, args: dict) -> dict:
        question = args["question"]
        top_k = args.get("top_k") or rag.TOP_K
        use_routes = routes if routes is not None else settings.routes_on()
        hits, meta = rag.retrieve(question, top_k=top_k, with_meta=True, routes=use_routes)
        return {
            "routes_requested": use_routes,
            "hits": hits,  # 每条含 doc_title / text / snippet / score / routes / fusion_score
            "meta": {
                "retrieval_mode": meta["retrieval_mode"],
                "routes": meta["routes"],
                "fusion": meta["fusion"],
                "fallback_reason": meta["fallback_reason"],
                "rerank": meta["rerank"],
                "embedding_model": meta["embedding_model"],
            },
        }

    return _handler


def _register_search_tools() -> None:
    """四个检索工具：全是「查」，`side_effect=False`，可安全重试。"""
    specs = [
        ("vector_search", ["vector"],
         "向量检索：从已入库原文的文档分块里找证据（手册/合同的具体段落），"
         "适合回答「原文里具体怎么写的」。"),
        ("graph_search", ["graph"],
         "图谱检索：沿实体关系多跳找线索（依赖 Neo4j），"
         "适合回答「谁和谁有关、顺着关系能走到哪」。"),
        ("wiki_search", ["wiki"],
         "LLM Wiki 检索：读整理好的业务概念 / 流程 / 规则与证据链"
         "（有场景与构建门禁），适合回答「这项业务怎么运转」。"),
        ("fusion_search", None,
         "多路融合：对当前已开启的检索路同时取证，"
         "按「多路命中优先 + RRF」融合排序（默认只开向量）。"),
    ]
    for name, routes, desc in specs:
        if toolregistry.get(name) is None:
            register(ToolSpec(
                name=name,
                description=desc,
                input_schema=_SEARCH_SCHEMA,
                required_role="user",
                timeout_s=20.0,   # 检索含 embedding + rerank，给足但仍有上限
                side_effect=False,
                handler=_search_handler(routes),
                tags=("retrieval", "read"),
            ))


_register_search_tools()

# 业务工具在检索之后注册：`tools/list` 的展示顺序以「原有 4 个检索工具在前」为准，
# 避免老客户端按位置取工具时错位。import 即注册（见 tools_business 模块末尾），
# 放在这里而不是文件顶部，就是为了固定这个顺序。
from webapp import tools_business  # noqa: E402,F401


class RPCRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str
    params: dict = Field(default_factory=dict)


def _result(rpc_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _error(rpc_id, code: int, message: str) -> dict:
    """JSON-RPC 错误走 HTTP 200：协议层的错不是 HTTP 层的错，客户端看 error 字段。"""
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def _text_payload(payload: dict) -> dict:
    """MCP 风格 content：把结构化结果序列化成一段 text 交给 Agent。"""
    return {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}


# 工具失败类型 → JSON-RPC 错误码。业务失败用 -32000 段（实现自定义错误），
# 参数问题用 -32602（协议里的 Invalid params）。
_RPC_CODE = {
    "invalid_arguments": -32602,
    "unknown_tool": -32602,
    "permission_denied": -32003,
    "not_found": -32004,
    "timeout": -32001,
    "internal_error": -32000,
}


def _call_tool(rpc_id, name, arguments, user: dict) -> dict:
    res = toolregistry.execute(name, arguments, user)
    if res.ok:
        # **平铺而不是多包一层 `data`**：检索工具的返回形状
        # （routes_requested / hits / meta）是对外契约，外面套壳属于无谓的 breaking change。
        # 业务工具返回的字段名与检索不冲突，同样适用。
        data = res.data if isinstance(res.data, dict) else {"result": res.data}
        payload = {**data, "tool": name, "duration_ms": res.duration_ms}
        return _result(rpc_id, _text_payload(payload))
    return _error(rpc_id, _RPC_CODE.get(res.error_type or "", -32000),
                  f"[{res.error_type}] {res.error_message}")


@router.post("")
def mcp_rpc(req: RPCRequest, user: dict = Depends(get_current_user)):
    """单端点 JSON-RPC 分发：initialize / ping / tools/list / tools/call。"""
    if req.jsonrpc != "2.0":
        return _error(req.id, -32600, "Invalid Request: jsonrpc 必须是 '2.0'")

    if req.method == "initialize":
        return _result(req.id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {
                "name": SERVER_NAME,
                "version": "0.2.0-demo-tool-registry",
                "note": "MCP 风格的 HTTP JSON-RPC 子集，不是完整 MCP 协议实现；"
                        "工具由注册表提供，含权限 / 超时 / 副作用声明与调用审计",
            },
        })
    if req.method == "ping":
        return _result(req.id, {"status": "ok"})
    if req.method == "tools/list":
        return _result(req.id, {"tools": toolregistry.describe()})
    if req.method == "tools/call":
        return _call_tool(
            req.id,
            req.params.get("name"),
            req.params.get("arguments", {}),
            user,
        )
    return _error(req.id, -32601, f"未知方法: {req.method}")


@router.get("/tools")
def list_tools(_: dict = Depends(get_current_user)) -> dict:
    """工具声明视图：人看得懂的四个字段，不用去读代码。"""
    specs = toolregistry.describe()
    return {
        "count": len(specs),
        "tools": specs,
        "legend": {
            "requiredRole": "user / admin；admin 可调用 user 的全部工具",
            "timeoutS": "单次执行上限（秒）；超时即判失败，但线程不会被杀掉",
            "sideEffect": "true 表示会改数据，调用方不要盲目重试",
        },
    }


@router.get("/stats")
def tool_stats(
    days: int = Query(7, ge=1, le=365),
    tool: str | None = Query(None),
    _: dict = Depends(require_admin),
) -> dict:
    """成功率 / P95 / 失败原因分布。运维视图，仅 admin。"""
    return toolregistry.stats(days=days, tool=tool)
