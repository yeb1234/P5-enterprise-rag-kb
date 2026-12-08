"""把本地一个文本文件（md/txt）走完整链路摄入 P5F 知识库。

为什么不走 HTTP 上传接口：
`POST /api/docs/upload` 需要登录态 + 走进程内队列，脚本里复现那套反而更脆。
这里直接做三件 upload + queue 会做的事——落文件、插 documents 行、调
`rag.analyze_document`——链路是**同一段代码**，脱敏、分块、embedding 都没绕开。

用法：
    python evalfmt/ingest_doc.py docs/runbook/troubleshooting.md --replace --verify "LangSmith 为什么不上报"
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import uuid
from pathlib import Path

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

ADMIN = "ccf82b490d1b4f72b33a0d19aca7a328"   # 种子 admin


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--owner", default=ADMIN)
    ap.add_argument("--title", default="")
    ap.add_argument("--replace", action="store_true", help="同名文档先删再入")
    ap.add_argument("--verify", default="", help="入库后用它检索一次，验证能召回")
    args = ap.parse_args()

    from webapp import db, rag

    src = Path(args.path)
    if not src.exists():
        sys.exit(f"文件不存在：{src}")
    text = src.read_text(encoding="utf-8")
    filename = src.name
    title = args.title or src.stem

    conn = db.get_conn()
    try:
        if args.replace:
            old = conn.execute("SELECT id FROM documents WHERE filename=?",
                               (filename,)).fetchall()
            for row in old:
                conn.execute("DELETE FROM chunks WHERE doc_id=?", (row["id"],))
                conn.execute("DELETE FROM documents WHERE id=?", (row["id"],))
                stale = rag.files_for(row["id"], filename)
                if stale.exists():
                    stale.unlink()
            conn.commit()
            if old:
                print(f"替换：清掉 {len(old)} 份同名旧文档")

        doc_id = uuid.uuid4().hex
        target = rag.files_for(doc_id, filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        now = rag._now()
        conn.execute(
            "INSERT INTO documents(id,owner_id,filename,title,size_bytes,status,"
            "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (doc_id, args.owner, filename, title, target.stat().st_size,
             "queued", now, now),
        )
        conn.commit()
    finally:
        conn.close()

    print(f"doc_id={doc_id}  文件 {target}")
    rag.analyze_document(doc_id)

    conn = db.get_conn()
    try:
        row = conn.execute("SELECT status,chunk_count FROM documents WHERE id=?",
                           (doc_id,)).fetchone()
        print(f"状态={row['status']}  chunks={row['chunk_count']}")
        n = conn.execute("SELECT count(*) c FROM chunks WHERE doc_id=?",
                         (doc_id,)).fetchone()["c"]
        print(f"实查 chunks={n}")
    finally:
        conn.close()

    if args.verify:
        hits, meta = rag.retrieve(args.verify, top_k=3, with_meta=True)
        print(f"\n检索验证：{args.verify!r}")
        for i, h in enumerate(hits, 1):
            same = h.get("doc_id") == doc_id
            print(f"  {i}. {'✓命中本文档' if same else ' 其他文档'}  "
                  f"{h.get('filename','')}  {str(h.get('text',''))[:80]!r}")
        print(f"  meta routes={meta.get('routes')} 耗时={meta.get('elapsed_ms')}ms")


if __name__ == "__main__":
    main()
