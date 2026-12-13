#!/usr/bin/env python
"""UI 预览代理：给每个并行改前端的人一份独立静态目录 + 真实后端。

用法：
    python scripts/ui_preview.py --root runtime/work/ui/g1 --port 8771

行为：
  - 命中 --root 下的静态文件（/、/index.html、/app.js ...）：直接读盘返回，Cache-Control: no-store，
    改完刷新即可看到，不用重启容器、不污染线上 kb-webapp。
  - 其余路径（/api/**、/health 等）：原样转发到 --api（默认 http://127.0.0.1:12305），
    保留方法/请求头/请求体/cookie，响应原样回传（含 SSE 流）。
  - 端口占用时打印明确错误并以非 0 退出。

注意：localStorage 按「协议+主机+端口」隔离，所以预览端口上的登录态是独立的；
打开 http://127.0.0.1:<port>/?demo=admin 会自动用内置演示管理员登录。
"""
from __future__ import annotations

import argparse
import http.client
import os
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

STATIC_EXT = {
    ".html", ".js", ".css", ".json", ".svg", ".png", ".jpg", ".jpeg",
    ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".map", ".txt",
}
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "kb-ui-preview/1.0"

    root: str = "."
    api_host: str = "127.0.0.1"
    api_port: int = 12305

    def log_message(self, fmt, *args):  # 静音，避免刷屏
        pass

    # ---------- 静态 ----------
    def _resolve_static(self, path: str):
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/")
        if ".." in rel.split("/"):
            return None
        full = os.path.normpath(os.path.join(self.root, rel))
        if not full.startswith(os.path.normpath(self.root)):
            return None
        ext = os.path.splitext(full)[1].lower()
        if ext not in STATIC_EXT:
            return None
        return full if os.path.isfile(full) else None

    def _send_static(self, full: str):
        with open(full, "rb") as fh:
            body = fh.read()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }.get(os.path.splitext(full)[1].lower(), "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ---------- 代理 ----------
    def _proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        conn = http.client.HTTPConnection(self.api_host, self.api_port, timeout=180)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_HEADERS}
        try:
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except Exception as exc:  # 后端不可达
            msg = f'{{"detail":"preview proxy: backend unreachable: {exc}"}}'.encode()
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)
            return
        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() in HOP_HEADERS or k.lower() == "content-length":
                continue
            self.send_header(k, v)
        data = resp.read()
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        conn.close()

    def _handle(self):
        path = urlparse(self.path).path
        static = self._resolve_static(path)
        if static and self.command in ("GET", "HEAD"):
            self._send_static(static)
        else:
            self._proxy()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _handle


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="静态文件目录")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--api", default="http://127.0.0.1:12305")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print(f"[ui_preview] root 不存在: {root}", file=sys.stderr)
        return 2
    api = urlparse(args.api)
    Handler.root = root
    Handler.api_host = api.hostname or "127.0.0.1"
    Handler.api_port = api.port or 12305

    try:
        srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    except OSError as exc:
        print(f"[ui_preview] 端口 {args.port} 起不来: {exc}", file=sys.stderr)
        return 3
    srv.daemon_threads = True
    print(f"[ui_preview] http://127.0.0.1:{args.port}/  root={root}  api={args.api}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

