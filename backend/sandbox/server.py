"""受限代码执行服务：把一段 Python 关进资源受限的容器里跑。

## 为什么单独一个服务

webapp 容器里没有 docker socket，**也不应该有**。挂 socket 等于把宿主 root 交出去，
一旦应用层有任意命令注入，攻击者直接拿到整台机器。

所以隔离做成两级：

    webapp --HTTP--> 本服务（唯一挂 socket 的组件） --docker run--> 一次性容器
                                                                （无网、只读、非 root、限资源）

本服务的攻击面被刻意压到最小：

* 只暴露 `POST /run`，参数只有 `code` / `timeout_s`
* 镜像名、资源上限、命令行参数**全部硬编码**，请求方一个字都改不了
* **不挂任何宿主目录**：代码通过 argv 传给容器内的 `python -c`，容器里没有用户数据落盘
* 容器退出即销毁，不留状态

## 为什么走 `python -c` 而不是挂载文件

本服务自己也在容器里，它 `mkdtemp()` 出来的路径只对它自己可见；
拿这个路径去 `docker run -v` 会被宿主当成宿主路径，容器里就是一个空目录。
要修就得把宿主目录 bind 进来再拼路径，等于多一层路径映射和一份可写挂载。
`-c` 把代码放进 argv：不走 shell、不落盘、没有挂载点，反而更干净。
上限 20KB 远低于 Linux 的 ARG_MAX（通常 2MB）。

## 隔离清单

| 维度 | 手段 | 挡住什么 |
|---|---|---|
| 网络 | `network_mode=none` | 数据外传、打内网、下载 payload |
| 文件系统 | `read_only=True` + tmpfs `/tmp` | 篡改镜像、写宿主 |
| 权限 | `user=65534:65534` + `cap_drop=[ALL]` | root 提权、改系统文件 |
| 提权 | `security_opt=no-new-privileges` | setuid 逃逸 |
| 进程 | `pids_limit=64` | fork bomb |
| 内存 | `mem_limit` + `memswap_limit` 同值 | OOM 拖垮宿主、吃 swap |
| CPU | `nano_cpus=0.5e9` | 单任务吃满整机 |
| 时间 | 外层硬超时 + `container.kill()` | 死循环 |

## 边界

- **共享内核**：这是容器不是 microVM，内核 0day 能穿透。要更强隔离得换 gVisor / Firecracker。
- **socket 即信任**：本服务挂了 docker.sock，它自己有漏洞就等于宿主沦陷。所以它必须
  独立部署、代码保持极小、不引入第三方中间件。
- **无鉴权**：只绑 127.0.0.1 与容器网络；跨机使用必须先加 token。
- **argv 可见**：代码以参数形式存在于容器进程的 argv 里，同机 root 可见。
  本场景不传密钥，可接受。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field

import docker
from fastapi import FastAPI
from pydantic import BaseModel

# 全部硬编码：请求方改不了镜像、改不了资源、改不了命令行
IMAGE = "docker.m.daocloud.io/library/python:3.12-slim"
MEMORY = "256m"
NANO_CPUS = 500_000_000  # 0.5 CPU
PIDS_LIMIT = 64
MAX_CODE_BYTES = 20_000
MAX_OUTPUT_CHARS = 32_000
HARD_TIMEOUT_CEILING = 30

app = FastAPI(title="kb-sandbox", version="1")

_client: docker.DockerClient | None = None


def _client_or_raise() -> docker.DockerClient:
    global _client
    if _client is None:
        _client = docker.from_env()
    return _client


class RunRequest(BaseModel):
    code: str
    timeout_s: int = 10


@dataclass
class RunResult:
    ok: bool
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    oom_killed: bool = False
    error: str | None = None
    meta: dict = field(default_factory=dict)


def _clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n... [截断，原长 {len(text)} 字符]"


def _text(raw: bytes | str | None) -> str:
    if raw is None:
        return ""
    return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw


@app.post("/run")
def run(req: RunRequest) -> dict:
    code = req.code or ""
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        return asdict(RunResult(ok=False, error=f"代码超过 {MAX_CODE_BYTES} 字节上限"))
    if not code.strip():
        return asdict(RunResult(ok=False, error="代码为空"))

    timeout_s = max(1, min(int(req.timeout_s), HARD_TIMEOUT_CEILING))
    name = "kbsbx-" + uuid.uuid4().hex[:12]
    container = None
    t0 = time.time()
    try:
        try:
            container = _client_or_raise().containers.run(
                IMAGE,
                ["python", "-I", "-c", code],
                name=name,
                detach=True,
                # 网络：完全断开
                network_mode="none",
                # 文件系统：根只读，/tmp 用 tmpfs 且不可执行
                read_only=True,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=64m"},
                # 权限：nobody，丢弃全部 capability，禁止提权
                user="65534:65534",
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                # 资源：进程数 / 内存 / CPU
                pids_limit=PIDS_LIMIT,
                mem_limit=MEMORY,
                memswap_limit=MEMORY,
                nano_cpus=NANO_CPUS,
            )
        except Exception as exc:  # noqa: BLE001 — 启动失败要让调用方看到原因
            return asdict(RunResult(
                ok=False,
                error=f"启动容器失败：{str(exc)[:400]}",
                duration_ms=int((time.time() - t0) * 1000),
            ))

        timed_out = False
        exit_code = -1
        try:
            wait_res = container.wait(timeout=timeout_s)
            exit_code = int(wait_res.get("StatusCode", -1))
        except Exception:  # noqa: BLE001 — SDK 超时抛 requests 异常，一并当超时处理
            timed_out = True
            try:
                container.kill()
            except Exception:  # noqa: BLE001 — 已经退出就无所谓
                pass

        # 状态要在 remove 之前读，删了就没了
        try:
            container.reload()
            state = (container.attrs or {}).get("State") or {}
            oom = bool(state.get("OOMKilled"))
            if exit_code < 0:
                exit_code = int(state.get("ExitCode", -1))
        except Exception:  # noqa: BLE001
            oom = False

        stdout = _text(container.logs(stdout=True, stderr=False))
        stderr = _text(container.logs(stdout=False, stderr=True))
        elapsed = int((time.time() - t0) * 1000)

        return asdict(RunResult(
            ok=(exit_code == 0 and not timed_out and not oom),
            exit_code=exit_code,
            stdout=_clip(stdout),
            stderr=_clip(stderr),
            duration_ms=max(elapsed, 0),
            timed_out=timed_out,
            oom_killed=oom,
            error=("执行超时，容器已强杀" if timed_out
                   else "内存超限被内核杀死" if oom else None),
            meta={"timeout_s": timeout_s, "image": IMAGE, "memory": MEMORY,
                  "cpus": NANO_CPUS / 1e9, "pids_limit": PIDS_LIMIT},
        ))
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except Exception:  # noqa: BLE001 — 清理失败不该盖住真正的执行结果
                pass


@app.get("/health")
def health() -> dict:
    try:
        version = _client_or_raise().version().get("Version")
        return {"ok": True, "docker": version}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "docker": None, "error": str(exc)[:200]}
