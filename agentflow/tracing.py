"""链路追踪：本地留底 + LangSmith / LangFuse 可插拔上报。

为什么是「本地留底 + 云端可插拔」而不是直接接一家：

1. 这个项目的部署前提是「数据不出厂」。把 trace 默认发到 SaaS 与这个前提冲突，
   所以默认后端必须是本地，云端是**显式开启**的选项；
2. LangSmith 与 LangFuse 都需要凭证，而凭证不该成为「代码能不能跑」的前提。
   适配器写好、`build_trace()` 探测环境变量决定挂不挂，没配就走本地，链路不中断；
3. 三家（本地 / LangSmith / LangFuse）观察的是同一批节点事件，字段口径统一，
   换后端的代价是改一个环境变量，不是改业务代码。

后端选择优先级（AGENTFLOW_TRACE）：
- `local`    （默认）只写本地 JSONL
- `langsmith` 本地留底 + LangChain 自动埋点（读 LANGSMITH_API_KEY / LANGCHAIN_API_KEY）
- `langfuse`  本地留底 + LangFuse CallbackHandler（读 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY）
- `off`       两者都不写（压测或单测用，避免落盘噪声）
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

# 默认落在项目内的 .data 目录（已被 .gitignore 覆盖），不污染仓库
_DEFAULT_DIR = Path(__file__).resolve().parent.parent / ".data" / "agentflow" / "traces"

_LOCK = threading.Lock()
_RECENT: list[dict] = []       # 进程内最近若干条，供 /ops 类接口直接读
_RECENT_MAX = 200


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


@dataclass
class Span:
    """一个节点的追踪片段。用 with 语句包住节点主体。"""

    trace_id: str
    name: str
    attrs: dict[str, Any]
    started: float = field(default_factory=time.perf_counter)
    ended: float | None = None
    error: str | None = None

    def finish(self, **extra: Any) -> dict:
        self.ended = time.perf_counter()
        elapsed_ms = round((self.ended - self.started) * 1000, 2)
        record = {
            "trace_id": self.trace_id,
            "span": self.name,
            "ts": _now_iso(),
            "elapsed_ms": elapsed_ms,
            "error": self.error,
            **self.attrs,
            **extra,
        }
        return record


class Tracer:
    """一次流程运行的追踪器：管 span 的产生、本地落盘、最近记录缓存。"""

    def __init__(self, *, backend: str, trace_id: str, sink_dir: Path | None,
                 emit_local: bool, tags: dict[str, Any] | None = None) -> None:
        self.backend = backend
        self.trace_id = trace_id
        self.sink_dir = sink_dir
        self.emit_local = emit_local
        self.tags = tags or {}
        self.callbacks: list = []      # 交给 graph.invoke(config={"callbacks": [...]})
        self._file: Path | None = None

    # ---- span ----
    @contextlib.contextmanager
    def span(self, name: str, **attrs: Any) -> Iterator[Span]:
        sp = Span(trace_id=self.trace_id, name=name, attrs=attrs)
        try:
            yield sp
        except Exception as exc:            # noqa: BLE001 - 追踪绝不吞掉或改写业务异常
            sp.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            rec = sp.finish()
            rec["backend"] = self.backend
            self._emit(rec)

    def _emit(self, record: dict) -> None:
        if not self.emit_local:
            return
        with _LOCK:
            _RECENT.append(record)
            if len(_RECENT) > _RECENT_MAX:
                del _RECENT[: len(_RECENT) - _RECENT_MAX]
            try:
                path = self._ensure_file()
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError:
                # 落盘失败不能影响主流程，内存里的 _RECENT 仍可查
                pass

    def _ensure_file(self) -> Path:
        if self._file is not None:
            return self._file
        base = self.sink_dir or _DEFAULT_DIR
        base.mkdir(parents=True, exist_ok=True)
        day = time.strftime("%Y-%m-%d", time.localtime())
        self._file = base / f"agentflow-{day}.jsonl"
        return self._file

    # ---- 收尾 ----
    def summary(self) -> dict:
        return {"trace_id": self.trace_id, "backend": self.backend, **self.tags}


def recent(limit: int = 50) -> list[dict]:
    """读进程内最近的追踪记录（倒序）。给运维面板用，不读磁盘。"""
    with _LOCK:
        return list(reversed(_RECENT[-limit:]))


def _pick_backend() -> str:
    explicit = _env("AGENTFLOW_TRACE").lower()
    if explicit in {"local", "langsmith", "langfuse", "off"}:
        return explicit
    # 未显式指定时按凭证探测，避免「配了 key 却没生效」这种最常见的困惑。
    # **先探 Langfuse 再探 LangSmith**：项目前提是数据不出厂，自托管才是默认；
    # 把 SaaS 放前面会让一台同时配了两套 key 的机器静默把 trace 发上云。
    if _env("LANGFUSE_PUBLIC_KEY") and _env("LANGFUSE_SECRET_KEY"):
        return "langfuse"
    if _env("LANGSMITH_API_KEY") or _env("LANGCHAIN_API_KEY"):
        return "langsmith"
    return "local"


def _langfuse_handler() -> Any | None:
    """Langfuse v3 / v2 的 import 路径不同，这里做兼容；装不上就返回 None。"""
    for mod, attr in (("langfuse.langchain", "CallbackHandler"),
                      ("langfuse.callback", "CallbackHandler")):
        try:
            module = __import__(mod, fromlist=[attr])
            return getattr(module, attr)()
        except Exception:      # noqa: BLE001 - 依赖缺失或凭证错误都不该中断主流程
            continue
    return None


def _enable_langsmith() -> None:
    """LangSmith 走 LangChain 的环境变量埋点，没有 callback 对象。

    langsmith 0.16 起主推 `LANGSMITH_*` 前缀，`LANGCHAIN_*` 是旧名。
    两套都设：只设旧名在新版 SDK 上可能静默不生效，那只会在控制台表现为
    「一条 trace 都不来」，排查成本很高。
    """
    project = _env("LANGSMITH_PROJECT") or _env("LANGCHAIN_PROJECT", "p5f-agentflow")
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    os.environ.setdefault("LANGCHAIN_TRACING_V2", "true")
    os.environ.setdefault("LANGSMITH_PROJECT", project)
    os.environ.setdefault("LANGCHAIN_PROJECT", project)


@dataclass
class TraceBundle:
    tracer: Tracer
    callbacks: list


def build_trace(*, question: str = "", thread_id: str = "",
                override: str | None = None) -> TraceBundle:
    """按环境决定后端，返回追踪器与要传给 LangGraph 的 callbacks。"""
    backend = (override or _pick_backend()).lower()
    trace_id = uuid.uuid4().hex[:16]
    emit_local = backend != "off"
    sink = None if backend == "off" else None      # 留出测试替换点

    tracer = Tracer(
        backend=backend,
        trace_id=trace_id,
        sink_dir=sink,
        emit_local=emit_local,
        tags={"thread_id": thread_id, "question": question[:120]},
    )

    if backend == "langsmith":
        if not (_env("LANGSMITH_API_KEY") or _env("LANGCHAIN_API_KEY")):
            # 没凭证就别开 tracing：LangChain 会静默什么都不发，比不接更误导
            tracer.backend = "local"
            tracer.tags["fallback"] = "langsmith_missing_key"
        else:
            _enable_langsmith()
    elif backend == "langfuse":
        has_key = bool(_env("LANGFUSE_PUBLIC_KEY") and _env("LANGFUSE_SECRET_KEY"))
        if not has_key:
            tracer.backend = "local"
            tracer.tags["fallback"] = "langfuse_missing_key"
        else:
            handler = _langfuse_handler()
            if handler is not None:
                tracer.callbacks.append(handler)
            else:
                # 明确降级而不是假装成功：本地留底仍在，只是没有云端副本
                tracer.backend = "local"
                tracer.tags["fallback"] = "langfuse_unavailable"

    return TraceBundle(tracer=tracer, callbacks=tracer.callbacks)
