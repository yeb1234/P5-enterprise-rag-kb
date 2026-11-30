"""可观测埋点层：Langfuse 自托管，数据不出厂。

为什么从 LangSmith 换成 Langfuse（本地 Docker）：
- LangSmith 是 SaaS，trace 里天然带检索片段、问题原文、模型输出。企业知识库把这些
  发到第三方机房，等于数据出厂，和项目「私有语料不出厂」的前提冲突。
- Langfuse 自托管把这套东西关在本机（PG + ClickHouse + MinIO），代价是要自己管组件，
  换来的是一条 trace 都不出网。

设计要点：
1. **没配 key 时完全无副作用**：单测、离线演示、评测脚本都不该因为多一个装饰器而变慢或报错；
2. **默认不记正文**：`payloads_enabled()` 为假时只记数量、文档名、分数、耗时。
   即使自托管，也没必要把整篇文档塞进 ClickHouse；
3. **父子关系靠 contextvar**：`span()` 里的 `@traced` 调用自动成为子 observation，
   不需要手动传 parent；
4. **流式流程用 `span()` 手动包**：SSE 的 observation 跨整个生成过程，
   装饰器管不到「客户端断线提前 break」；
5. **token 与成本走 Langfuse 的专用字段**：`usage_details` / `cost_details`。
   塞进 `output` 只能在 JSON 里看到，UI 的 token 列、成本列、按模型聚合全是空。
   成本怎么算（峰谷分时、缓存命中单价）在 `pricing.py`，这里只负责上报。
"""
from __future__ import annotations

import functools
import inspect
import os
from contextlib import nullcontext
from typing import Any


def enabled() -> bool:
    """有 host + 双 key，且没有被显式关掉。"""
    host = os.environ.get("LANGFUSE_HOST") or os.environ.get("LANGFUSE_BASE_URL")
    pub = os.environ.get("LANGFUSE_PUBLIC_KEY")
    sec = os.environ.get("LANGFUSE_SECRET_KEY")
    off = os.environ.get("LANGFUSE_TRACING", "").strip().lower()
    return bool(host and pub and sec) and off not in ("0", "false", "off", "no")


def payloads_enabled() -> bool:
    """是否记录正文（问题原文、检索片段、模型输出）。

    默认关：ClickHouse 里只留计数与标识，正文要看时显式设 `LANGFUSE_PAYLOADS=1`。
    """
    return os.environ.get("LANGFUSE_PAYLOADS", "").strip().lower() in ("1", "true", "yes", "on")


def brief(text: Any, limit: int = 160) -> str:
    """把长文本压成可安全落库的摘要。"""
    s = str(text or "").replace("\n", " ")
    if payloads_enabled():
        return s
    return s[:limit] + ("…" if len(s) > limit else "")


class _NullObs:
    """空 observation：`.update()` / `.id` 都可调用，调用方不必到处判空。"""

    id = ""

    def update(self, *a: Any, **kw: Any) -> None:
        return None

    def end(self, *a: Any, **kw: Any) -> None:
        return None


def current_trace_id() -> str | None:
    """当前上下文里的 trace_id；不在 trace 里或没启用时返回 None。

    用于把后台任务（线程池 / 队列）挂回触发它的那次请求：
    线程不继承 contextvar，必须显式把 trace_id 传下去。
    """
    if not enabled():
        return None
    try:
        from langfuse import get_client
        return get_client().get_current_trace_id()
    except Exception:              # noqa: BLE001
        return None


def span(name: str, as_type: str = "span", *, input: Any = None,
         metadata: dict | None = None, model: str | None = None,
         usage: dict | None = None, cost: dict | None = None,
         trace_id: str | None = None):
    """手动 span，用于包装流式生成等跨 yield 的流程。

        with tracer.span("chat.stream", "chain", input={...}) as obs:
            ...
            obs.update(output={...})

    `trace_id` 用于跨线程续接：后台任务拿不到父 span 的 contextvar，
    传 trace_id 让新 span 落进同一条 trace，而不是另起一条。
    """
    if not enabled():
        return nullcontext(_NullObs())
    try:
        from langfuse import get_client
        ctx = {"trace_id": trace_id} if trace_id else None
        return get_client().start_as_current_observation(
            name=name, as_type=as_type, input=input, metadata=metadata,
            model=model, usage_details=usage, cost_details=cost, trace_context=ctx)
    except Exception:              # noqa: BLE001 - 埋点不能拖垮业务
        return nullcontext(_NullObs())


