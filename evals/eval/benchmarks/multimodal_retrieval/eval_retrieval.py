"""分层检索准确率：按模态/难度切片，向量 vs 向量+重排。

    python evals/eval/benchmarks/multimodal_retrieval/eval_retrieval.py
    python evals/eval/benchmarks/multimodal_retrieval/eval_retrieval.py --tag qwen3-8b   # 换模型 A/B

产出：results/retrieval_strata.json（tag=bge-m3）或 results/retrieval_strata_<tag>.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"

KS = (1, 3, 5, 10, 20)


def load_chunks(tag: str):
    chunks = [json.loads(x) for x in (DATA / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    if tag == "bge-m3":
        prog = json.loads((DATA / "embed_progress.json").read_text(encoding="utf-8"))
        n, dim = int(prog["done"]), int(prog["dim"])
        vecs = np.memmap(DATA / "chunk_vectors.npy", dtype="float32", mode="r", shape=(n, dim))
    else:
        p = DATA / f"vec_{tag}_chunks.npy"
        vecs = np.load(p, mmap_mode="r")
    return chunks, vecs


def load_queries(tag: str) -> np.ndarray:
    if tag == "bge-m3":
        return np.load(DATA / "query_vectors.npy")
    return np.load(DATA / f"vec_{tag}_queries.npy")


def hit_at(order: list[str], gold: set[str], k: int) -> bool:
    return bool(set(order[:k]) & gold)


def rr(order: list[str], gold: set[str]) -> float:
    for i, p in enumerate(order, 1):
        if p in gold:
            return 1.0 / i
    return 0.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="bge-m3", help="bge-m3 或 embed_alt.py 产出的 tag，如 qwen3-8b")
    args = ap.parse_args()
    tag = args.tag

    rows = [json.loads(x) for x in (HERE / "data" / "strata_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    chunks, vecs = load_chunks(tag)
    qv = load_queries(tag)
    assert qv.shape[0] >= max(r["index"] for r in rows) + 1, "query vectors 与题号不匹配"

    owner = [c["page_id"] for c in chunks]
    V = np.asarray(vecs)
    V = V / (np.linalg.norm(V, axis=1, keepdims=True) + 1e-9)

    # 缓存的重排结果（页级顺序）——只对 bge-m3 候选有效，换模型后不能复用
    rerank = {}
    p = DATA / "rerank_orders.jsonl"
    if tag == "bge-m3" and p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            d = json.loads(line)
            rerank[int(d["i"])] = d["order"]

    t0 = time.perf_counter()
    out = []
    for r in rows:
        q = qv[r["index"]]
        q = q / (np.linalg.norm(q) + 1e-9)
        sims = V @ q
        top = np.argpartition(-sims, max(KS))[: max(KS)]
        top = top[np.argsort(-sims[top])]
        vec_pages = [owner[j] for j in top]
        gold = set(r["gold_pages"])
        rr_order = rerank.get(r["index"], [])
        out.append(
            {
                **{k: r[k] for k in ("qid", "index", "stratum", "difficulty", "n_gold_pages", "gold_chars_max")},
                "gold": sorted(gold),
                "vec_pages": vec_pages,
                "rr_pages": rr_order[:20],
                "vec": {f"H@{k}": hit_at(vec_pages, gold, k) for k in KS},
                "vec_rr": round(rr(vec_pages, gold), 4),
                "rr": {f"H@{k}": hit_at(rr_order, gold, k) for k in KS} if rr_order else None,
                "rr_rr": round(rr(rr_order, gold), 4) if rr_order else None,
            }
        )
    dt = time.perf_counter() - t0

    def agg(sel, key):
        if not sel:
            return None
        d = {"n": len(sel)}
        for k in KS:
            d[f"H@{k}"] = round(sum(1 for x in sel if x[key][f"H@{k}"]) / len(sel), 4)
        d["MRR"] = round(sum(x[key.replace("vec", "vec_rr") if key == "vec" else "rr_rr"] for x in sel) / len(sel), 4)
        return d

    by_stratum = {s: {"vector": agg([x for x in out if x["stratum"] == s], "vec"),
                      "vector+rerank": agg([x for x in out if x["stratum"] == s and x["rr"]], "rr")}
                  for s in ("T", "P", "I", "H")}
    overall = {"vector": agg(out, "vec"), "vector+rerank": agg([x for x in out if x["rr"]], "rr")}

    print(f"检索耗时 {dt:.1f}s / {len(rows)} 题（{(dt/len(rows))*1000:.1f} ms/题，含全量打分）\n")
    print("| 分层 | n | 向量 H@1 | H@5 | H@10 | MRR | +重排 H@1 | H@5 | H@10 | MRR |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for s, d in by_stratum.items():
        v, rr_ = d["vector"], d["vector+rerank"]
        if not v:
            continue
        if rr_:
            print(f"| {s} | {v['n']} | {v['H@1']:.3f} | {v['H@5']:.3f} | {v['H@10']:.3f} | {v['MRR']:.3f} | "
                  f"{rr_['H@1']:.3f} | {rr_['H@5']:.3f} | {rr_['H@10']:.3f} | {rr_['MRR']:.3f} |")
        else:
            print(f"| {s} | {v['n']} | {v['H@1']:.3f} | {v['H@5']:.3f} | {v['H@10']:.3f} | {v['MRR']:.3f} | - | - | - | - |")
    v, rr_ = overall["vector"], overall["vector+rerank"]
    if rr_:
        print(f"| 全部 | {v['n']} | {v['H@1']:.3f} | {v['H@5']:.3f} | {v['H@10']:.3f} | {v['MRR']:.3f} | "
              f"{rr_['H@1']:.3f} | {rr_['H@5']:.3f} | {rr_['H@10']:.3f} | {rr_['MRR']:.3f} |")
    else:
        print(f"| 全部 | {v['n']} | {v['H@1']:.3f} | {v['H@5']:.3f} | {v['H@10']:.3f} | {v['MRR']:.3f} | - | - | - | - |")

    res = HERE / "results"
    res.mkdir(exist_ok=True)
    out_name = "retrieval_strata.json" if tag == "bge-m3" else f"retrieval_strata_{tag}.json"
    detail_name = "retrieval_strata_detail.jsonl" if tag == "bge-m3" else f"retrieval_strata_detail_{tag}.jsonl"
    (res / out_name).write_text(
        json.dumps({"tag": tag, "by_stratum": by_stratum, "overall": overall,
                    "latency_ms_per_q": round(dt / len(rows) * 1000, 1)},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (res / detail_name).write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in out) + "\n", encoding="utf-8"
    )
    print(f"\n写出 results/{out_name}")


if __name__ == "__main__":
    main()
