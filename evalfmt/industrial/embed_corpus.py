"""为 Industrial-Instruction 语料批量计算 bge-m3 向量。

为什么用 memmap + 断点续跑：
23,617 个 chunk 走外部 API，按实测吞吐要十几到几十分钟。中途限流、断网、
手动打断都会发生，重算全部代价太高。memmap 预分配 + 进度文件，重启从断点继续，
已算过的向量不重复付费——这也是外部 embed 链路该有的基本工程约束。

产物：
- .data/industrial-instruction/chunks.jsonl      切块结果（含 chunk_id / page_id）
- .data/industrial-instruction/chunk_vectors.npy memmap，(n_chunks, dim)
- .data/industrial-instruction/embed_progress.json 已完成条数
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

DATA = os.path.join(".data", "industrial-instruction")
CHUNK_CHARS, OVERLAP = 800, 100
BATCH = 32


def split_chunks(md: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP) -> list[str]:
    paras = [p for p in re.split(r"\n\s*\n", md) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        p = p.strip()
        if not p:
            continue
        while len(p) > size:
            room = size - len(cur)
            if room > 200:
                cur += ("\n\n" if cur else "") + p[:room]
                p = p[room:]
            chunks.append(cur.strip())
            cur = p[-overlap:] if overlap else ""
            break
        if len(cur) + len(p) + 2 <= size:
            cur = (cur + "\n\n" + p) if cur else p
        else:
            chunks.append(cur.strip())
            cur = (cur[-overlap:] + "\n\n" + p) if overlap else p
    if cur.strip():
        chunks.append(cur.strip())
    return [c for c in chunks if len(c) >= 80]


def build_chunks() -> list[dict]:
    path = os.path.join(DATA, "chunks.jsonl")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            return [json.loads(l) for l in fh]
    pages = [json.loads(l) for l in
             open(os.path.join(DATA, "corpus_pages_clean.jsonl"), encoding="utf-8")]
    out = []
    for pg in pages:
        for j, c in enumerate(split_chunks(pg["md_content"])):
            out.append({"chunk_id": f"{pg['page_id']}#{j}", "page_id": pg["page_id"],
                        "doc_id": pg["doc_id"], "text": c})
    with open(path, "w", encoding="utf-8") as fh:
        for r in out:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return out


def main() -> None:
    chunks = build_chunks()
    n = len(chunks)
    print(f"chunks={n}", flush=True)

    from webapp import providers
    prov = providers.get_embedding()
    print("provider:", prov.name, flush=True)

    # 先探一条拿维度
    probe = prov.embed([chunks[0]["text"]])
    dim = len(probe[0])
    print(f"dim={dim}", flush=True)

    vec_path = os.path.join(DATA, "chunk_vectors.npy")
    prog_path = os.path.join(DATA, "embed_progress.json")
    if os.path.exists(vec_path):
        mm = np.memmap(vec_path, dtype="float32", mode="r+", shape=(n, dim))
    else:
        mm = np.memmap(vec_path, dtype="float32", mode="w+", shape=(n, dim))

    done = 0
    if os.path.exists(prog_path):
        done = int(json.load(open(prog_path)).get("done", 0))
    print(f"resume from {done}/{n}", flush=True)

    t0 = time.perf_counter()
    i = done
    while i < n:
        batch = chunks[i:i + BATCH]
        texts = [b["text"] for b in batch]
        vecs = None
        for attempt in range(5):
            try:
                vecs = prov.embed(texts)
                break
            except Exception as exc:      # noqa: BLE001 - 外部 API 限流/抖动要能续
                wait = min(30, 2 ** attempt)
                print(f"  retry {attempt+1} at {i}: {type(exc).__name__}: {exc} (sleep {wait}s)",
                      flush=True)
                time.sleep(wait)
        if vecs is None:
            print(f"FAILED at {i}, progress saved; rerun to continue", flush=True)
            break
        for k, v in enumerate(vecs):
            mm[i + k] = np.asarray(v, dtype="float32")
        i += len(batch)
        if i % (BATCH * 20) == 0 or i >= n:
            mm.flush()
            json.dump({"done": i, "dim": dim}, open(prog_path, "w"))
            rate = i / max(time.perf_counter() - t0, 1e-9)
            eta = (n - i) / max(rate, 1e-9)
            print(f"  {i}/{n}  {rate:.1f}/s  eta {eta/60:.1f}min", flush=True)

    mm.flush()
    print(f"done: {i}/{n} in {(time.perf_counter()-t0)/60:.1f}min", flush=True)


if __name__ == "__main__":
    main()
