"""两组答题结果配对比较（同一批题、同一检索，只改证据打包）。

    python evals/eval/benchmarks/multimodal_retrieval/compare_gen.py --a n305-plain --b n305-table
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"


def load(tag: str) -> dict[int, dict]:
    rows = [json.loads(x) for x in (RES / f"{tag}.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    return {r["index"]: r for r in rows}


def mcnemar(b: int, c: int) -> float:
    if b + c == 0:
        return 1.0
    z = max(0.0, abs(b - c) - 1) / math.sqrt(b + c)
    return round(math.erfc(z / math.sqrt(2)), 4)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True)
    ap.add_argument("--b", required=True)
    args = ap.parse_args()
    A, B = load(args.a), load(args.b)
    # 只比两边都成功的题：网关 429 会污染准确率
    common = sorted(i for i in set(A) & set(B) if not A[i]["error"] and not B[i]["error"])
    print(f"{args.a} vs {args.b}  配对题数={len(common)}（已剔除任一侧报错的题）\n")
    print(f"| 分层 | n | {args.a} | {args.b} | Δ | 命中后答对 {args.a} | {args.b} | McNemar p |")
    print("|---|---|---|---|---|---|---|---|")

    def block(sel):
        a = sum(A[i]["exact"] for i in sel) / len(sel)
        b = sum(B[i]["exact"] for i in sel) / len(sel)
        ah = [A[i] for i in sel if A[i]["evidence_hit"]]
        bh = [B[i] for i in sel if B[i]["evidence_hit"]]
        agh = sum(x["exact"] for x in ah) / len(ah) if ah else 0
        bgh = sum(x["exact"] for x in bh) / len(bh) if bh else 0
        nb = sum(1 for i in sel if B[i]["exact"] and not A[i]["exact"])
        nc = sum(1 for i in sel if A[i]["exact"] and not B[i]["exact"])
        return a, b, agh, bgh, mcnemar(nb, nc), nb, nc

    for s in ("T", "P", "I", "H", "ALL"):
        sel = common if s == "ALL" else [i for i in common if A[i]["stratum"] == s]
        if not sel:
            continue
        a, b, agh, bgh, p, nb, nc = block(sel)
        print(f"| {s} | {len(sel)} | {a:.3f} | {b:.3f} | {b-a:+.3f} | {agh:.3f} | {bgh:.3f} | {p}{'*' if p < 0.05 else ''} |")
    print("\n* p<0.05；组内 b 独赢 / a 独赢的题数用于 McNemar，明细见两个 jsonl 的 exact 字段。")


if __name__ == "__main__":
    main()
