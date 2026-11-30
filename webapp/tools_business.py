"""制造业业务工具：三个「做」的示例——建工单 / 查单据状态 / 触发重新解析。

选这三个不是为了覆盖业务，而是覆盖**三种工具语义**，让注册表的四个声明字段
都有真实落点：

| 工具 | 语义 | side_effect | timeout_s | 角色 |
|---|---|---|---|---|
| `create_ticket` | 写，重试会产生多张工单 | True | 5.0 | user |
| `get_ticket_status` | 读，幂等，可安全重试 | False | 3.0 | user |
| `trigger_reparse` | 写，但结果是异步的（返回 queued 不是 done） | True | 5.0 | admin |

## 落在哪

本文件写的是**本库两张表**（`agent_tickets` / `reparse_requests`），
不是真实 MES / ERP。这是有意的：真实环境这三个工具都该走连接器
（OpenAPI + Webhook），但那需要一个对端系统才能演示；本库落点让
「权限 / 超时 / 副作用 / 审计」四件事可以端到端跑通并被单测覆盖。

**不冒充**：`trigger_reparse` 只登记请求单，不假装已经把文档重解析完了——
`status` 明确是 `queued`，并注明真实链路应投队列由 worker 消费。
"""
from __future__ import annotations

import time
import uuid

