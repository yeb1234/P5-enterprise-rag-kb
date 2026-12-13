"""两个模型/两套切分的检索结果配对比较（同一批题）。

    python evals/eval/benchmarks/multimodal_retrieval/compare_retrieval.py --a bge-m3 --b qwen3-8b

读 results/retrieval_strata_detail*.jsonl，输出 H@1/H@10/MRR 与 McNemar 检验。
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"


def load(tag: str) -> dict[int, dict]:
    name = "retrieval_strata_detail.jsonl" if tag == "bge-m3" else f"retrieval_strata_detail_{tag}.jsonl"
    rows = [json.loads(x) for x in (RES / name).read_text(encoding="utf-8").splitlines() if x.strip()]
    return {r["index"]: r for r in rows}


def hit(order: list[str], gold: set[str], k: int) -> bool:
    return bool(set(order[:k]) & gold)


def mrr(order: list[str], gold: set[str]) -> float:
    for i, p in enumerate(order, 1):
        if p in gold:
            return 1 / i
    return 0.0


def mcnemar(b: int, c: int) -> float:
    """H0: 两种方法错误率相同。b/c 是 discordant 对数，正态近似。"""
    if b + c == 0:
        return 1.0
    z = max(0.0, abs(b - c) - 1) / math.sqrt(b + c)
    return round(math.erfc(z / math.sqrt(2)), 4)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", default="bge-m3")
    ap.add_argument("--b", required=True)
    args = ap.parse_args()
    A, B = load(args.a), load(args.b)
    common = sorted(set(A) & set(B))
    print(f"{args.a} vs {args.b}  配对题数={len(common)}\n")
    print(f"| 分层 | n | {args.a} H@1 | {args.b} H@1 | Δ | {args.a} H@10 | {args.b} H@10 | Δ | McNemar p |")
    print("|---|---|---|---|---|---|---|---|---|")

    def block(sel):
        a1 = sum(hit(A[i]["vec_pages"], set(A[i]["gold"]), 1) for i in sel) / len(sel)
        b1 = sum(hit(B[i]["vec_pages"], set(B[i]["gold"]), 1) for i in sel) / len(sel)
        a10 = sum(hit(A[i]["vec_pages"], set(A[i]["gold"]), 10) for i in sel) / len(sel)
        b10 = sum(hit(B[i]["vec_pages"], set(B[i]["gold"]), 10) for i in sel) / len(sel)
        b = sum(1 for i in sel if hit(B[i]["vec_pages"], set(B[i]["gold"]), 1) and not hit(A[i]["vec_pages"], set(A[i]["gold"]), 1))
        c = sum(1 for i in sel if hit(A[i]["vec_pages"], set(A[i]["gold"]), 1) and not hit(B[i]["vec_pages"], set(B[i]["gold"]), 1))
        return a1, b1, a10, b10, mcnemar(b, c), b, c

    for s in ("T", "P", "I", "H", "ALL"):
        sel = common if s == "ALL" else [i for i in common if A[i]["stratum"] == s]
        if not sel:
            continue
        a1, b1, a10, b10, p, b, c = block(sel)
        star = "*" if p < 0.05 else ""
        print(f"| {s} | {len(sel)} | {a1:.3f} | {b1:.3f} | {b1-a1:+.3f} | {a10:.3f} | {b10:.3f} | {b10-a10:+.3f} | {p}{star} |")
    print("\n* p<0.05；b/c 为 B 独赢 / A 独赢的题数（McNemar 用的就是这两个数）。")


if __name__ == "__main__":
    main()