def traced(as_type: str, name: str, *, inputs=None, outputs=None, model=None,
           trace_id=None):
    """函数级埋点。未启用时返回原函数，零开销。

    `inputs` / `outputs` 是**裁剪函数**：只把可外发的字段算出来再交给 Langfuse。
    不传则记空字典（默认保守，宁可少记也不误记原文）。
    `model` 可传字符串或「从入参算模型名」的函数——generation 类型不带 model，
    Langfuse 的模型维度统计就退化成一个 Other。
    `trace_id` 同理可传函数：后台任务用它把 span 挂回触发方的 trace。
    """
    def deco(fn):
        if not enabled():
            return fn
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def awrapper(*a, **kw):
                data = inputs(*a, **kw) if inputs else {}
                mdl = model(*a, **kw) if callable(model) else model
                tid = trace_id(*a, **kw) if callable(trace_id) else trace_id
                with span(name, as_type, input=data, model=mdl, trace_id=tid) as obs:
                    result = await fn(*a, **kw)
                    if outputs:
                        try:
                            obs.update(output=outputs(result))
                        except Exception:      # noqa: BLE001
                            pass
                    return result
            return awrapper

        @functools.wraps(fn)
        def wrapper(*a, **kw):
            data = inputs(*a, **kw) if inputs else {}
            mdl = model(*a, **kw) if callable(model) else model
            tid = trace_id(*a, **kw) if callable(trace_id) else trace_id
            with span(name, as_type, input=data, model=mdl, trace_id=tid) as obs:
                result = fn(*a, **kw)
                if outputs:
                    try:
                        obs.update(output=outputs(result))
                    except Exception:          # noqa: BLE001
                        pass
                return result
        return wrapper
    return deco


def _eval(fn, n, a, kw):
    """求值 usage/cost 取值函数；任何异常都退化成「不报」，埋点不许影响业务。"""
    if fn is None:
        return None
    if not callable(fn):
        return fn
    try:
        return fn(n, a, kw)
    except Exception:              # noqa: BLE001
        return None


def traced_gen(as_type: str, name: str, *, inputs=None, outputs=None, model=None,
               usage=None, cost=None):
    """生成器专用埋点：进入即开、迭代结束/被 close 时收尾。

    为什么不用 `traced`：普通装饰器会在函数**返回生成器对象**时就退出 with 块，
    observation 的耗时为 0、输出为空；而 SSE 的真实耗时在迭代过程里。
    `finally` 同时覆盖「正常迭代完」与「客户端断线导致 generator.close()」。

    `usage` / `cost` 是 `(已产出条数, args, kwargs) -> dict` 的取值函数。
    流式调用的 token 数在迭代过程中才陆续写进 `state`，所以只能在收尾时求值，
    不能在进门时算。
    """
    def deco(fn):
        if not enabled():
            return fn

        @functools.wraps(fn)
        def wrapper(*a, **kw):
            mdl = model(*a, **kw) if callable(model) else model
            obs = begin(name, as_type, inputs(*a, **kw) if inputs else {}, model=mdl)
            n = 0
            try:
                for item in fn(*a, **kw):
                    n += 1
                    yield item
            finally:
                # 先算 usage/cost 再算 outputs：cost 会回写进 state，
                # 反过来会导致 output 里永远是上一次的值（首次为空）。
                u = _eval(usage, n, a, kw)
                c = _eval(cost, n, a, kw)
                out = {"items": n}
                if outputs:
                    try:
                        out = outputs(n, a, kw)
                    except Exception:      # noqa: BLE001
                        pass
                end(obs, out, usage=u, cost=c)
        return wrapper
    return deco