from webapp import db, sandbox_client
from webapp.toolregistry import (
    CAP_CODE_EXEC,
    CAP_KB_REPARSE,
    CAP_TICKET_READ,
    CAP_TICKET_WRITE,
    SIDE_EFFECT_ASYNC,
    SIDE_EFFECT_DESTRUCTIVE,
    SIDE_EFFECT_NONE,
    SIDE_EFFECT_WRITE,
    ToolError,
    ToolSpec,
    register,
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ---------------------------------------------------------------- 写：建工单

def _create_ticket(user: dict, args: dict) -> dict:
    title = str(args["title"]).strip()
    if not title:
        raise ToolError("invalid_arguments", "title 不能为空白")
    body = str(args.get("body") or "").strip()
    priority = str(args.get("priority") or "normal")
    ticket_id = "TK-" + uuid.uuid4().hex[:8].upper()
    now = _now()

    conn = db.get_conn()
    try:
        conn.execute(
            "INSERT INTO agent_tickets(id,created_at,updated_at,requester,title,body,"
            "priority,status) VALUES (?,?,?,?,?,?,?,?)",
            (ticket_id, now, now, str(user.get("username") or "?"),
             title, body, priority, "open"),
        )
        conn.commit()
    finally:
        conn.close()

    # 正规审计给人看：谁在什么权限下建了什么单。与 tool_calls 的指标口径并存。
    db.log_action(user["username"], user["role"], "tool",
                  f"ticket:{ticket_id}", f"title={title[:80]} priority={priority}")
    return {"ticket_id": ticket_id, "status": "open",
            "priority": priority, "created_at": now}


# ---------------------------------------------------------------- 读：查单据

def _get_ticket_status(user: dict, args: dict) -> dict:
    ticket_id = str(args["ticket_id"]).strip()
    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT id,title,status,priority,requester,created_at,updated_at "
            "FROM agent_tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise ToolError("not_found", f"工单 {ticket_id} 不存在")
    return {
        "ticket_id": row["id"],
        "title": row["title"],
        "status": row["status"],
        "priority": row["priority"],
        "requester": row["requester"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


# ---------------------------------------------------------------- 写：触发重解析

def _trigger_reparse(user: dict, args: dict) -> dict:
    doc_id = str(args["doc_id"]).strip()
    reason = str(args.get("reason") or "").strip()

    conn = db.get_conn()
    try:
        doc = conn.execute("SELECT id FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if doc is None:
            raise ToolError("not_found", f"文档 {doc_id} 不存在")
        request_id = "RP-" + uuid.uuid4().hex[:8].upper()
        conn.execute(
            "INSERT INTO reparse_requests(id,created_at,doc_id,requester,reason,status) "
            "VALUES (?,?,?,?,?,?)",
            (request_id, _now(), doc_id, str(user.get("username") or "?"),
             reason, "queued"),
        )
        conn.commit()
    finally:
        conn.close()

    db.log_action(user["username"], user["role"], "tool",
                  f"reparse:{request_id}", f"doc={doc_id} reason={reason[:120]}")
    return {
        "request_id": request_id,
        "doc_id": doc_id,
        "status": "queued",
        "note": "已登记请求单；真实链路应投递队列由 worker 消费，本接口不阻塞等待解析",
    }


# ---------------------------------------------------------------- 注册

register(ToolSpec(
    name="create_ticket",
    description="建一张工单并返回工单号。**写操作**：重复调用会产生多张工单，"
                "调用方应先在本地判重再重试。",
    input_schema={
        "type": "object",
        "properties": {
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "body": {"type": "string", "maxLength": 4000},
            "priority": {"type": "string", "enum": ["normal", "high", "urgent"]},
        },
        "required": ["title"],
    },
    required_capability=frozenset({CAP_TICKET_WRITE}),
    timeout_s=5.0,
    side_effect=SIDE_EFFECT_WRITE,
    # write 级默认就要审批（见 APPROVAL_REQUIRED_LEVELS），这里显式写出来：
    # 「建一张工单」是对外可见的副作用，不该由 Agent 单方面决定。
    requires_approval=True,
    handler=_create_ticket,
    tags=("business", "write", "manufacturing"),
))

register(ToolSpec(
    name="get_ticket_status",
    description="按工单号查状态。**只读**，幂等，可安全重试。",
    input_schema={
        "type": "object",
        "properties": {
            "ticket_id": {"type": "string", "minLength": 1, "maxLength": 40},
        },
        "required": ["ticket_id"],
    },
    required_capability=frozenset({CAP_TICKET_READ}),
    timeout_s=3.0,
    side_effect=SIDE_EFFECT_NONE,
    handler=_get_ticket_status,
    tags=("business", "read", "manufacturing"),
))

register(ToolSpec(
    name="trigger_reparse",
    description="为指定文档登记一次重新解析请求。**写操作且仅 admin**："
                "返回 queued 请求号，不阻塞等待解析完成。",
    input_schema={
        "type": "object",
        "properties": {
            "doc_id": {"type": "string", "minLength": 1, "maxLength": 64},
            "reason": {"type": "string", "maxLength": 500},
        },
        "required": ["doc_id"],
    },
    required_capability=frozenset({CAP_KB_REPARSE}),
    timeout_s=5.0,
    # async 而不是 write：本工具只登记请求单（status='queued'），真正的重解析
    # 由后台消费。写请求单本身是幂等可重试的，不需要事前审批——
    # 审批留给「同步改了别人能看见的数据」那一类。
    side_effect=SIDE_EFFECT_ASYNC,
    requires_approval=False,
    handler=_trigger_reparse,
    tags=("business", "write", "admin"),
))


# ---------------------------------------------------------------- 沙盒代码执行

def _python_interpreter(args: dict, user: dict) -> dict:
    """在受限容器里跑一段 Python，结果原样交给调用方，不做二次解读。"""
    code = (args or {}).get("code") or ""
    if not code.strip():
        raise ToolError("invalid_argument", "code 不能为空")

    try:
        r = sandbox_client.run_python(code, timeout_s=args.get("timeout_s"))
    except sandbox_client.SandboxUnavailable as e:
        # 沙盒不可用属于环境问题。**绝不降级到本地 exec** ——
        # 那等于把隔离整个绕过去，比不提供这个工具危险得多。
        raise ToolError("sandbox_unavailable", str(e)) from e

    db.log_action(
        user["username"], user["role"], "tool", "python_interpreter",
        f"chars={len(code)} ok={r.ok} exit={r.exit_code} "
        f"timeout={r.meta.get('timeout_s')} timed_out={r.timed_out} oom={r.oom_killed}",
    )
    return r.as_dict()


register(ToolSpec(
    name="python_interpreter",
    description="在无网络、只读根文件系统、非 root、限 CPU/内存/时长的容器里执行 Python，"
                "返回 stdout / stderr / 退出码。适合算数、处理文本、验证逻辑；"
                "不能联网、不能读写宿主文件、不能装包、不保留任何状态。",
    input_schema={
        "type": "object",
        "properties": {
            "code": {"type": "string", "minLength": 1, "maxLength": 20000},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": 30},
        },
        "required": ["code"],
    },
    required_capability=frozenset({CAP_CODE_EXEC}),
    # 外层给 40s：沙盒内部硬超时更短（默认 10s），这层只是别让线程池先放弃
    timeout_s=40.0,
    # 任意代码执行按最严的级别处理：可能删数据、可能对外发请求（虽然网络已断），
    # 一律要人工审批，不给 Agent 单方面决定的空间。
    side_effect=SIDE_EFFECT_DESTRUCTIVE,
    requires_approval=True,
    handler=_python_interpreter,
    tags=("code", "sandbox", "admin"),
))
