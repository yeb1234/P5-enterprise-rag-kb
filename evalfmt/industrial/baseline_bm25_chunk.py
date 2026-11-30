"""粒度消融：页级 vs chunk 级 BM25。

为什么先做这一步再上向量：
页级 top-20 ≈ 34KB 文本，既喂不进模型，也无法判断「向量到底有没有用」——
如果换成 800 字符的 chunk 后 BM25 就追平了，那说明瓶颈在粒度，不在语义召回。
把变量先拆开，后面接 bge-m3 的增益才归因得清楚。

chunk 规则：
- 按 Markdown 段落边界累加到 ~800 字符，超长段落硬切；
- 相邻 chunk 重叠 100 字符，避免答案句被切断；
- 每个 chunk 记住自己的 page_id，命中即可回算页级指标。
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
CHUNK_CHARS = 800
OVERLAP = 100


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def tokenize(text: str) -> list[str]:
    return TOKEN.findall((text or "").lower())


def split_chunks(md: str, size: int = CHUNK_CHARS, overlap: int = OVERLAP) -> list[str]:
    paras = [p for p in re.split(r"\n\s*\n", md) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        p = p.strip()
        if not p:
            continue
        while len(p) > size:                      # 超长段落（表格）硬切
            room = size - len(cur)
            if room > 200:
                cur += ("\n\n" if cur else "") + p[:room]
                p = p[room:]
            chunks.append(cur.strip())
            cur = p[-overlap:] if overlap else ""
            p = p
            break
        if len(cur) + len(p) + 2 <= size:
            cur = (cur + "\n\n" + p) if cur else p
        else:
            chunks.append(cur.strip())
            cur = (cur[-overlap:] + "\n\n" + p) if overlap else p
    if cur.strip():
        chunks.append(cur.strip())
    return [c for c in chunks if len(c) >= 80]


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
        return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_k]


def stem_of(q: str) -> str:
    i = q.find("Options:")
    return (q[:i] if i >= 0 else q).strip()


def main() -> None:
    pages = [json.loads(l) for l in
             open(os.path.join(DATA, "corpus_pages_clean.jsonl"), encoding="utf-8")]
    qa = [json.loads(l) for l in
          open(os.path.join(DATA, "qa_test_pana_v1.jsonl"), encoding="utf-8")]

    # 页级大串，用于 gold 反查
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

    chunks, owner = [], []
    for pg in pages:
        for c in split_chunks(pg["md_content"]):
            chunks.append(c)
            owner.append(pg["page_id"])
    lens = sorted(len(c) for c in chunks)
    print(f"pages={len(pages)}  chunks={len(chunks)}  "
          f"median={lens[len(lens)//2]}  p90={lens[int(len(lens)*.9)]}")

    t0 = time.perf_counter()
    bm = BM25(chunks)
    print(f"index built {time.perf_counter()-t0:.1f}s")

    KS = (1, 3, 5, 10, 20)
    hit = {k: 0 for k in KS}
    t0 = time.perf_counter()
    for i, r in enumerate(qa):
        ranked = bm.search(stem_of(r["question"]), top_k=max(KS))
        pages_k = [owner[d] for d, _ in ranked]
        for k in KS:
            hit[k] += bool(set(pages_k[:k]) & gold[i])
    dt = time.perf_counter() - t0

    print("\n=== BM25 chunk 级（%d 字符，overlap %d）===" % (CHUNK_CHARS, OVERLAP))
    for k in KS:
        print(f"  Hit@{k:<3} {100*hit[k]/len(qa):5.1f}%")
    print(f"avg latency: {1000*dt/len(qa):.0f} ms/query")
    print("\n对照（页级）: H@1 24.9%  H@5 48.0%  H@10 60.3%  H@20 64.2%")

    json.dump({"chunks": len(chunks), "chunk_chars": CHUNK_CHARS,
               "hit_at": {f"hit@{k}": round(100*hit[k]/len(qa), 2) for k in KS},
               "avg_latency_ms": round(1000*dt/len(qa), 1)},
              open(os.path.join(DATA, "baseline_bm25_chunk.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
