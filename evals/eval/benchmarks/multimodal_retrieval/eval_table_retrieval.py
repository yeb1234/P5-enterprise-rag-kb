"""表格结构化检索：页级块 vs 表级块，以及两路 RRF 融合（页级口径）。

    python evals/eval/benchmarks/multimodal_retrieval/eval_table_retrieval.py --tag bge-m3

回答一个问题：把「一张表」当检索单元，能不能比 800 字符窗口更准？
输出 results/table_retrieval[_tag].json + 控制台表。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"
KS = (1, 3, 5, 10, 20)


def load_page_index(tag: str):
    chunks = [json.loads(x) for x in (DATA / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    if tag == "bge-m3":
        prog = json.loads((DATA / "embed_progress.json").read_text(encoding="utf-8"))
        V = np.memmap(DATA / "chunk_vectors.npy", dtype="float32", mode="r",
                      shape=(int(prog["done"]), int(prog["dim"])))
        q = np.load(DATA / "query_vectors.npy")
    else:
        V = np.load(DATA / f"vec_{tag}_chunks.npy", mmap_mode="r")
        q = np.load(DATA / f"vec_{tag}_queries.npy")
    return [c["page_id"] for c in chunks], V, q


def load_table_index(tag: str):
    chunks = [json.loads(x) for x in (DATA / "table_chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    T = np.load(DATA / f"table_vectors_{tag}.npy", mmap_mode="r")
    assert T.shape[0] == len(chunks), f"表向量 {T.shape[0]} != 表块 {len(chunks)}"
    return [c["page_id"] for c in chunks], T


def hit(order, gold, k):
    return bool(set(order[:k]) & gold)


def mrr(order, gold):
    for i, p in enumerate(order, 1):
        if p in gold:
            return 1 / i
    return 0.0


def rank_pages(sims: np.ndarray, owner: list[str], topn: int) -> list[str]:
    idx = np.argpartition(-sims, min(topn, len(sims) - 1))[:topn]
    idx = idx[np.argsort(-sims[idx])]
    return [owner[i] for i in idx]


def rrf(a: list[str], b: list[str], k: int = 60) -> list[str]:
    score: dict[str, float] = {}
    for lst in (a, b):
        for rank, pid in enumerate(lst, 1):
            score[pid] = score.get(pid, 0.0) + 1.0 / (k + rank)
    return [p for p, _ in sorted(score.items(), key=lambda kv: -kv[1])]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="bge-m3")
    ap.add_argument("--topn", type=int, default=50)
    args = ap.parse_args()

    rows = [json.loads(x) for x in (HERE / "data" / "strata_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    page_owner, V, Q = load_page_index(args.tag)
    tbl_owner, T = load_table_index(args.tag)
    Vn = V / (np.linalg.norm(V, axis=1, keepdims=True) + 1e-9)
    Tn = T / (np.linalg.norm(T, axis=1, keepdims=True) + 1e-9)

    out = []
    for r in rows:
        q = Q[r["index"]]
        q = q / (np.linalg.norm(q) + 1e-9)
        page_rank = rank_pages(Vn @ q, page_owner, args.topn)
        # 表级：按每张表的相似度排序，再折叠成页（同页取最高名次）
        t_idx = np.argpartition(-(Tn @ q), args.topn)[:args.topn]
        t_idx = t_idx[np.argsort(-(Tn @ q)[t_idx])]
        seen, table_page_rank = set(), []
        for i in t_idx:
            p = tbl_owner[i]
            if p not in seen:
                seen.add(p)
                table_page_rank.append(p)
        gold = set(r["gold_pages"])
        out.append({
            "qid": r["qid"], "stratum": r["stratum"], "gold": sorted(gold),
            "page": page_rank[:20], "table": table_page_rank[:20],
            "rrf": rrf(page_rank, table_page_rank)[:20],
        })

    def agg(sel, key):
        if not sel:
            return None
        d = {"n": len(sel)}
        for k in KS:
            d[f"H@{k}"] = round(sum(hit(x[key], set(x["gold"]), k) for x in sel) / len(sel), 4)
        d["MRR"] = round(sum(mrr(x[key], set(x["gold"])) for x in sel) / len(sel), 4)
        return d

    result = {
        "tag": args.tag,
        "by_stratum": {s: {k: agg([x for x in out if x["stratum"] == s], k) for k in ("page", "table", "rrf")}
                       for s in ("T", "P", "I", "H")},
        "overall": {k: agg(out, k) for k in ("page", "table", "rrf")},
    }
    res = HERE / "results"
    res.mkdir(exist_ok=True)
    name = "table_retrieval.json" if args.tag == "bge-m3" else f"table_retrieval_{args.tag}.json"
    (res / name).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"tag={args.tag}  queries={len(rows)}  topn={args.topn}\n")
    print("| 分层 | n | 页级 H@1 | H@5 | H@10 | 表级 H@1 | H@5 | H@10 | RRF H@1 | H@5 | H@10 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for s, d in result["by_stratum"].items():
        if not d["page"]:
            continue
        p, t, f = d["page"], d["table"], d["rrf"]
        print(f"| {s} | {p['n']} | {p['H@1']:.3f} | {p['H@5']:.3f} | {p['H@10']:.3f} | "
              f"{t['H@1']:.3f} | {t['H@5']:.3f} | {t['H@10']:.3f} | "
              f"{f['H@1']:.3f} | {f['H@5']:.3f} | {f['H@10']:.3f} |")
    p, t, f = result["overall"]["page"], result["overall"]["table"], result["overall"]["rrf"]
    print(f"| 全部 | {p['n']} | {p['H@1']:.3f} | {p['H@5']:.3f} | {p['H@10']:.3f} | "
          f"{t['H@1']:.3f} | {t['H@5']:.3f} | {t['H@10']:.3f} | "
          f"{f['H@1']:.3f} | {f['H@5']:.3f} | {f['H@10']:.3f} |")
    print(f"\n写出 results/{name}")


if __name__ == "__main__":
    main()
