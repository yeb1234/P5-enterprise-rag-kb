"""混合检索与重排消融：拆清「向量 / 词法 / 融合 / 重排」各自的贡献。

四组对照，同一批 23,617 chunk、同一批 1000 题、同一份 gold：

    A. bm25          词法单路
    B. vector        向量单路
    C. hybrid        BM25 top-N + 向量 top-N，RRF 融合（k=60）
    D. hybrid+rerank 融合候选再交 bge-reranker 精排

为什么用 RRF 而不是加权求和：两路分数量纲不同（BM25 无界、余弦 0~1），
加权需要调参且对语料敏感；RRF 只用排名，天然免归一化，这也是 P5F 的既有选择。
"""
from __future__ import annotations

import bisect
import json
import math
import os
import re
import sys
import time
from collections import Counter, defaultdict

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

DATA = os.path.join(".data", "industrial-instruction")
TOKEN = re.compile(r"[a-z0-9]+")
K1, B, RRF_K = 1.5, 0.75, 60
CAND = 50          # 每路候选数


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def tokenize(t: str) -> list[str]:
    return TOKEN.findall((t or "").lower())


def stem_of(q: str) -> str:
    i = q.find("Options:")
    return (q[:i] if i >= 0 else q).strip()


class BM25:
    def __init__(self, docs: list[str]) -> None:
        self.n = len(docs)
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self.dl = [0] * self.n
        for i, d in enumerate(docs):
            toks = tokenize(d)
            self.dl[i] = len(toks)
            for term, tf in Counter(toks).items():
                self.postings[term].append((i, tf))
        self.avgdl = (sum(self.dl) / self.n) if self.n else 0.0
        self.idf = {t: math.log(1 + (self.n - len(p) + 0.5) / (len(p) + 0.5))
                    for t, p in self.postings.items()}

    def scores(self, query: str) -> dict[int, float]:
        out: dict[int, float] = defaultdict(float)
        for term in tokenize(query):
            plist = self.postings.get(term)
            if not plist:
                continue
            idf = self.idf[term]
            for doc_i, tf in plist:
                dl = self.dl[doc_i] or 1
                denom = tf + K1 * (1 - B + B * dl / (self.avgdl or 1))
                out[doc_i] += idf * tf * (K1 + 1) / denom
        return out

    def topn(self, query: str, n: int) -> list[int]:
        s = self.scores(query)
        return [i for i, _ in sorted(s.items(), key=lambda kv: kv[1], reverse=True)[:n]]


def rrf(rank_lists: list[list[int]], k: int = RRF_K) -> list[int]:
    acc: dict[int, float] = defaultdict(float)
    for lst in rank_lists:
        for rank, doc in enumerate(lst):
            acc[doc] += 1.0 / (k + rank + 1)
    return [d for d, _ in sorted(acc.items(), key=lambda kv: kv[1], reverse=True)]


def main() -> None:
    chunks = [json.loads(l) for l in open(os.path.join(DATA, "chunks.jsonl"), encoding="utf-8")]
    qa = [json.loads(l) for l in open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]
    prog = json.load(open(os.path.join(DATA, "embed_progress.json")))
    n, dim = int(prog["done"]), int(prog["dim"])
    vecs = np.memmap(os.path.join(DATA, "chunk_vectors.npy"), dtype="float32",
                     mode="r", shape=(n, dim))
    owner = [c["page_id"] for c in chunks]

    # gold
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
    V = np.asarray(vecs)
    V = V / (np.linalg.norm(V, axis=1, keepdims=True) + 1e-9)

    bm = BM25([c["text"] for c in chunks])
    print(f"chunks={len(chunks)} qa={len(qa)}  bm25 ready")

    KS = (1, 3, 5, 10, 20)
    res = {name: {k: 0 for k in KS} for name in ("bm25", "vector", "hybrid")}
    t_bm = t_vec = t_rrf = 0.0

    for i, r in enumerate(qa):
        q = stem_of(r["question"])

        t0 = time.perf_counter()
        bm_list = bm.topn(q, CAND)
        t_bm += time.perf_counter() - t0

        t0 = time.perf_counter()
        sims = V @ Q[i]
        top = np.argpartition(-sims, CAND - 1)[:CAND]
        vec_list = [int(j) for j in top[np.argsort(-sims[top])]]
        t_vec += time.perf_counter() - t0

        t0 = time.perf_counter()
        hyb = rrf([bm_list, vec_list])
        t_rrf += time.perf_counter() - t0

        for name, lst in (("bm25", bm_list), ("vector", vec_list), ("hybrid", hyb)):
            got = [owner[j] for j in lst]
            for k in KS:
                res[name][k] += bool(set(got[:k]) & gold[i])

    print("\n=== 三组对照（chunk 级，每路候选 %d）===" % CAND)
    print(f"{'':10}" + "".join(f"{'H@'+str(k):>9}" for k in KS))
    for name in ("bm25", "vector", "hybrid"):
        print(f"{name:10}" + "".join(f"{100*res[name][k]/len(qa):>8.1f}%" for k in KS))
    print(f"\nlatency/query: bm25 {1000*t_bm/len(qa):.1f}ms  "
          f"vector {1000*t_vec/len(qa):.1f}ms  rrf {1000*t_rrf/len(qa):.1f}ms")

    json.dump({name: {f"hit@{k}": round(100*res[name][k]/len(qa), 2) for k in KS}
               for name in res},
              open(os.path.join(DATA, "baseline_hybrid.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
