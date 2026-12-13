"""演示语料入库 + 三层重建，一条命令跑完。

    python -m webapp.kg.seed_demo            # 默认写入 /app/.data/kg_demo 并重建 demo 范围
    KG_DEMO_DIR=/tmp/kg python -m webapp.kg.seed_demo

## 为什么复用 documents / chunks 而不是另建演示表

演示语料如果是「另建一套表 + 页面读假数据」，那就只是换皮的静态页，证明不了管线能用。
写进真实的 `documents` + `chunks`，意味着这批文件同时能走检索、能出现在文档列表、
能被三层生成器当成普通文档处理——页面上的每条线都来自真实查询。

## 幂等

按 (filename, kg_demo=true) 先删后插，重复执行不会堆出重复文档；
删除时先删 chunks 再删 documents（没有外键，顺序由这里保证）。
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

from webapp import db
from webapp.kg import demo_corpus, pipeline, schema

_DEMO_DIR = Path(os.environ.get("KG_DEMO_DIR", "/app/.data/kg_demo"))
_MAX_CHUNK = 900


def _chunk(text: str) -> list[str]:
    """按空行切段再合并到 900 字以内。只为让 chunk 数像个真实文档，不做复杂切分。"""
    blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    out: list[str] = []
    buf = ""
    for b in blocks:
        if buf and len(buf) + len(b) + 2 > _MAX_CHUNK:
            out.append(buf)
            buf = b
        else:
            buf = f"{buf}\n\n{b}" if buf else b
    if buf:
        out.append(buf)
    return out or [text]


def _owner_id(conn) -> str:
    row = conn.execute("SELECT id FROM users WHERE role = 'admin' ORDER BY created_at LIMIT 1").fetchone()
    if row:
        return row["id"]
    row = conn.execute("SELECT owner_id FROM documents LIMIT 1").fetchone()
    return row["owner_id"] if row else "demo"


def seed(conn) -> dict:
    schema.ensure(conn)
    owner = _owner_id(conn)
    # 先清空整批演示文档再重建，而不是按文件名逐篇替换：
    # 语料改名（比如把标准换成正式名称）后，按名删除会留下改名前的孤儿文档，
    # 它们仍在 kg_demo 范围里，会继续出现在页面上。整批清空最省心，代价是 doc_id 变化，
    # 而 doc_id 本来就不该被外部引用。
    old = conn.execute(
        "SELECT id FROM documents WHERE scope_json->>'kg_demo' = 'true'"
    ).fetchall()
    for r in old:
        conn.execute("DELETE FROM chunks WHERE doc_id = ?", (r["id"],))
        conn.execute("DELETE FROM documents WHERE id = ?", (r["id"],))
    inserted = 0
    for doc in demo_corpus.DOCS:
        doc_id = "doc_" + uuid.uuid4().hex[:16]
        text = doc["text"]
        chunks = _chunk(text)
        scope = json.dumps(
            {
                "kg_demo": True,
                "folder": doc["folder"],
                "source": "demo_corpus",
                "project": "华东区智能制造产业园一期工程",
            },
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO documents (id, owner_id, filename, title, size_bytes, status, chunk_count, "
            "created_at, updated_at, revision, authority, scope_json, parse_meta) "
            "VALUES (?, ?, ?, ?, ?, 'ready', ?, now(), now(), '1', 3, ?, ?)",
            (
                doc_id,
                owner,
                doc["filename"],
                Path(doc["filename"]).stem,
                len(text.encode("utf-8")),
                len(chunks),
                scope,
                json.dumps({"parser": "text", "tier": "demo"}, ensure_ascii=False),
            ),
        )
        for i, c in enumerate(chunks):
            conn.execute(
                "INSERT INTO chunks (id, doc_id, idx, text) VALUES (?, ?, ?, ?)",
                (f"c_{uuid.uuid4().hex[:16]}", doc_id, i, c),
            )
        inserted += 1
    return {"owner": owner, "docs": inserted, "files_dir": str(_DEMO_DIR)}


def main() -> int:
    written = demo_corpus.write_files(_DEMO_DIR)
    conn = db.get_conn()
    try:
        info = seed(conn)
        conn.commit()
        stats = pipeline.run(conn, scope="demo", mode="demo_seed")
        conn.commit()
        out = {**info, "files_written": len(written), "pipeline": stats}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        print(f"seed failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
