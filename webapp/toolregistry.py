"""业务工具注册表：把「检索出口」扩成「Agent 可调用的业务工具层」。

## 为什么是独立一层，而不是继续写在路由里

`routers_mcp.py` 原来硬编码 4 个检索工具，全是「查」。要变成「业务工具层」，
有四件事必须同时存在，否则就只是多了几个 endpoint：

| 声明字段 | 作用 | 缺了会怎样 |
|---|---|---|
| `input_schema` | 入参 JSON Schema（required / type / enum / 范围） | Agent 只能猜参数，错在运行时才炸 |
| `required_role` | `user` / `admin` | 写操作对普通账号敞开 |
| `timeout_s` | 单次执行上限 | 一个卡住的工具拖死整个 Agent 循环 |
| `side_effect` | True 表示会改数据 | 自动重试会把「建工单」执行两遍 |

这四件事是**注册表的职责**。路由只做 JSON-RPC 编解码，工具声明与执行全在这里，
加工具不用改路由。

## 审计口径

`tool_calls` 每调用一行，只写**参数摘要**（sha256 前 16 位）与字节数，**不写原文**：
工单正文、用户问题都可能带敏感信息，回放原文属于 `audit_logs` 的职责。
写操作另外调一次 `db.log_action`，那是给人看的正规审计；这张表只服务
「成功率 / P95 / 失败原因分布」三个指标。

审计是旁路：写失败不影响工具结果，但 `ToolResult.audit_ok=False` 会如实返回，
不静默吞掉。

## 已知边界（别夸大）

- **超时杀不掉线程**：`ThreadPoolExecutor` 只能让调用方不再等，handler 仍在跑。
  真正的硬超时需要进程隔离或协作式取消；这里对写工具是「超时即标记失败，
  但副作用可能已发生」，所以 `side_effect=True` 的工具必须能幂等或被人工核对。
- **无重试**：`side_effect=False` 的重试策略留给调用方（Agent 侧），注册表不自动重试，
  避免把「读超时」和「写超时」混成一套语义。
- **无速率限制**：单工具 QPS 限制未做，接入层靠既有 `ratelimit_dist`。
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable

from webapp import db

# 角色等级：与 `webapp/deps.py` 的 user / admin 口径一致，不新造角色。
ROLE_LEVEL: dict[str, int] = {"user": 1, "admin": 2}

# 工具执行线程池。四个 worker 够演示；真实环境应按工具类型隔离池，
# 否则一个慢工具会占满池子拖住其他工具（这条写在 README 的边界里）。
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="tool")


class ToolError(Exception):
    """工具执行的**预期失败**：参数错、权限不足、目标不存在、超时。

    与程序缺陷区分开——这些要计入失败原因分布，不该变成 HTTP 500。
    """

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的完整声明。四个字段缺一不可，`handler` 是唯一实现入口。"""

    name: str
    description: str
    input_schema: dict
    required_role: str
    timeout_s: float
    side_effect: bool
    handler: Callable[[dict, dict], Any]
    tags: tuple[str, ...] = ()


@dataclass
class ToolResult:
    ok: bool
    tool: str
    data: Any = None
    error_type: str | None = None
    error_message: str | None = None
    duration_ms: int = 0
    audit_ok: bool = True
    side_effect: bool = False

    def as_dict(self) -> dict:
        out = {
            "ok": self.ok,
            "tool": self.tool,
            "duration_ms": self.duration_ms,
            "side_effect": self.side_effect,
            "audit_ok": self.audit_ok,
        }
        if self.ok:
            out["data"] = self.data
        else:
            out["error"] = {"type": self.error_type, "message": self.error_message}
        return out


REGISTRY: dict[str, ToolSpec] = {}
_ORDER: list[str] = []


def register(spec: ToolSpec) -> ToolSpec:
    """注册一个工具。重复名 / 未知角色 / 非正超时值都在导入期直接失败。"""
    if spec.name in REGISTRY:
        raise ValueError(f"工具重复注册: {spec.name}")
    if spec.required_role not in ROLE_LEVEL:
        raise ValueError(f"未知角色 {spec.required_role!r}，只支持 {list(ROLE_LEVEL)}")
    if not isinstance(spec.timeout_s, (int, float)) or spec.timeout_s <= 0:
        raise ValueError(f"{spec.name} 的 timeout_s 必须是正数")
    REGISTRY[spec.name] = spec
    _ORDER.append(spec.name)
    return spec


def unregister(name: str) -> None:
    """测试与灰度下线用；生产运行期不应调用。"""
    REGISTRY.pop(name, None)
    if name in _ORDER:
        _ORDER.remove(name)


