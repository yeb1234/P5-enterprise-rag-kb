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
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable

from webapp import db, tracer

# ---------------------------------------------------------------- 能力模型
#
# 角色只回答「这个人是谁」，能力回答「这个人能做什么」。工具**只声明能力、不声明角色**：
# 「质检员能建单、不能重解析」这类诉求用 role 表达不出来，因为两者都是 user。
CAP_KB_READ = "kb:read"
CAP_TICKET_READ = "ticket:read"
CAP_TICKET_WRITE = "ticket:write"
CAP_KB_REPARSE = "kb:reparse"
CAP_TOOL_ADMIN = "tool:admin"
# 执行用户/模型给的代码。单独一个能力位而不是塞进 admin，
# 是因为「能管工具」和「能在沙盒里跑代码」是两个不同风险面：
# 前者改配置，后者是任意代码执行——哪怕有隔离，也该能单独关掉。
CAP_CODE_EXEC = "code:exec"

ALL_CAPABILITIES = frozenset({CAP_KB_READ, CAP_TICKET_READ, CAP_TICKET_WRITE,
                              CAP_KB_REPARSE, CAP_TOOL_ADMIN, CAP_CODE_EXEC})

# 与 `webapp/deps.py` 的 user / admin 口径一致。viewer / ops 是为能力模型预留的——
# 当前 users 表里不会出现这两个角色，但映射先写全，将来加角色不用回头改工具声明。
ROLE_CAPABILITIES: dict[str, frozenset[str]] = {
    "viewer": frozenset({CAP_KB_READ}),
    "user": frozenset({CAP_KB_READ, CAP_TICKET_READ, CAP_TICKET_WRITE}),
    "ops": frozenset({CAP_KB_READ, CAP_TICKET_READ, CAP_KB_REPARSE}),
    "admin": ALL_CAPABILITIES,
}

# 兼容位：老断言与老客户端仍读 role。**它不再参与鉴权**，只在 describe() 里对外展示。
ROLE_LEVEL: dict[str, int] = {"user": 1, "admin": 2}

# ---------------------------------------------------------------- 副作用分级
#
# 从 bool 拆成四级，因为「会不会改数据」这个二元判断不足以决定重试与审批策略：
#   none        纯读，可缓存、可重试、可并发
#   write       同步写库，必须幂等键，重试可能写两遍
#   async       只落请求单，真正的副作用由后台消费，天然带缓冲
#   destructive 不可逆（删数据 / 对外发消息），必须审批
SIDE_EFFECT_NONE = "none"
SIDE_EFFECT_WRITE = "write"
SIDE_EFFECT_ASYNC = "async"
SIDE_EFFECT_DESTRUCTIVE = "destructive"
SIDE_EFFECTS = (SIDE_EFFECT_NONE, SIDE_EFFECT_WRITE, SIDE_EFFECT_ASYNC, SIDE_EFFECT_DESTRUCTIVE)

# 默认需要人工确认的级别。async 不拦：它只写请求单，人已经在发起时做过一次决定。
APPROVAL_REQUIRED_LEVELS = frozenset({SIDE_EFFECT_WRITE, SIDE_EFFECT_DESTRUCTIVE})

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
    """一个工具的完整声明。

    必填：`name` / `description` / `input_schema` / `timeout_s` / `handler`。
    鉴权看 `required_capability`（能力集合），不看角色——角色到能力的映射在
    `ROLE_CAPABILITIES`，新增角色不用回来改工具。

    `side_effect` 四级见上方常量；`requires_approval=None` 表示按级别自动决定
    （write / destructive 要审批，none / async 不要）。
    """

    name: str
    description: str
    input_schema: dict
    timeout_s: float
    handler: Callable[[dict, dict], Any]
    required_capability: frozenset[str] = frozenset({CAP_KB_READ})
    side_effect: str = SIDE_EFFECT_NONE
    requires_approval: bool | None = None
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # 兼容老写法 `side_effect=True`：True 当 write，False 当 none。
        lvl = self.side_effect
        if isinstance(lvl, bool):
            lvl = SIDE_EFFECT_WRITE if lvl else SIDE_EFFECT_NONE
            object.__setattr__(self, "side_effect", lvl)
        if self.requires_approval is None:
            object.__setattr__(self, "requires_approval", lvl in APPROVAL_REQUIRED_LEVELS)

    @property
    def required_role(self) -> str:
        """粗粒度展示位：老客户端只认 role。**鉴权一律用 required_capability**。"""
        return "admin" if CAP_TOOL_ADMIN in self.required_capability else "user"

    @property
    def mutating(self) -> bool:
        """会不会改数据。审计表的 bool 列、重试策略都看这个。"""
        return self.side_effect != SIDE_EFFECT_NONE


@dataclass
class ToolResult:
    ok: bool
    tool: str
    data: Any = None
    error_type: str | None = None
    error_message: str | None = None
    duration_ms: int = 0
    audit_ok: bool = True
    side_effect: str = SIDE_EFFECT_NONE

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
    """注册一个工具。重复名 / 未知能力 / 非法副作用级别都在导入期直接失败。"""
    if spec.name in REGISTRY:
        raise ValueError(f"工具重复注册: {spec.name}")
    if not spec.required_capability:
        raise ValueError(f"{spec.name} 必须声明至少一个 required_capability")
    unknown = set(spec.required_capability) - ALL_CAPABILITIES
    if unknown:
        raise ValueError(f"{spec.name} 声明了未知能力 {sorted(unknown)}，"
                         f"可用：{sorted(ALL_CAPABILITIES)}")
    if spec.side_effect not in SIDE_EFFECTS:
        raise ValueError(f"{spec.name} 的 side_effect={spec.side_effect!r} 不合法，"
                         f"只支持 {list(SIDE_EFFECTS)}")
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


