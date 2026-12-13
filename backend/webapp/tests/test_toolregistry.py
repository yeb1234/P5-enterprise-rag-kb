"""业务工具层：声明完整性、权限边界、参数校验、超时、审计与指标。

分两层：
- **单元级**直接调 `toolregistry.execute`，不经过 HTTP —— 覆盖权限 / 参数 / 超时 /
  建单-查单闭环 / 审计落库，是这张表的主要防线；
- **HTTP 级**验 `/api/mcp` 的 `tools/list` / `tools/call`、`/api/mcp/tools`、
  `/api/mcp/stats`，证明真接进了 FastAPI 而不是只有函数能跑。

隔离库由 `conftest.py` 的 session 级 schema 提供，`pg_init.sql` 里已建三张新表。
"""
from __future__ import annotations

import time
import uuid

import pytest
from fastapi.testclient import TestClient

from webapp import db, toolregistry as tr
from webapp.main import app

USER = {"username": "t_user", "role": "user"}
ADMIN = {"username": "admin", "role": "admin"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def admin_h(client):
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


@pytest.fixture
def user_h(client):
    name = "tu_" + uuid.uuid4().hex[:8]
    r = client.post("/api/auth/register",
                    json={"username": name, "email": f"{name}@example.com",
                          "password": "pw123456"})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def _insert_doc(doc_id: str) -> None:
    conn = db.get_conn()
    try:
        conn.execute(
            "INSERT INTO documents(id,owner_id,filename,title,status) VALUES (?,?,?,?,?)",
            (doc_id, "t_owner", "spec.pdf", "测试手册", "ready"),
        )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------- 声明

def test_all_tools_declare_four_fields():
    """每个工具都必须有 schema / 能力 / 超时 / 副作用四个声明。"""
    specs = tr.all_specs()
    assert len(specs) >= 7, f"工具数不足，实际 {len(specs)}"

    for s in specs:
        assert isinstance(s.input_schema, dict) and s.input_schema.get("type") == "object", s.name
        assert s.required_capability, f"{s.name} 没声明能力"
        assert set(s.required_capability) <= tr.ALL_CAPABILITIES, s.name
        assert isinstance(s.timeout_s, (int, float)) and s.timeout_s > 0, s.name
        assert s.side_effect in tr.SIDE_EFFECTS, s.name
        # requires_approval 由级别推导，必须是明确的 bool
        assert isinstance(s.requires_approval, bool), s.name

    names = {s.name for s in specs}
    assert {"create_ticket", "get_ticket_status", "trigger_reparse"} <= names
    assert {"vector_search", "graph_search", "wiki_search", "fusion_search"} <= names


def test_search_tools_are_readonly():
    """四个检索工具都是纯读：side_effect 必须是 none，否则重试策略会误判。"""
    for name in ("vector_search", "graph_search", "wiki_search", "fusion_search"):
        spec = tr.get(name)
        assert spec is not None, name
        assert spec.side_effect == tr.SIDE_EFFECT_NONE
        assert spec.requires_approval is False
        assert spec.required_capability == frozenset({tr.CAP_KB_READ})


def test_side_effect_tools_respect_roles():
    """写工具的边界：建单要 ticket:write + 审批；重解析要 kb:reparse，user 没有。"""
    create = tr.get("create_ticket")
    assert create.side_effect == tr.SIDE_EFFECT_WRITE
    assert create.requires_approval is True
    assert create.required_capability == frozenset({tr.CAP_TICKET_WRITE})
    assert "user" in tr.ROLE_CAPABILITIES and tr.CAP_TICKET_WRITE in tr.ROLE_CAPABILITIES["user"]

    reparse = tr.get("trigger_reparse")
    assert reparse.side_effect == tr.SIDE_EFFECT_ASYNC
    assert reparse.requires_approval is False
    assert reparse.required_capability == frozenset({tr.CAP_KB_REPARSE})
    assert tr.CAP_KB_REPARSE not in tr.ROLE_CAPABILITIES["user"]
    assert tr.CAP_KB_REPARSE in tr.ROLE_CAPABILITIES["admin"]


# ---------------------------------------------------------------- 失败路径

def test_unknown_tool():
    res = tr.execute("no_such_tool", {}, USER)
    assert res.ok is False
    assert res.error_type == "unknown_tool"


def test_missing_required_argument():
    res = tr.execute("create_ticket", {"body": "只有正文没有标题"}, USER,
                     approval="test-approved")
    assert res.ok is False
    assert res.error_type == "invalid_arguments"
    assert "title" in (res.error_message or "")


def test_enum_rejected():
    res = tr.execute("create_ticket", {"title": "x", "priority": "p0"}, USER,
                     approval="test-approved")
    assert res.ok is False
    assert res.error_type == "invalid_arguments"


def test_write_tool_needs_approval():
    """write 级工具没带凭证一律拒，且这次拒绝本身要落审计。"""
    res = tr.execute("create_ticket", {"title": "无凭证建单"}, USER)
    assert res.ok is False
    assert res.error_type == "needs_approval"
    assert "approval" in (res.error_message or "")

    conn = db.get_conn()
    try:
        n = conn.execute(
            "SELECT count(*) AS c FROM tool_calls WHERE tool = 'create_ticket' "
            "AND error_type = 'needs_approval'"
        ).fetchone()["c"]
    finally:
        conn.close()
    assert n >= 1, "被审批闸拦下的调用也要留痕"


def test_approval_does_not_bypass_capability():
    """审批凭证只回答「人同意了」，不回答「你有没有这个权限」。"""
    res = tr.execute("trigger_reparse", {"doc_id": "doc_x"}, USER,
                     approval="test-approved")
    assert res.ok is False
    assert res.error_type == "permission_denied"


def test_permission_denied_for_admin_tool():
    """user 调 admin 工具：拒绝，且**不产生请求单**（先判权限再动数据）。"""
    doc_id = "doc_" + uuid.uuid4().hex[:8]
    _insert_doc(doc_id)
    res = tr.execute("trigger_reparse", {"doc_id": doc_id}, USER)
    assert res.ok is False
    assert res.error_type == "permission_denied"

    conn = db.get_conn()
    try:
        n = conn.execute(
            "SELECT count(*) AS c FROM reparse_requests WHERE doc_id = ?", (doc_id,)
        ).fetchone()["c"]
    finally:
        conn.close()
    assert n == 0


def test_timeout_marks_failure():
    """超时必须归为 timeout，而不是让调用方无限等。"""
    name = "slow_probe_" + uuid.uuid4().hex[:6]
    tr.register(tr.ToolSpec(
        name=name,
        description="测试超时用",
        input_schema={"type": "object", "properties": {}},
        required_capability=frozenset({tr.CAP_KB_READ}),
        timeout_s=0.05,
        side_effect=tr.SIDE_EFFECT_NONE,
        handler=lambda user, args: (time.sleep(0.6), {"late": True})[1],
    ))
    try:
        res = tr.execute(name, {}, USER)
    finally:
        tr.unregister(name)
    assert res.ok is False
    assert res.error_type == "timeout"


# ---------------------------------------------------------------- 成功路径

def test_ticket_roundtrip():
    """建单 → 查单闭环，状态与优先级原样带回。"""
    created = tr.execute("create_ticket",
                         {"title": "主轴异响", "body": "第 3 台加工中心",
                          "priority": "high"}, USER,
                         approval="test-approved")
    assert created.ok is True, created.as_dict()
    ticket_id = created.data["ticket_id"]
    assert created.data["status"] == "open"

    got = tr.execute("get_ticket_status", {"ticket_id": ticket_id}, USER)
    assert got.ok is True
    assert got.data["ticket_id"] == ticket_id
    assert got.data["status"] == "open"
    assert got.data["priority"] == "high"
    assert got.data["title"] == "主轴异响"


def test_reparse_not_found():
    res = tr.execute("trigger_reparse", {"doc_id": "doc_missing_" + uuid.uuid4().hex[:6]}, ADMIN)
    assert res.ok is False
    assert res.error_type == "not_found"


def test_reparse_ok_for_admin():
    doc_id = "doc_" + uuid.uuid4().hex[:8]
    _insert_doc(doc_id)
    res = tr.execute("trigger_reparse",
                     {"doc_id": doc_id, "reason": "换版后重解析"}, ADMIN)
    assert res.ok is True, res.as_dict()
    assert res.data["status"] == "queued"
    assert res.data["doc_id"] == doc_id


# ---------------------------------------------------------------- 审计

def test_tool_calls_has_no_raw_argument_column():
    """审计表结构层面就没有「原文参数」列——不是靠代码自觉不写。"""
    conn = db.get_conn()
    try:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'tool_calls'"
        ).fetchall()
    finally:
        conn.close()
    cols = {r["column_name"] for r in rows}
    assert "args_digest" in cols
    assert "args_bytes" in cols
    assert not ({"args", "arguments", "args_json", "payload"} & cols), cols


