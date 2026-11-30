"""Industrial-Instruction 检索基线：BM25（零模型成本）。

目的：在接 P5F 真实向量检索之前，先量出「纯词法能到多少」。
这个数字有两个用途：
1. 作为下界——接上 bge-m3 + 重排后必须明显超过它，否则说明向量链路没起作用；
2. 作为归因——如果 BM25 就已经很高，说明题目偏字面匹配，向量带来的增益有限。

口径说明（重要）：
- 检索单元是**页**（7495 页清洗后 Markdown），不是 chunk。真实 P5F 会切 chunk，
  但页级先跑通链路、拿到基线，chunk 粒度后面单独做消融。
- gold 用 QA 记录里的 `documents` 字段反查页码（已验证 1800/1800 可对齐）。
- 指标：Hit@k（top-k 内至少命中一个 gold 页）。多选/多文档题目按"任一命中"算。
"""
from __future__ import annotations

import bisect
import json
import math
import os
import re
import time
from collections import Counter, defaultdict

DATA = os.path.join(".data", "industrial-instruction")
TOKEN = re.compile(r"[a-z0-9]+")
K1, B = 1.5, 0.75


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def tokenize(text: str) -> list[str]:
    return TOKEN.findall((text or "").lower())


def load_corpus() -> list[dict]:
    path = os.path.join(DATA, "corpus_pages_clean.jsonl")
    with open(path, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh]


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
        self.idf = {
            t: math.log(1 + (self.n - len(p) + 0.5) / (len(p) + 0.5))
            for t, p in self.postings.items()
        }

    def search(self, query: str, top_k: int = 10) -> list[tuple[int, float]]:
        scores: dict[int, float] = defaultdict(float)
        for term in tokenize(query):
            plist = self.postings.get(term)
            if not plist:
                continue
            idf = self.idf[term]
            for doc_i, tf in plist:
                dl = self.dl[doc_i] or 1
                denom = tf + K1 * (1 - B + B * dl / (self.avgdl or 1))
                scores[doc_i] += idf * tf * (K1 + 1) / denom
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
        return ranked


def build_page_index(pages: list[dict]) -> tuple[str, list[int], list[str]]:
    """大串 + 页起点偏移，用于把 gold passage 反查回页码。"""
    starts, buf, pos = [], [], 0
    for pg in pages:
        starts.append(pos)
        t = norm(pg["md_content"])
        buf.append(t)
        pos += len(t) + 1
    return "\x00".join(buf), starts, [p["page_id"] for p in pages]


def locate(big: str, starts: list[int], pages: list[dict], text: str, probe: int = 80) -> str | None:
    key = norm(text)[:probe]
    if len(key) < 20:
        return None
    i = big.find(key)
    if i < 0:
        return None
    return pages[bisect.bisect_right(starts, i) - 1]["page_id"]


def stem_of(question: str) -> str:
    """题干 = Options: 之前的部分。选项不参与检索，否则会泄露答案分布。"""
    idx = question.find("Options:")
    return (question[:idx] if idx >= 0 else question).strip()


def main() -> None:
    pages = load_corpus()
    qa = [json.loads(l) for l in open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]
    print(f"pages={len(pages)}  qa={len(qa)}")

    big, starts, _ = build_page_index(pages)
    id2idx = {p["page_id"]: i for i, p in enumerate(pages)}

    # gold 页集合
    gold: list[set[str]] = []
    for r in qa:
        ids = {locate(big, starts, pages, d) for d in r["documents"]}
        gold.append({i for i in ids if i})

    t0 = time.perf_counter()
    bm25 = BM25([p["md_content"] for p in pages])
    print(f"index built in {time.perf_counter()-t0:.1f}s  vocab={len(bm25.postings)}")

    KS = (1, 3, 5, 10, 20)
    hits = {k: 0 for k in KS}
    by_docs = {1: {k: 0 for k in KS}, 3: {k: 0 for k in KS}}
    by_docs_n = {1: 0, 3: 0}
    t0 = time.perf_counter()
    for i, r in enumerate(qa):
        ranked = bm25.search(stem_of(r["question"]), top_k=max(KS))
        got = [pages[d]["page_id"] for d, _ in ranked]
        nd = min(3, len(r["documents"]))
        by_docs_n[nd] = by_docs_n.get(nd, 0) + 1
        for k in KS:
            ok = bool(set(got[:k]) & gold[i])
            hits[k] += ok
            by_docs[nd][k] += ok
        if (i + 1) % 200 == 0:
            print(f"  {i+1}/{len(qa)}  {time.perf_counter()-t0:.0f}s", flush=True)
    dt = time.perf_counter() - t0

    print("\n=== BM25 页级检索（题干，不含选项）===")
    for k in KS:
        print(f"  Hit@{k:<3} {100*hits[k]/len(qa):5.1f}%")
    print(f"\n单文档题(n={by_docs_n[1]}):  " + "  ".join(
        f"H@{k}={100*by_docs[1][k]/max(by_docs_n[1],1):.1f}%" for k in (1, 5, 10)))
    print(f"三文档题(n={by_docs_n[3]}):  " + "  ".join(
        f"H@{k}={100*by_docs[3][k]/max(by_docs_n[3],1):.1f}%" for k in (1, 5, 10)))
    print(f"\navg latency: {1000*dt/len(qa):.0f} ms/query")

    out = os.path.join(DATA, "baseline_bm25.json")
    json.dump({"pages": len(pages), "qa": len(qa),
               "hit_at": {f"hit@{k}": round(100*hits[k]/len(qa), 2) for k in KS},
               "avg_latency_ms": round(1000*dt/len(qa), 1)},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("saved:", out)


if __name__ == "__main__":
    main()
