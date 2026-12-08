"""端到端验证：上传 PDF → MinerU 解析 → 入库 → 检索。

前置：mineru-api 已在 127.0.0.1:12800 运行。
验证点：
1. documents.parse_meta 记录 parser=mineru（不是 pypdf）
2. chunks 里保留了章节标题与表格结构（不是被压平的散字）
3. 检索能命中表格里的具体参数（J3 / 9600-115200）
"""
import json
import os
import time

os.environ.setdefault("WEBAPP_DATABASE_URL", "postgresql://kb:kb_demo_only@127.0.0.1:12505/kb")
os.environ["WEBAPP_MINERU_URL"] = os.environ.get("WEBAPP_MINERU_URL", "http://127.0.0.1:12800")
os.environ["LANGFUSE_TRACING"] = "0"

from fastapi.testclient import TestClient

from webapp.main import app

PDF = "docs/assets/mineru-sample.pdf"

with TestClient(app) as c:
    tok = c.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()["access_token"]
    h = {"Authorization": "Bearer " + tok}

    with open(PDF, "rb") as f:
        r = c.post("/api/docs/upload", files={"file": ("mineru-sample.pdf", f, "application/pdf")}, headers=h)
    print("upload:", r.status_code, r.json().get("id"), r.json().get("status"))
    doc_id = r.json()["id"]

    for _ in range(60):
        d = c.get(f"/api/docs/{doc_id}", headers=h).json()
        if d.get("status") in ("ready", "error"):
            break
        time.sleep(1)
    print("final status:", d.get("status"), "chunks:", d.get("chunk_count"))
    print("parse_meta:", json.dumps(d.get("parse_meta"), ensure_ascii=False))

    if d.get("status") == "ready":
        # 直接查库看 chunk 结构
        from webapp import db
        conn = db.get_conn()
        rows = conn.execute("SELECT idx, text FROM chunks WHERE doc_id=? ORDER BY idx", (doc_id,)).fetchall()
        conn.close()
        print(f"\nchunks={len(rows)}")
        for row in rows[:4]:
            print(f"  [chunk {row['idx']}] {row['text'][:160]!r}")

        # 检索验证：表格里的具体值能否被召回
        s = c.post("/api/search/preview", json={"question": "J3 接口的速率是多少"}, headers=h)
        print("\nsearch status:", s.status_code)
        data = s.json()
        hits = data.get("results") or data.get("hits") or []
        print("hits:", len(hits))
        for hit in hits[:2]:
            txt = (hit.get("text") or hit.get("snippet") or "")[:200]
            print("  -", hit.get("doc_title"), "|", txt.replace("\n", " "))
