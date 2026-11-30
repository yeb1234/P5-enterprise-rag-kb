"""向量检索评测：bge-m3 余弦 vs BM25 的对照。

同一批 chunk、同一批题、同一套 gold，唯一变量是召回方式：
- BM25      ：词法，Hit@10 59.9% / Hit@20 65.5%
- bge-m3    ：语义，本脚本测量

若向量把 @10/@20 明显推高，说明瓶颈确实在语义召回；若几乎不动，
说明题目偏字面，或者 gold 标注本身就难以用检索命中——两种情况结论不同，
不能混着说。
"""
from __future__ import annotations

import bisect
import json
import os
import re
import sys
import time

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

DATA = os.path.join(".data", "industrial-instruction")
TOKEN = re.compile(r"[a-z0-9]+")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def stem_of(q: str) -> str:
    i = q.find("Options:")
    return (q[:i] if i >= 0 else q).strip()


def load() -> tuple[list[dict], list[dict], np.ndarray]:
    chunks = [json.loads(l) for l in open(os.path.join(DATA, "chunks.jsonl"), encoding="utf-8")]
    qa = [json.loads(l) for l in open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]
    # chunk_vectors.npy 是 np.memmap 直接落的裸二进制，没有 .npy 头，必须按 shape 读
    prog = json.load(open(os.path.join(DATA, "embed_progress.json")))
    n, dim = int(prog["done"]), int(prog["dim"])
    assert n == len(chunks), f"vectors {n} != chunks {len(chunks)}"
    vecs = np.memmap(os.path.join(DATA, "chunk_vectors.npy"), dtype="float32",
                     mode="r", shape=(n, dim))
    return chunks, qa, vecs


def gold_pages(qa: list[dict]) -> list[set[str]]:
    pages = [json.loads(l) for l in
             open(os.path.join(DATA, "corpus_pages_clean.jsonl"), encoding="utf-8")]
    starts, buf, pos = [], [], 0
    for pg in pages:
        starts.append(pos)
        t = norm(pg["md_content"])
        buf.append(t)
        pos += len(t) + 1
    big = "\x00".join(buf)

    def locate(text: str) -> str | None:
        key = norm(text)[:80]
        if len(key) < 20:
            return None
        i = big.find(key)
        return pages[bisect.bisect_right(starts, i) - 1]["page_id"] if i >= 0 else None

    out = []
    for r in qa:
        out.append({g for g in ({locate(d) for d in r["documents"]}) if g})
    return out


def embed_queries(questions: list[str]) -> np.ndarray:
    from webapp import providers
    prov = providers.get_embedding()
    cache_path = os.path.join(DATA, "query_vectors.npy")
    if os.path.exists(cache_path):
        arr = np.load(cache_path)
        if arr.shape[0] == len(questions):
            print("query vectors: cache hit")
            return arr
    out, t0 = [], time.perf_counter()
    for i in range(0, len(questions), 32):
        batch = questions[i:i + 32]
        for attempt in range(5):
            try:
                out.extend(prov.embed(batch))
                break
            except Exception as exc:      # noqa: BLE001
                time.sleep(min(30, 2 ** attempt))
                print(f"  retry {attempt+1}: {type(exc).__name__}", flush=True)
        if (i // 32) % 5 == 0:
            print(f"  embed {i+len(batch)}/{len(questions)}  "
                  f"{(time.perf_counter()-t0):.0f}s", flush=True)
    arr = np.asarray(out, dtype="float32")
    np.save(cache_path, arr)
    return arr


def main() -> None:
    chunks, qa, vecs = load()
    print(f"chunks={len(chunks)} qa={len(qa)} vecshape={vecs.shape}")

    gold = gold_pages(qa)
    qv = embed_queries([stem_of(r["question"]) for r in qa])
    print("query vectors:", qv.shape)

    # 全量余弦：23k x 1000 在 1024 维上分块算，避免一次性 90MB 复制
    V = np.asarray(vecs)
    V = V / (np.linalg.norm(V, axis=1, keepdims=True) + 1e-9)
    Q = qv / (np.linalg.norm(qv, axis=1, keepdims=True) + 1e-9)

    KS = (1, 3, 5, 10, 20)
    hit = {k: 0 for k in KS}
    by_docs = {1: {k: 0 for k in KS}, 3: {k: 0 for k in KS}}
    by_n = {1: 0, 3: 0}
    owner = [c["page_id"] for c in chunks]

    t0 = time.perf_counter()
    for i in range(len(qa)):
        sims = V @ Q[i]
        top = np.argpartition(-sims, max(KS))[:max(KS)]
        top = top[np.argsort(-sims[top])]
        got = [owner[j] for j in top]
        nd = min(3, len(qa[i]["documents"]))
        by_n[nd] = by_n.get(nd, 0) + 1
        for k in KS:
            ok = bool(set(got[:k]) & gold[i])
            hit[k] += ok
            by_docs[nd][k] += ok
    dt = time.perf_counter() - t0

    print("\n=== bge-m3 向量检索（chunk 级，%d 字符）===" % 800)
    for k in KS:
        print(f"  Hit@{k:<3} {100*hit[k]/len(qa):5.1f}%")
    print(f"\n单文档题(n={by_n[1]}):  " + "  ".join(
        f"H@{k}={100*by_docs[1][k]/max(by_n[1],1):.1f}%" for k in (1, 5, 10)))
    print(f"三文档题(n={by_n[3]}):  " + "  ".join(
        f"H@{k}={100*by_docs[3][k]/max(by_n[3],1):.1f}%" for k in (1, 5, 10)))
    print(f"\navg search latency: {1000*dt/len(qa):.1f} ms/query")
    print("\n对照 BM25 chunk: H@1 31.3%  H@5 54.0%  H@10 59.9%  H@20 65.5%")

    json.dump({"hit_at": {f"hit@{k}": round(100*hit[k]/len(qa), 2) for k in KS},
               "avg_search_ms": round(1000*dt/len(qa), 1)},
              open(os.path.join(DATA, "baseline_vector.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
