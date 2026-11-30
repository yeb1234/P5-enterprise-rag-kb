"""加权 RRF 扫描：等权融合既然拖累向量，那给多大权重才划算。

等权 RRF 在这个基准上 H@10 从 78.9%（纯向量）掉到 68.8%，原因是 BM25 弱
（H@20 仅 65.5%），50 条候选里近一半是噪声，把向量的好结果沉下去了。

这里扫描 向量:词法 的权重比。若最优解是「纯向量」（词法权重 0），
结论就是：**这条路线上不该开混合检索**，而不是「混合检索没用」——
后者是过度归纳，换个语料、换个切块可能就反过来了。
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
CAND = 50
WEIGHTS = [(1, 0), (4, 1), (3, 1), (2, 1), (1, 1), (1, 2)]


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

    def topn(self, query: str, n: int) -> list[int]:
        s: dict[int, float] = defaultdict(float)
        for term in tokenize(query):
            plist = self.postings.get(term)
            if not plist:
                continue
            idf = self.idf[term]
            for doc_i, tf in plist:
                dl = self.dl[doc_i] or 1
                denom = tf + K1 * (1 - B + B * dl / (self.avgdl or 1))
                s[doc_i] += idf * tf * (K1 + 1) / denom
        return [i for i, _ in sorted(s.items(), key=lambda kv: kv[1], reverse=True)[:n]]


def weighted_rrf(lists: list[list[int]], weights: list[float], k: int = RRF_K) -> list[int]:
    acc: dict[int, float] = defaultdict(float)
    for lst, w in zip(lists, weights):
        if w <= 0:
            continue
        for rank, doc in enumerate(lst):
            acc[doc] += w / (k + rank + 1)
    return [d for d, _ in sorted(acc.items(), key=lambda kv: kv[1], reverse=True)]


def main() -> None:
    chunks = [json.loads(l) for l in open(os.path.join(DATA, "chunks.jsonl"), encoding="utf-8")]
    qa = [json.loads(l) for l in open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]
    prog = json.load(open(os.path.join(DATA, "embed_progress.json")))
    n, dim = int(prog["done"]), int(prog["dim"])
    vecs = np.asarray(np.memmap(os.path.join(DATA, "chunk_vectors.npy"), dtype="float32",
                                mode="r", shape=(n, dim)))
    owner = [c["page_id"] for c in chunks]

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
    bm = BM25([c["text"] for c in chunks])

    KS = (1, 3, 5, 10, 20)
    res = {w: {k: 0 for k in KS} for w in WEIGHTS}

    t0 = time.perf_counter()
    for i, r in enumerate(qa):
        q = stem_of(r["question"])
        bm_list = bm.topn(q, CAND)
        sims = V @ Q[i]
        top = np.argpartition(-sims, CAND - 1)[:CAND]
        vec_list = [int(j) for j in top[np.argsort(-sims[top])]]
        for w in WEIGHTS:
            merged = weighted_rrf([vec_list, bm_list], [w[0], w[1]])
            got = [owner[j] for j in merged]
            for k in KS:
                res[w][k] += bool(set(got[:k]) & gold[i])
    dt = time.perf_counter() - t0

    print(f"\n=== 加权 RRF（向量:词法），候选 {CAND}/路 ===")
    print(f"{'weights':>12}" + "".join(f"{'H@'+str(k):>9}" for k in KS))
    for w in WEIGHTS:
        tag = "纯向量" if w[1] == 0 else ("等权" if w[0] == w[1] else f"{w[0]}:{w[1]}")
        print(f"{tag:>12}" + "".join(f"{100*res[w][k]/len(qa):>8.1f}%" for k in KS))
    print(f"\n{1000*dt/len(qa):.0f} ms/query（含 BM25 与前 50 排序）")

    json.dump({f"{w[0]}:{w[1]}": {f"hit@{k}": round(100*res[w][k]/len(qa), 2) for k in KS}
               for w in WEIGHTS},
              open(os.path.join(DATA, "baseline_rrf_weights.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
