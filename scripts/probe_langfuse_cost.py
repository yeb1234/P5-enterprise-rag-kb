r"""验证一次问答在 Langfuse v4 上的 token / 成本 / trace 抬头是否真的落到专用字段。

为什么需要这个脚本：这几项坏掉全是**静默的**——问答照常出字、trace 照常有，
只是 UI 上 token 列空、成本恒 0、列表里全是「Unnamed」。只有去 API 里读
`usageDetails` / `costDetails` / `traceName` 才能确认，看截图不算数。

v3 → v4 的接口差异（这个脚本因此重写过）：
- `/api/public/traces` 与 `/api/public/observations` 在 v4 已下线，只留
  `/api/public/v2/observations`；v2 没有 get-by-id，靠 `traceId` 过滤。
- v2 默认只返回 `core,basic` 两组字段，usage / io / model / trace 抬头
  必须显式用 `fields=` 点名，否则表现为「字段不存在」而不是 null。
- v2 的 input/output 是**原始字符串**，要自己 json.loads。

用法（webapp 在跑、Langfuse 在跑）：
    $env:WEBAPP_BASE='http://127.0.0.1:8799'
    $env:LANGFUSE_PUBLIC_KEY='pk-lf-...'
    $env:LANGFUSE_SECRET_KEY='sk-lf-...'
    .\.venv\Scripts\python.exe scripts\probe_langfuse_cost.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = os.environ.get("WEBAPP_BASE", "http://127.0.0.1:12305").rstrip("/")
LF = os.environ.get("LANGFUSE_HOST", "http://127.0.0.1:1275").rstrip("/")
PK = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
SK = os.environ.get("LANGFUSE_SECRET_KEY", "")
QUESTION = os.environ.get("PROBE_QUESTION", "散热温升怎么算")
FIELDS = "core,basic,usage,io,model,metrics,trace_context"


def _http(url: str, body: dict | None = None, token: str | None = None,
          headers: dict | None = None) -> bytes:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def _lf(path: str) -> dict:
    auth = "Basic " + __import__("base64").b64encode(f"{PK}:{SK}".encode()).decode()
    return json.loads(_http(f"{LF}{path}", headers={"Authorization": auth}))


def _ask(token: str) -> dict | None:
    req = urllib.request.Request(f"{BASE}/api/chat/stream",
                                 data=json.dumps({"question": QUESTION}).encode(),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "text/event-stream")

    done = None
    current = None
    with urllib.request.urlopen(req, timeout=180) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("event:"):
                current = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            try:
                payload = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            # SSE 的事件名在 `event:` 行，data 里没有 type 字段——只看 data 会永远收不到 done
            if current == "done":
                done = payload
    return done


def main() -> int:
    login = json.loads(_http(f"{BASE}/api/auth/login",
                             {"username": "admin", "password": "admin123"}))
    token = login.get("access_token")
    if not token:
        print("登录失败：", login)
        return 1

    done = _ask(token)
    if not done:
        print("没收到 done 事件")
        return 1

    print("=== done 事件 ===")
    print("usage      :", json.dumps(done.get("usage"), ensure_ascii=False))
    print("cost       :", json.dumps(done.get("cost"), ensure_ascii=False))
    print("degraded   :", done.get("degraded"), done.get("degrade_reason"))
    print("retrieved  :", done.get("retrieved"))

    # 批量上报有缓冲，等它落库
    time.sleep(8)

    rows = _lf(f"/api/public/v2/observations?limit=50&fields={FIELDS}"
               "&type=GENERATION").get("data", [])
    rows = sorted(rows, key=lambda o: o.get("startTime") or "", reverse=True)
    if not rows:
        print("Langfuse 里没有 generation")
        return 1

    top = rows[0]
    print("\n=== 最新一条 generation（v2 observations）===")
    for key in ("name", "model", "usageDetails", "costDetails",
                "totalCost", "latency", "traceName"):
        print(f"{key:16}: {json.dumps(top.get(key), ensure_ascii=False)}")

    ok_usage = bool(top.get("usageDetails"))
    ok_cost = bool(top.get("costDetails")) or bool(top.get("totalCost"))

    trace_id = top.get("traceId")
    ok_name = ok_io = False
    if trace_id:
        # v2 没有 trace 对象：按 traceId 拉全部 observation，取逻辑根
        siblings = _lf("/api/public/v2/observations?limit=100"
                       f"&fields={FIELDS}&traceId={urllib.parse.quote(trace_id)}"
                       ).get("data", [])
        roots = [o for o in siblings if o.get("isRootObservation")]
        root = roots[0] if roots else None
        print(f"\n=== trace {trace_id} ===")
        print("observations :", ", ".join(o.get("name", "") for o in siblings))
        if root:
            raw_in = root.get("input") or ""
            raw_out = root.get("output") or ""
            print("root.name    :", root.get("name"))
            print("root.input   :", raw_in[:200])
            print("root.output  :", raw_out[:240])
            ok_name = bool(root.get("traceName") or root.get("name"))
            ok_io = bool(raw_in.strip()) and bool(raw_out.strip())
        else:
            print("（没有逻辑根：root span 没导出或被过滤了）")

    print("\n结论：usage_details", "OK" if ok_usage else "缺失",
          "| cost", "OK" if ok_cost else "缺失",
          "| trace 名", "OK" if ok_name else "缺失",
          "| trace IO", "OK" if ok_io else "缺失")
    return 0 if (ok_usage and ok_cost and ok_name and ok_io) else 2


if __name__ == "__main__":
    sys.exit(main())
