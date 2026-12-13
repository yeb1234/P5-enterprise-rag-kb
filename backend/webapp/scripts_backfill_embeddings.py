"""把当前 embedding 档位缺的分块向量补齐。

什么时候要跑：切换 `embedding_provider` / embedding 模型之后。向量按
(chunk_id, model) 隔离，换档后新 key 一条都没有，检索会「看似正常但只剩零星命中」。
这个脚本按当前生效档位全量补齐，可重复执行（已有的一律跳过）。

用法（容器内）：
    docker cp backend/webapp/scripts_backfill_embeddings.py kb-webapp:/app/scripts_backfill_embeddings.py
    docker exec -e PYTHONPATH=/app/backend kb-webapp python /app/scripts_backfill_embeddings.py
"""
from __future__ import annotations

import sys
import time

from webapp import db, providers, settings, vectorstore
from webapp.rag import _now


def main(batch: int = 8) -> int:
    cfg = settings.get_all()
    emb = settings.effective_embedding(cfg)
    key = emb["cache_key"]
    print(f"[backfill] provider={emb['kind']} model={emb['model']} cache_key={key}")

    conn = db.get_conn()
    try:
        chunks = list(conn.execute("SELECT id, text FROM chunks ORDER BY doc_id, idx"))
        have = {r["chunk_id"] for r in conn.execute(
            "SELECT chunk_id FROM chunk_embeddings WHERE model=? AND embedding IS NOT NULL",
            (key,))}
    finally:
        conn.close()

    # 26 条历史向量在旧 key（未带 provider 前缀）下，不能复用：
    # 当年写进去的是同名模型、同一维度，但隔离规则改了，宁可重算一遍。
    missing = [c for c in chunks if c["id"] not in have]
    print(f"[backfill] chunks={len(chunks)} have={len(have)} missing={len(missing)}")
    if not missing:
        return 0

    t0 = time.time()
    done = 0
    for i in range(0, len(missing), batch):
        group = missing[i:i + batch]
        vecs = providers.get_embedding(cfg).embed([c["text"] for c in group])
        if len(vecs) != len(group):
            raise RuntimeError(f"嵌入条数不一致：{len(vecs)} != {len(group)}")
        vectorstore.get_store("pgvector").upsert(
            [(c["id"], v) for c, v in zip(group, vecs)], model=key, now=_now(),
        )
        done += len(group)
        if done % 40 == 0 or done == len(missing):
            print(f"[backfill] {done}/{len(missing)}  {time.time() - t0:.1f}s")
    print(f"[backfill] done in {time.time() - t0:.1f}s")
    return done


if __name__ == "__main__":
    sys.exit(0 if main() >= 0 else 1)
