"""本机 rerank 中继（开发兜底，不参与业务逻辑）。

为什么需要它：
    这台机器上 Docker Desktop 给容器设了透明 HTTP 代理（`docker info` 里
    HttpProxy=http.docker.internal:3128），当 Windows 系统代理指向的端口没在监听时，
    容器里**所有 HTTPS** 都会在 TLS 握手阶段被掐断（实测 2026-12-13：
    连 www.baidu.com 都报 SSL: UNEXPECTED_EOF_WHILE_READING），
    而宿主机与 WSL 直连硅基流动都正常。

    重排按需求固定走硅基流动，所以在本机起一个纯标准库的中继：
    容器 → http://host.docker.internal:18080/v1/rerank → 本脚本 → https://api.siliconflow.cn/v1/rerank。
    容器到宿主网关是明文 HTTP，不会被那个代理拦。

用法（宿主机，后台常驻）：
    $env:RERANK_API_KEY = "<硅基流动 key>"
    python backend/webapp/scripts_rerank_relay.py --port 18080

然后把「模型设置 → 重排 → Base URL」改成 http://host.docker.internal:18080/v1 。
生产部署不需要它：容器能直连外网时，Base URL 直接填 https://api.siliconflow.cn/v1。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UPSTREAM = os.environ.get("RERANK_UPSTREAM", "https://api.siliconflow.cn/v1")
KEY = os.environ.get("RERANK_API_KEY", "")
# 可选路径口令：设置了就必须走 /t/<token>/v1/...，避免同网段随手调用
TOKEN = os.environ.get("RELAY_TOKEN", "")


class Relay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _json(self, code: int, payload: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _strip_token(self) -> str | None:
        path = self.path
        if not TOKEN:
            return path
        prefix = f"/t/{TOKEN}"
        if not path.startswith(prefix + "/"):
            return None
        return path[len(prefix):]

    def do_GET(self) -> None:  # noqa: N802
        path = self._strip_token()
        if path is not None and path.rstrip("/") in ("/health", "/healthz"):
            self._json(200, b'{"ok":true}')
        else:
            self._json(404, b'{"error":"not found"}')

    def do_POST(self) -> None:  # noqa: N802
        path = self._strip_token()
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        # 只放行 /v1/... 路径，避免被当成任意外发代理
        if path is None or not path.startswith("/v1/"):
            self._json(404, b'{"error":"only /v1/* is relayed"}')
            return
        if not KEY:
            self._json(500, b'{"error":"RERANK_API_KEY not set on relay host"}')
            return
        req = urllib.request.Request(
            UPSTREAM.rstrip("/") + path[len("/v1"):],
            data=body,
            headers={
                "Authorization": "Bearer " + KEY,
                "Content-Type": self.headers.get("Content-Type") or "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                self._json(r.status, r.read())
        except urllib.error.HTTPError as e:
            self._json(e.code, e.read()[:2000])
        except Exception as e:  # noqa: BLE001
            self._json(502, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode())

    def log_message(self, fmt: str, *args) -> None:  # 静音逐请求日志，只留启动信息
        return


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("RERANK_RELAY_PORT", "18080")))
    # Windows 上不能绑 192.168.65.254（那是 Docker VM 里的网关地址，宿主没有这个接口），
    # 只能绑 0.0.0.0。为了不对局域网裸奔，用 RELAY_TOKEN 做路径前缀口令：
    # 容器侧 Base URL 填 http://host.docker.internal:18080/t/<token>/v1 。
    ap.add_argument("--host", default=os.environ.get("RERANK_RELAY_HOST", "0.0.0.0"))
    args = ap.parse_args()
    if not KEY:
        print("[relay] 警告：RERANK_API_KEY 为空，请求会返回 500", file=sys.stderr)
    print(f"[relay] {args.host}:{args.port} -> {UPSTREAM}  (key {'set' if KEY else 'MISSING'})")
    ThreadingHTTPServer((args.host, args.port), Relay).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
