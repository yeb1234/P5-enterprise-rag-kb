"""流式尾部补齐的回归用例（2026-12-15）。

现象：有些回答在 token 流里只剩半句——「油滤芯型号为」，而 done.answer 是完整的。
根因：输出脱敏闸为了不把工号/型号从中间切开，会扣住尾部 HOLD 个字符；
流结束时 flush 出来的尾部只拼进了 done.answer，没有作为 token 帧下发。
只看 token 流的客户端（前端渲染、评测脚本、第三方集成）就永远缺最后一段。

这个用例把流固定成「正文 + 一个型号串」的形状，断言 token 拼起来必须包含型号串，
也就是尾部确实补发了。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from webapp import rag
from webapp.main import app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def _login(client) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def _parse_sse(text: str) -> dict:
    """把 SSE 响应拆成 meta / tokens / done 三段，便于断言。"""
    meta, tokens, done = {}, [], None
    for block in text.split("\n\n"):
        lines = [l for l in block.splitlines() if l.strip()]
        if not lines:
            continue
        event = next((l[7:].strip() for l in lines if l.startswith("event: ")), "message")
        data = next((l[6:] for l in lines if l.startswith("data: ")), None)
        if data is None:
            continue
        obj = json.loads(data)
        if event == "meta":
            meta = obj
        elif event == "done":
            done = obj
        else:
            tokens.append(obj["token"])
    return {"meta": meta, "tokens": tokens, "done": done}


def test_stream_tail_is_emitted_as_token(client, monkeypatch):
    hits = [{
        "doc_id": "D1", "doc_title": "空压机手册", "chunk_id": "C1", "idx": 0,
        "score": 0.9, "snippet": "油滤芯型号 OF-500", "retrieval_mode": "lexical",
        "rerank": "off", "text": "油滤芯型号 OF-500，每 2000 小时更换一次。",
    }]
    monkeypatch.setattr(rag, "retrieve", lambda q, top_k=4, **kw: hits)

    pieces = ["油滤芯型号为", " OF-500", "，每 2000 小时", "更换一次。"]

    def fake_stream(question, retrieved, resume_from=0, state=None, history=None):
        for i, t in enumerate(pieces):
            yield {"index": i, "token": t, "degraded": False, "degrade_reason": None}

    monkeypatch.setattr(rag, "stream_answer", fake_stream)
    h = _login(client)
    r = client.post("/api/chat/stream", headers=h, json={"question": "油滤芯型号？"})
    assert r.status_code == 200
    parsed = _parse_sse(r.text)

    streamed = "".join(parsed["tokens"])
    # 关键断言：只看 token 流也要拿到完整正文，不能依赖 done.answer
    assert "OF-500" in streamed and "2000 小时" in streamed
    assert streamed.strip() == "".join(pieces).strip()
    # done.answer 与 token 流必须一致，否则「库里有、界面没有」还会回来
    assert parsed["done"]["answer"].strip() == streamed.strip()