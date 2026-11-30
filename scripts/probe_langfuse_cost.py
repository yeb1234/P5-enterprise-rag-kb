r"""验证一次问答在 Langfuse 上的 token 与成本是否真的落到了专用字段。

为什么需要这个脚本：这两项坏掉是**静默的**——问答照常出字、trace 照常有，
只是 UI 上 token 列空、成本显示 0。只有去 API 里读 `usageDetails` / `costDetails`
才能确认，看截图不算数。

用法（服务在跑、Langfuse 在跑）：
    $env:WEBAPP_BASE='http://127.0.0.1:8799'
    .\.venv\Scripts\python.exe scripts\probe_langfuse_cost.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

BASE = os.environ.get("WEBAPP_BASE", "http://127.0.0.1:8765").rstrip("/")
LF = os.environ.get("LANGFUSE_HOST", "http://127.0.0.1:1275").rstrip("/")
PK = os.environ.get("LANGFUSE_PUBLIC_KEY", "")
SK = os.environ.get("LANGFUSE_SECRET_KEY", "")
QUESTION = os.environ.get("PROBE_QUESTION", "散热温升怎么算")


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


def main() -> int:
    login = json.loads(_http(f"{BASE}/api/auth/login",
                             {"username": "admin", "password": "admin123"}))
    token = login.get("access_token")
    if not token:
        print("登录失败：", login)
        return 1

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

    auth = "Basic " + __import__("base64").b64encode(f"{PK}:{SK}".encode()).decode()
    obs = json.loads(_http(f"{LF}/api/public/observations?limit=8&type=GENERATION",
                           headers={"Authorization": auth}))
    rows = sorted(obs.get("data", []), key=lambda o: o.get("startTime") or "", reverse=True)
    if not rows:
        print("Langfuse 里没有 generation")
        return 1

    top = rows[0]
    print("\n=== Langfuse 上最新一条 generation ===")
    for key in ("name", "model", "usageDetails", "costDetails",
                "calculatedTotalCost", "totalCost", "inputUsage", "outputUsage"):
        print(f"{key:20}: {json.dumps(top.get(key), ensure_ascii=False)}")

    ok_usage = bool(top.get("usageDetails"))
    ok_cost = bool(top.get("costDetails")) or bool(top.get("calculatedTotalCost"))

    trace_id = top.get("traceId")
    if trace_id:
        tr = json.loads(_http(f"{LF}/api/public/traces/{trace_id}",
                              headers={"Authorization": auth}))
        print("\n=== trace 抬头 ===")
        for key in ("name", "input", "output", "metadata", "totalCost"):
            print(f"{key:12}: {json.dumps(tr.get(key), ensure_ascii=False)}")
        ok_name = bool(tr.get("name"))
        ok_io = bool(tr.get("input")) and bool(tr.get("output"))
    else:
        ok_name = ok_io = False

    print("\n结论：usage_details", "OK" if ok_usage else "缺失",
          "| cost", "OK" if ok_cost else "缺失",
          "| trace 名", "OK" if ok_name else "缺失",
          "| trace IO", "OK" if ok_io else "缺失")
    return 0 if (ok_usage and ok_cost and ok_name and ok_io) else 2


if __name__ == "__main__":
    sys.exit(main())