# ---------------------------------------------------------------- 能力计算

def client_scope(client_id: str | None) -> frozenset[str]:
    """MCP 客户端级别的能力上限。

    用环境变量而不是建表：客户端名单是部署期配置，改一次要重启 MCP 服务，
    不值得为它加一张会漂移的表。`MCP_READONLY_CLIENTS=cursor,claude-desktop`
    表示这些客户端即便拿着 admin token 也只能读。
    """
    raw = os.environ.get("MCP_READONLY_CLIENTS", "")
    names = {c.strip().lower() for c in raw.split(",") if c.strip()}
    if client_id and client_id.strip().lower() in names:
        return frozenset({CAP_KB_READ, CAP_TICKET_READ})
    return ALL_CAPABILITIES


def capabilities_for(user: dict | None,
                     client_id: str | None = None) -> frozenset[str]:
    """这个人 + 这个客户端，最终能做什么。两个集合**取交集**，不会越并越大。"""
    role = str((user or {}).get("role") or "user")
    caps = set(ROLE_CAPABILITIES.get(role) or ROLE_CAPABILITIES["user"])
    if client_id:
        caps &= client_scope(client_id)
    return frozenset(caps)


def can(spec: ToolSpec, user: dict | None, client_id: str | None = None) -> bool:
    return set(spec.required_capability) <= capabilities_for(user, client_id)


def list_specs(user: dict | None = None,
               client_id: str | None = None) -> list[ToolSpec]:
    """按身份过滤后的工具清单。

    **过滤要发生在列表这一步**，而不是「先全给、调用时再拒」：暴露用不了的工具
    等于告诉对方系统里存在哪些高危操作，还会把一次越权尝试变成一轮白烧的 token
    加一条噪声审计。`user=None` 且无 client 时返回全量，仅供内部/测试使用。
    """
    if user is None and not client_id:
        return all_specs()
    return [s for s in all_specs() if can(s, user, client_id)]


def describe(user: dict | None = None, client_id: str | None = None) -> list[dict]:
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
                "requiredCapability": sorted(s.required_capability),
                # 兼容位：只认 role 的老客户端读它；新客户端请用 requiredCapability
                "requiredRole": s.required_role,
                "sideEffect": s.side_effect,
                "requiresApproval": s.requires_approval,
                "timeoutS": s.timeout_s,
                "tags": list(s.tags),
            },
        }
        for s in list_specs(user, client_id)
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
                    # 表里是 bool 列：四级信息可以从注册表按工具名反查，
                    # 不必为它加一列会漂移的冗余字段。
                    bool(spec.mutating) if spec else False,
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
        side_effect=spec.side_effect if spec else SIDE_EFFECT_NONE,
    )
    result.audit_ok = _audit(spec, tool, user, result, args if args is not None else {})
    return result


def execute(name: str, arguments: Any, user: dict, *,
            client_id: str | None = None,
            approval: str | None = None) -> ToolResult:
    """执行一个工具，并把这次调用挂进当前 trace。

    span 名带工具名（`tool.create_ticket`），不用统一的 `tool.execute`：
    按工具聚合耗时、看失败率时不用再拆 metadata。
    **只记参数键名不记值**——工单正文与查询词都可能带用户内容，
    与 `LANGFUSE_PAYLOADS=0` 的口径一致。

    `client_id` 来自 MCP 的 `X-MCP-Client` 头，参与能力取交集（per-client scope）。
    `approval` 是人工确认凭证：`requires_approval` 的工具没有它直接拒，
    这次拒绝也会落 `tool_calls`（`error_type=needs_approval`），
    运维能看到「有多少写操作被拦下来」。
    """
    keys = sorted(arguments.keys()) if isinstance(arguments, dict) else []
    with tracer.span(f"tool.{name}", as_type="tool",
                     input={"tool": name, "arg_keys": keys},
                     metadata={"role": str(user.get("role") or "user"),
                               "client": client_id or ""}) as obs:
        result = _execute(name, arguments, user,
                          client_id=client_id, approval=approval)
        try:                                  # 埋点失败不能拖垮工具调用
            obs.update(output={"ok": result.ok, "duration_ms": result.duration_ms,
                               "error_type": result.error_type})
            if not result.ok:
                obs.update(level="WARNING", status_message=result.error_message or "")
        except Exception:                     # noqa: BLE001
            pass
    return result


def _execute(name: str, arguments: Any, user: dict, *,
             client_id: str | None = None,
             approval: str | None = None) -> ToolResult:
    """执行一个工具：能力 → 审批 → 参数 → 超时 → 审计。

    顺序是有意的：**先判权限再校验参数**。参数错误信息会暴露「这个工具要什么」，
    对无权调用者不该给这层信息。审批排在参数校验之前同理——先问「你能不能做」，
    再问「你这次参数对不对」。
    """
    t0 = time.perf_counter()
    spec = REGISTRY.get(name)
    if spec is None:
        return _finish(None, name, user, t0,
                       ToolError("unknown_tool", f"未知工具: {name}"), args=arguments)

    caps = capabilities_for(user, client_id)
    if not set(spec.required_capability) <= caps:
        missing = sorted(set(spec.required_capability) - caps)
        who = f"{user.get('role') or 'user'}"
        if client_id:
            who = f"{who}@{client_id}"
        return _finish(spec, name, user, t0,
                       ToolError("permission_denied",
                                 f"{name} 需要能力 {sorted(spec.required_capability)}，"
                                 f"{who} 缺少 {missing}"),
                       args=arguments)

    if spec.requires_approval and not approval:
        return _finish(spec, name, user, t0,
                       ToolError("needs_approval",
                                 f"{name} 是 {spec.side_effect} 级操作，"
                                 f"需人工确认后带 approval 重试"),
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
