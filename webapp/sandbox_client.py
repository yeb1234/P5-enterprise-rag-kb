"""沙盒执行器的客户端：webapp 侧只发 HTTP，不碰 docker。

webapp 容器**没有** docker socket，这是刻意的——挂 socket 等于把宿主 root 交出去。
真正的隔离在 `sandbox/server.py` 那个独立服务里做，这里只负责：

1. 读配置（开关、地址、超时）
2. 发 `POST /run`
3. 把网络错误 / 服务端错误 / 业务错误统一成结构化结果，不往上抛裸异常

失败语义分三层，调用方要能区分：

| 情况 | 返回 | 含义 |
|---|---|---|
| 沙盒开关是 off | `ok=False, error="沙盒未启用"` | 配置问题，不是执行问题 |
| 服务连不上 | `ok=False, error="沙盒服务不可达"` | 运维问题 |
| 代码跑失败 | `ok=False, exit_code≠0` | 业务结果，正常返回给模型看 |
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from webapp import settings


class SandboxUnavailable(RuntimeError):
    """沙盒不可用（未启用 / 服务不可达）。调用方应当直接拒绝，不要降级到本地执行。"""


@dataclass
class SandboxResult:
    ok: bool
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    oom_killed: bool = False
    error: str | None = None
    meta: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok, "exit_code": self.exit_code,
            "stdout": self.stdout, "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out, "oom_killed": self.oom_killed,
            "error": self.error, "meta": self.meta,
        }


def run_python(code: str, *, timeout_s: int | None = None, cfg: dict | None = None) -> SandboxResult:
    cfg = cfg or settings.get_all()
    if cfg.get("sandbox_enabled", "off") != "on":
        raise SandboxUnavailable("沙盒未启用（sandbox_enabled=off）")

    base = (cfg.get("sandbox_url") or "").rstrip("/")
    if not base:
        raise SandboxUnavailable("sandbox_url 未配置")

    to = int(timeout_s or cfg.get("sandbox_timeout_s") or 10)
    payload = json.dumps({"code": code, "timeout_s": to}).encode("utf-8")
    req = urllib.request.Request(
        base + "/run", data=payload,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    # 客户端超时要比服务端硬超时更宽，否则永远看到的是「客户端先放弃」
    client_timeout = max(to + 30, 45)
    try:
        with urllib.request.urlopen(req, timeout=client_timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SandboxUnavailable(f"沙盒服务不可达：{type(e).__name__}: {e}") from e
    except json.JSONDecodeError as e:
        raise SandboxUnavailable(f"沙盒返回非 JSON：{e}") from e

    return SandboxResult(
        ok=bool(data.get("ok")),
        exit_code=int(data.get("exit_code", -1)),
        stdout=data.get("stdout", ""),
        stderr=data.get("stderr", ""),
        duration_ms=int(data.get("duration_ms", 0)),
        timed_out=bool(data.get("timed_out")),
        oom_killed=bool(data.get("oom_killed")),
        error=data.get("error"),
        meta=data.get("meta") or {},
    )
