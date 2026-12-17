"""回归：上游用 chunked 传输时，SSE 增量不能丢。

背景（2026-12-15 实测）：本地 Strata 引擎回 `Transfer-Encoding: chunked`，
`OpenAILikeLLMProvider` 原先用 `resp.fp.readline()`（裸 socket）读，分块长度行
会被当成内容、一条 data: 又被截在分块边界上，json.loads 失败后静默 continue，
表现是答案「丢字」（18,600,000 → 8,600,00）。

这里起一个真的 HTTP 服务，故意把同一条 data: 行拆进两个 chunk，
断言拼出来的正文与原始增量逐字一致。
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from webapp import providers

DELTAS = ["钢筋", "18,600,000", " 元", "[参考 1]"]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for d in DELTAS:
            frame = ("data: " + json.dumps({"choices": [{"delta": {"content": d}}]},
                                           ensure_ascii=False) + "\n\n").encode()
            # 关键：把这一帧劈成两半，模拟分块边界落在 JSON 中间
            cut = len(frame) // 2
            for part in (frame[:cut], frame[cut:]):
                self.wfile.write(b"%x\r\n" % len(part) + part + b"\r\n")
                self.wfile.flush()
        done = b"data: [DONE]\n\n"
        self.wfile.write(b"%x\r\n" % len(done) + done + b"\r\n0\r\n\r\n")
        self.wfile.flush()


def test_chunked_sse_keeps_every_delta():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        p = providers.OpenAILikeLLMProvider(
            f"http://127.0.0.1:{srv.server_address[1]}/v1", "", "m")
        got = "".join(p.stream("hi", []))
        assert got == "".join(DELTAS), f"增量丢失：{got!r}"
    finally:
        srv.shutdown()