def begin(name: str, as_type: str, inputs: dict[str, Any] | None = None,
          model: str | None = None, usage: dict | None = None,
          cost: dict | None = None):
    """非上下文的手动 observation：开头开、finally 结束。

    用于生成器这类「进入与退出不在同一层」的流程；比装饰器好控制收尾时机。
    """
    if not enabled():
        return None
    try:
        from langfuse import get_client
        return get_client().start_observation(name=name, as_type=as_type,
                                              input=inputs or {}, model=model,
                                              usage_details=usage, cost_details=cost)
    except Exception:              # noqa: BLE001
        return None


def end(obs, outputs: dict[str, Any] | None = None, error: Any = None,
        usage: dict | None = None, cost: dict | None = None) -> None:
    if obs is None:
        return None
    try:
        obs.update(output=outputs or {},
                   level="ERROR" if error else "DEFAULT",
                   status_message=str(error)[:500] if error else None,
                   usage_details=usage or None,
                   cost_details=cost or None)
        obs.end()
    except Exception:              # noqa: BLE001
        return None


def update_trace(trace_id: str | None = None, *, name: str | None = None,
                 input: Any = None, output: Any = None,
                 metadata: dict | None = None) -> bool:
    """补 trace 级的 name / input / output（upsert，不新建 trace）。

    为什么不用 SDK：SDK 5.2.0 没有 `update_current_trace`，而 trace 的这三项取自
    OTel 的 **root span**。本项目的 `chat.stream` 在 Starlette 的 async 生成器里
    创建，拿到的 parent 指向一个不会被导出的 span，于是 UI 上永远是
    「Unnamed trace」+ Input/Output 为空——token 和成本都在，就是上下文看不出来。
    这里改用官方 ingestion 协议发一条 `trace-create`（同 id 即 upsert），
    只补字段，不动拓扑。

    失败一律静默：这是装饰性信息，不能因为它让问答收尾卡住或报错。
    """
    if not enabled():
        return False
    tid = trace_id or current_trace_id()
    if not tid:
        return False
    try:
        import base64
        import json as _json
        import urllib.request
        from datetime import datetime, timezone

        host = (os.environ.get("LANGFUSE_HOST") or os.environ.get("LANGFUSE_BASE_URL") or "").rstrip("/")
        pub = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
        sec = os.environ.get("LANGFUSE_SECRET_KEY", "")
        if not (host and pub and sec):
            return False

        body = {
            "batch": [{
                "id": f"trace-upsert-{tid}",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "type": "trace-create",
                "body": {
                    "id": tid,
                    **({"name": name} if name else {}),
                    **({"input": input} if input is not None else {}),
                    **({"output": output} if output is not None else {}),
                    **({"metadata": metadata} if metadata else {}),
                },
            }],
        }
        auth = base64.b64encode(f"{pub}:{sec}".encode()).decode()
        req = urllib.request.Request(
            f"{host}/api/public/ingestion",
            data=_json.dumps(body, ensure_ascii=False).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Basic {auth}"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return 200 <= resp.status < 300
    except Exception:              # noqa: BLE001
        return False


def flush() -> None:
    """进程退出 / 长任务结束时强制上报。批量缓冲不 flush 就会丢样本。"""
    if not enabled():
        return
    try:
        from langfuse import get_client
        get_client().flush()
    except Exception:              # noqa: BLE001
        return None


def init() -> bool:
    """应用启动时探测一次连通性；失败只记日志，不影响主服务。"""
    if not enabled():
        return False
    try:
        from langfuse import get_client
        c = get_client()
        ok = bool(c.auth_check())
        print(f"[tracer] langfuse {'ready' if ok else 'auth_failed'} "
              f"host={os.environ.get('LANGFUSE_HOST')}")
        return ok
    except Exception as exc:       # noqa: BLE001
        print(f"[tracer] langfuse init skipped: {type(exc).__name__}: {exc}")
        return False
