"""重排评测：向量 top-20 交 bge-reranker-v2-m3 精排。

这一步是 P5F 主链路的默认配置（rerank_depth=20 + external reranker），
所以它是「把项目现有链路搬到工业语料上」最直接的检验——不是新发明，
而是看既有参数在新语料上是否依然成立。

评测口径：
- 候选固定为向量 top-20，重排只改变顺序，所以 H@20 必然不变；
- 关键看 H@1 / H@5 是否抬升——这正是 rerank 的作用面；
- 同时记录跳过率（自适应 margin）在这里会不会误杀。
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
DEPTH = 20
BASE_URL = "https://api.siliconflow.cn/v1"
MODEL = "BAAI/bge-reranker-v2-m3"


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def stem_of(q: str) -> str:
    i = q.find("Options:")
    return (q[:i] if i >= 0 else q).strip()


def main() -> None:
    chunks = [json.loads(l) for l in open(os.path.join(DATA, "chunks.jsonl"), encoding="utf-8")]
    qa = [json.loads(l) for l in open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]
    prog = json.load(open(os.path.join(DATA, "embed_progress.json")))
    n, dim = int(prog["done"]), int(prog["dim"])
    vecs = np.asarray(np.memmap(os.path.join(DATA, "chunk_vectors.npy"), dtype="float32",
                                mode="r", shape=(n, dim)))
    owner = [c["page_id"] for c in chunks]
    texts = [c["text"] for c in chunks]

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

    gold = [{g for g in ({locate(d) for d in r["documents"]}) if g} for r in qa]

    qv = np.load(os.path.join(DATA, "query_vectors.npy"))
    Q = qv / (np.linalg.norm(qv, axis=1, keepdims=True) + 1e-9)
    V = vecs / (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9)

    from webapp import providers
    providers.load_env()                      # .env 里的 RERANK_API_KEY
    api_key = os.environ.get("RERANK_API_KEY", "")
    if not api_key:
        print("WARN: RERANK_API_KEY 为空，重排会全部失败并退回向量顺序", flush=True)

    cached_path = os.path.join(DATA, "rerank_orders.jsonl")
    done = {}
    if os.path.exists(cached_path):
        for line in open(cached_path, encoding="utf-8"):
            r = json.loads(line)
            done[r["i"]] = r["order"]
    print(f"chunks={len(chunks)} qa={len(qa)}  rerank cached={len(done)}", flush=True)

    KS = (1, 3, 5, 10, 20)
    cos_hit = {k: 0 for k in KS}
    rr_hit = {k: 0 for k in KS}
    skipped = 0
    failed = 0

    fh = open(cached_path, "a", encoding="utf-8")
    t0 = time.perf_counter()
    for i, r in enumerate(qa):
        q = stem_of(r["question"])
        sims = V @ Q[i]
        top = np.argpartition(-sims, DEPTH - 1)[:DEPTH]
        order = [int(j) for j in top[np.argsort(-sims[top])]]
        cos_rank_pages = [owner[j] for j in order]

        # 自适应跳过：向量第一名领先 >= margin 就不重排（复用 P5F 的规则）
        s1, s2 = float(sims[order[0]]), float(sims[order[1]]) if len(order) > 1 else 0.0
        if (s1 - s2) >= 0.05:
            rr_pages = cos_rank_pages
            skipped += 1
        elif i in done:
            rr_pages = done[i]
        else:
            docs = [texts[j] for j in order]
            scores = None
            for attempt in range(4):
                try:
                    scores = providers.rerank(BASE_URL, MODEL, q, docs, api_key)
                    break
                except Exception as exc:      # noqa: BLE001
                    time.sleep(min(20, 2 ** attempt))
                    print(f"  retry {attempt+1} @{i}: {type(exc).__name__}", flush=True)
            if not scores or len(scores) != len(docs):
                failed += 1
                rr_pages = cos_rank_pages
            else:
                rer = sorted(range(len(docs)), key=lambda x: -scores[x])
                rr_pages = [cos_rank_pages[k] for k in rer]
                fh.write(json.dumps({"i": i, "order": rr_pages}, ensure_ascii=False) + "\n")
                fh.flush()

        for k in KS:
            cos_hit[k] += bool(set(cos_rank_pages[:k]) & gold[i])
            rr_hit[k] += bool(set(rr_pages[:k]) & gold[i])

        if (i + 1) % 100 == 0:
            el = time.perf_counter() - t0
            print(f"  {i+1}/{len(qa)}  {el:.0f}s  skip={skipped} fail={failed}", flush=True)

    fh.close()
    print(f"\n=== 向量 top-{DEPTH} → bge-reranker 精排 ===")
    print(f"{'':10}" + "".join(f"{'H@'+str(k):>9}" for k in KS))
    print(f"{'向量':10}" + "".join(f"{100*cos_hit[k]/len(qa):>8.1f}%" for k in KS))
    print(f"{'重排后':10}" + "".join(f"{100*rr_hit[k]/len(qa):>8.1f}%" for k in KS))
    print(f"\n自适应跳过 {skipped}/{len(qa)}（{100*skipped/len(qa):.1f}%）  失败 {failed}")

    json.dump({"vector": {f"hit@{k}": round(100*cos_hit[k]/len(qa), 2) for k in KS},
               "vector+rerank": {f"hit@{k}": round(100*rr_hit[k]/len(qa), 2) for k in KS},
               "skipped": skipped, "failed": failed},
              open(os.path.join(DATA, "baseline_rerank.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