def _count_tool_rows(tool: str, ok_only: bool | None = None) -> int:
    sql = "SELECT count(*) AS c FROM tool_calls WHERE tool = ?"
    params: list = [tool]
    if ok_only is not None:
        sql += " AND ok = ?"
        params.append(ok_only)
    conn = db.get_conn()
    try:
        return int(conn.execute(sql, tuple(params)).fetchone()["c"])
    finally:
        conn.close()


def test_audit_row_written_with_digest():
    """失败调用要落一行 ok=false；`ts` 是秒级，用计数差断言而不是 ORDER BY LIMIT 1。"""
    before_total = _count_tool_rows("get_ticket_status")
    before_failed = _count_tool_rows("get_ticket_status", ok_only=False)

    tr.execute("get_ticket_status", {"ticket_id": "TK-NOT-EXIST"}, USER)

    assert _count_tool_rows("get_ticket_status") == before_total + 1
    assert _count_tool_rows("get_ticket_status", ok_only=False) == before_failed + 1

    conn = db.get_conn()
    try:
        row = conn.execute(
            "SELECT args_digest, args_bytes, role FROM tool_calls "
            "WHERE tool = 'get_ticket_status' AND ok = false ORDER BY ts DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert len(row["args_digest"]) == 16
    assert row["args_bytes"] > 0
    assert row["role"] == "user"


def test_stats_shape():
    tr.execute("create_ticket", {"title": "指标样本"}, USER, approval="test-approved")
    s = tr.stats(days=1)
    assert set(s) >= {"window_days", "total", "ok", "success_rate", "p95_ms", "by_tool", "failures"}
    assert s["total"] >= 1
    assert 0.0 <= s["success_rate"] <= 1.0
    assert isinstance(s["by_tool"], list) and s["by_tool"]
    assert s["by_tool"][0]["total"] >= 1


# ---------------------------------------------------------------- HTTP

def test_http_tools_list(client, admin_h):
    r = client.post("/api/mcp", headers=admin_h,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert r.status_code == 200
    tools = r.json()["result"]["tools"]
    assert len(tools) >= 7
    for t in tools:
        ann = t["annotations"]
        assert ann["requiredRole"] in {"user", "admin"}
        assert ann["timeoutS"] > 0
        assert ann["sideEffect"] in tr.SIDE_EFFECTS
        assert isinstance(ann["requiredCapability"], list) and ann["requiredCapability"]
        assert isinstance(ann["requiresApproval"], bool)


def test_http_tools_list_filters_by_capability(client, user_h):
    """普通用户的 tools/list 里不该出现他调不动的工具。"""
    r = client.post("/api/mcp", headers=user_h,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert r.status_code == 200
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert "trigger_reparse" not in names, "用户没有 kb:reparse，不该看到重解析工具"
    assert {"vector_search", "create_ticket"} <= names

    r2 = client.post("/api/mcp", headers=user_h,
                     json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                           "params": {"name": "trigger_reparse",
                                      "arguments": {"doc_id": "x"}}})
    assert r2.json()["error"]["code"] == -32003


def test_http_per_client_scope(client, admin_h, monkeypatch):
    """admin token 挂在只读客户端上，也只能列/调读工具（per-client scope）。"""
    monkeypatch.setenv("MCP_READONLY_CLIENTS", "cursor")
    h = {**admin_h, "X-MCP-Client": "cursor"}

    r = client.post("/api/mcp", headers=h,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    names = {t["name"] for t in r.json()["result"]["tools"]}
    assert "trigger_reparse" not in names
    assert "create_ticket" not in names
    assert "vector_search" in names

    r2 = client.post("/api/mcp", headers=h,
                     json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                           "params": {"name": "create_ticket",
                                      "arguments": {"title": "x"},
                                      "approval": "yes"}})
    assert r2.json()["error"]["code"] == -32003
    assert "cursor" in r2.json()["error"]["message"]


def test_http_tools_call_permission_code(client, user_h):
    r = client.post("/api/mcp", headers=user_h,
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "trigger_reparse",
                                     "arguments": {"doc_id": "whatever"}}})
    assert r.status_code == 200
    body = r.json()
    assert "error" in body
    assert body["error"]["code"] == -32003
    assert "permission_denied" in body["error"]["message"]


def test_http_tools_declaration(client, admin_h):
    r = client.get("/api/mcp/tools", headers=admin_h)
    assert r.status_code == 200
    body = r.json()
    assert body["count"] >= 7
    assert "legend" in body


def test_http_stats_admin_only(client, user_h, admin_h):
    assert client.get("/api/mcp/stats", headers=user_h).status_code in (401, 403)
    r = client.get("/api/mcp/stats", headers=admin_h)
    assert r.status_code == 200
    assert "success_rate" in r.json()
