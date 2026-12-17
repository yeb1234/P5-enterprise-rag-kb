"""本机 Strata 推理中继（开发兜底，不参与业务逻辑）。

为什么需要它：
    Strata 桌面端把引擎绑在 `127.0.0.1:18500`（loopback only），容器里的 webapp
    永远够不到；而且它的 Bearer 密钥每次重启引擎都会变（写在新生成的
    `%USERPROFILE%\\.strata\\data\\native-instances\\*.json` 里）。

    所以在宿主机起一个纯标准库的转发进程：
      容器 → http://host.docker.internal:18510/t/<口令>/v1/chat/completions
           → 本脚本（补齐 Authorization、按路径转发、SSE 原样透传）
           → http://127.0.0.1:18500/v1/chat/completions

    密钥每次请求现读最新实例文件，引擎重启换密钥也不用改任何配置。

用法（宿主机，后台常驻）：
    python scripts/strata_llm_relay.py --port 18510 --token kb-strata-7f3c9a
    # 然后把「模型设置 → 本地 LLM → Base URL」改成
    #   http://host.docker.internal:18510/t/kb-strata-7f3c9a/v1

生产部署不需要它：引擎对外监听且端点固定时，Base URL 直接填引擎地址。
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

UPSTREAM = "http://127.0.0.1:18500"
INSTANCES_DIR = os.path.join(os.path.expanduser("~"), ".strata", "data", "native-instances")
TOKEN = ""
KEY_TTL_S = 3.0
_key_cache: tuple[float, str] = (0.0, "")


def current_key(force: bool = False) -> str:
    """最新一次启动的引擎实例里的 api_key；实例文件由桌面端滚动生成。"""
    global _key_cache
    ts, key = _key_cache
    if not force and key and time.time() - ts < KEY_TTL_S:
        return key
    best, best_mtime = "", -1.0
    try:
        for name in os.listdir(INSTANCES_DIR):
            if not name.endswith(".json"):
                continue
            path = os.path.join(INSTANCES_DIR, name)
            mtime = os.path.getmtime(path)
            if mtime <= best_mtime:
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            if data.get("api_key"):
                best, best_mtime = data["api_key"], mtime
    except FileNotFoundError:
        pass
    _key_cache = (time.time(), best)
    return best


class Relay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "strata-relay/1"

    def log_message(self, fmt: str, *args) -> None:  # 静音逐请求日志
        return

    # ---- 路径口令：避免同网段随手调用 ----
    def _route(self) -> str | None:
        path = self.path
        if TOKEN:
            prefix = f"/t/{TOKEN}"
            if not path.startswith(prefix + "/"):
                return None
            path = path[len(prefix):]
        if not path.startswith("/v1/"):
            return None
        return path

    def _json(self, code: int, payload: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _upstream_conn(self, timeout: int) -> tuple[http.client.HTTPConnection, str]:
        u = urlparse(UPSTREAM)
        conn = http.client.HTTPConnection(u.netloc, timeout=timeout)
        return conn, (u.path or "")

    def _headers(self) -> dict:
        out = {"Content-Type": self.headers.get("Content-Type") or "application/json"}
        key = current_key()
        if key:
            out["Authorization"] = "Bearer " + key
        return out

    def do_GET(self) -> None:  # noqa: N802
        path = self._route()
        if path is None:
            self._json(404, b'{"error":"not found"}')
            return
        key = current_key()
        if not key:
            self._json(503, b'{"error":"no strata instance api_key found"}')
            return
        conn, base = self._upstream_conn(30)
        try:
            conn.request("GET", base + path, headers={"Authorization": "Bearer " + key})
            r = conn.getresponse()
            self._json(r.status, r.read())
        except Exception as e:  # noqa: BLE001
            self._json(502, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode())
        finally:
            conn.close()

    def do_POST(self) -> None:  # noqa: N802
        path = self._route()
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if path is None:
            self._json(404, b'{"error":"only /t/<token>/v1/* is relayed"}')
            return
        streaming = b'"stream": true' in body.replace(b'"stream":true', b'"stream": true')
        conn, base = self._upstream_conn(900)
        try:
            conn.request("POST", base + path, body=body, headers=self._headers())
            r = conn.getresponse()
            ctype = r.getheader("Content-Type") or "application/json"
            if r.status != 200 or not streaming:
                payload = r.read()
                self._json(r.status, payload)
                return
            # SSE 原样透传：chunked 编码，客户端边收边解析
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            while True:
                chunk = r.read(2048)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # 客户端（浏览器/SSE）断开：正常结束，不当作错误
            pass
        except Exception as e:  # noqa: BLE001
            try:
                self._json(502, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode())
            except Exception:
                pass
        finally:
            conn.close()


def main() -> int:
    global UPSTREAM, TOKEN, INSTANCES_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18510)
    ap.add_argument("--upstream", default=UPSTREAM)
    ap.add_argument("--token", default=os.environ.get("STRATA_RELAY_TOKEN", ""),
                    help="路径口令：客户端需用 /t/<token>/v1/... 访问；留空则不限")
    ap.add_argument("--instances-dir", default=INSTANCES_DIR)
    args = ap.parse_args()
    UPSTREAM = args.upstream
    TOKEN = args.token
    INSTANCES_DIR = args.instances_dir
    key = current_key(force=True)
    if not key:
        print(f"[relay] 警告：{INSTANCES_DIR} 里没有可用 api_key，引擎可能没起", flush=True)
    print(f"[relay] listen 0.0.0.0:{args.port} -> {UPSTREAM} "
          f"(token={'set' if TOKEN else 'none'}, key={key[:8]}...)", flush=True)
    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Relay)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())