def get(name: str) -> ToolSpec | None:
    return REGISTRY.get(name)


def all_specs() -> list[ToolSpec]:
    return [REGISTRY[n] for n in _ORDER]


def describe() -> list[dict]:
    """给 `tools/list` 与 `/api/mcp/tools` 用的声明视图。

    四个自定义字段放在 `annotations` 里而不是平铺：MCP 的 `Tool` 结构只认
    `name` / `description` / `inputSchema`，多塞顶层键会被严格客户端判为非法；
    `annotations` 是协议允许的扩展位。
    """
    return [
        {
            "name": s.name,
            "description": s.description,
            "inputSchema": s.input_schema,
            "annotations": {
                "requiredRole": s.required_role,
                "timeoutS": s.timeout_s,
                "sideEffect": s.side_effect,
                "tags": list(s.tags),
            },
        }
        for s in all_specs()
    ]


# ---------------------------------------------------------------- 参数校验

def _validate(schema: dict, args: Any) -> None:
    """JSON Schema 的最小子集：够拦住「缺参数 / 类型错 / 越界 / 枚举外」。

    刻意不引 `jsonschema` 依赖：这里只用 required + properties 的
    type / enum / minimum / maximum / minLength / maxLength，
    多引一个包换不来额外安全性（未知键默认放行，见下方注释）。
    """
    if not isinstance(args, dict):
        raise ToolError("invalid_arguments", "arguments 必须是对象")

    for key in schema.get("required") or []:
        if key not in args:
            raise ToolError("invalid_arguments", f"缺少必填参数: {key}")

    props: dict = schema.get("properties") or {}
    for key, value in args.items():
        rule = props.get(key)
        if not rule:
            # additionalProperties 默认允许：Agent 多传一个 hint 字段不该被拒，
            # 但 handler 只取自己声明的键。
            continue
        want = rule.get("type")
        if want == "string":
            if not isinstance(value, str):
                raise ToolError("invalid_arguments", f"{key} 必须是字符串")
            if "maxLength" in rule and len(value) > rule["maxLength"]:
                raise ToolError("invalid_arguments", f"{key} 超过 {rule['maxLength']} 字符")
            if "minLength" in rule and len(value) < rule["minLength"]:
                raise ToolError("invalid_arguments", f"{key} 少于 {rule['minLength']} 字符")
        elif want == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolError("invalid_arguments", f"{key} 必须是整数")
            if "minimum" in rule and value < rule["minimum"]:
                raise ToolError("invalid_arguments", f"{key} 不能小于 {rule['minimum']}")
            if "maximum" in rule and value > rule["maximum"]:
                raise ToolError("invalid_arguments", f"{key} 不能大于 {rule['maximum']}")
        elif want == "boolean":
            if not isinstance(value, bool):
                raise ToolError("invalid_arguments", f"{key} 必须是布尔值")
        elif want == "array":
            if not isinstance(value, list):
                raise ToolError("invalid_arguments", f"{key} 必须是数组")
        if "enum" in rule and value not in rule["enum"]:
            raise ToolError("invalid_arguments", f"{key} 必须是 {rule['enum']} 之一")


# ---------------------------------------------------------------- 执行与审计

def _digest(payload: Any) -> tuple[str, int]:
    """参数摘要：只回指纹与字节数，不回原文。

    用 `default=str` 兜住不可序列化的值，而不是抛错——审计不该因为
    Agent 传了个奇怪对象就把工具调用判失败。
    """
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        raw = repr(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16], len(raw.encode("utf-8"))


def _audit(spec: ToolSpec | None, tool: str, user: dict, result: ToolResult,
           args: Any) -> bool:
    """写一行 `tool_calls`。返回是否写成功（失败不抛）。"""
    digest, nbytes = _digest(args)
    try:
        conn = db.get_conn()
        try:
            conn.execute(
                "INSERT INTO tool_calls(id,ts,tool,actor,role,ok,duration_ms,error_type,"
                "error_msg,side_effect,args_digest,args_bytes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex,
                    time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    tool,
                    str(user.get("username") or "?"),
                    str(user.get("role") or "user"),
                    result.ok,
                    result.duration_ms,
                    result.error_type,
                    (result.error_message or "")[:500],
                    bool(spec.side_effect) if spec else False,
                    digest,
                    nbytes,
                ),
            )
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception:
        # 审计旁路：失败不影响工具结果，但结果里会带 audit_ok=False。
        return False


def _finish(spec: ToolSpec | None, tool: str, user: dict, t0: float,
            err: ToolError | None = None, data: Any = None,
            args: Any = None) -> ToolResult:
    duration_ms = int((time.perf_counter() - t0) * 1000)
    result = ToolResult(
        ok=err is None,
        tool=tool,
        data=data,
        error_type=err.error_type if err else None,
        error_message=err.message if err else None,
        duration_ms=duration_ms,
        side_effect=bool(spec.side_effect) if spec else False,
    )
    result.audit_ok = _audit(spec, tool, user, result, args if args is not None else {})
    return result


def execute(name: str, arguments: Any, user: dict) -> ToolResult:
    """执行一个工具：角色 → 参数 → 超时 → 审计。

    顺序是有意的：**先判权限再校验参数**。参数错误信息会暴露「这个工具要什么」，
    对无权调用者不该给这层信息。
    """
    t0 = time.perf_counter()
    spec = REGISTRY.get(name)
    if spec is None:
        return _finish(None, name, user, t0,
                       ToolError("unknown_tool", f"未知工具: {name}"), args=arguments)

    role = str(user.get("role") or "user")
    if ROLE_LEVEL.get(role, 0) < ROLE_LEVEL[spec.required_role]:
        return _finish(spec, name, user, t0,
                       ToolError("permission_denied",
                                 f"{name} 需要 {spec.required_role} 角色，当前 {role}"),
                       args=arguments)
    try:
        _validate(spec.input_schema, arguments)
    except ToolError as e:
        return _finish(spec, name, user, t0, e, args=arguments)

    future = _EXECUTOR.submit(spec.handler, user, dict(arguments))
    try:
        data = future.result(timeout=spec.timeout_s)
    except FutureTimeout:
        future.cancel()
        return _finish(spec, name, user, t0,
                       ToolError("timeout", f"超过 {spec.timeout_s}s 未返回"),
                       args=arguments)
    except ToolError as e:
        return _finish(spec, name, user, t0, e, args=arguments)
    except Exception as e:  # 程序缺陷：如实归类，不伪装成参数问题
        return _finish(spec, name, user, t0,
                       ToolError("internal_error", f"{type(e).__name__}: {e}"),
                       args=arguments)
    return _finish(spec, name, user, t0, None, data=data, args=arguments)


# ---------------------------------------------------------------- 统计

def stats(days: int = 7, tool: str | None = None) -> dict:
    """成功率 / P95 延迟 / 失败原因分布。

    直接 SQL 聚合，不把明细拉回 Python：这张表会长得比审计日志快。
    `percentile_cont` 是 PG 的连续分位，样本少时比 `percentile_disc` 稳。
    """
    days = max(1, min(int(days), 365))
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))

    where = "ts > ?"
    params: list[Any] = [since]
    if tool:
        where += " AND tool = ?"
        params.append(tool)

    conn = db.get_conn()
    try:
        head = conn.execute(
            "SELECT count(*) AS n, count(*) FILTER (WHERE ok) AS ok_n, "
            "percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms, "
            "avg(duration_ms) AS avg_ms "
            f"FROM tool_calls WHERE {where}",
            tuple(params),
        ).fetchone()
        by_tool = conn.execute(
            "SELECT tool, count(*) AS n, count(*) FILTER (WHERE ok) AS ok_n, "
            "percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95_ms "
            f"FROM tool_calls WHERE {where} GROUP BY tool ORDER BY n DESC",
            tuple(params),
        ).fetchall()
        failures = conn.execute(
            "SELECT tool, coalesce(error_type,'unknown') AS error_type, count(*) AS n "
            f"FROM tool_calls WHERE {where} AND ok = false "
            "GROUP BY tool, coalesce(error_type,'unknown') ORDER BY n DESC",
            tuple(params),
        ).fetchall()
    finally:
        conn.close()

    total = int(head["n"] or 0)
    ok_n = int(head["ok_n"] or 0)
    return {
        "window_days": days,
        "total": total,
        "ok": ok_n,
        "success_rate": round(ok_n / total, 4) if total else None,
        "p95_ms": float(head["p95_ms"]) if head["p95_ms"] is not None else None,
        "avg_ms": float(head["avg_ms"]) if head["avg_ms"] is not None else None,
        "by_tool": [
            {
                "tool": r["tool"],
                "total": int(r["n"]),
                "ok": int(r["ok_n"]),
                "success_rate": round(int(r["ok_n"]) / int(r["n"]), 4) if int(r["n"]) else None,
                "p95_ms": float(r["p95_ms"]) if r["p95_ms"] is not None else None,
            }
            for r in by_tool
        ],
        "failures": [
            {"tool": r["tool"], "error_type": r["error_type"], "count": int(r["n"])}
            for r in failures
        ],
    }
