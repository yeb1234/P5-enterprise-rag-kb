"""汇总 FailureSensorIQ 小样本各次运行，输出对比表（markdown ready）。

    python evals/eval/benchmarks/failuresensor_iq/analyze.py
"""
from __future__ import annotations

import json
import random
import re
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
RES = HERE / "results"
DATA = HERE / "data"

NEG = re.compile(r"\b(not|irrelevant|insignificant|least|except|shouldn't)\b", re.I)


def qmap() -> dict[str, str]:
    out: dict[str, str] = {}
    for f in ("fsiq_sample_v1.jsonl", "fsiq_sample_v1_10opt.jsonl"):
        p = DATA / f
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                out[row["id"]] = row["question"]
    return out


QUESTIONS = qmap()


def load(tag: str):
    s = RES / f"{tag}.summary.json"
    r = RES / f"{tag}.jsonl"
    if not s.exists() or not r.exists():
        return None, None
    return json.loads(s.read_text(encoding="utf-8")), [
        json.loads(x) for x in r.read_text(encoding="utf-8").splitlines() if x.strip()
    ]


def is_neg(rid: str) -> bool:
    return bool(NEG.search(QUESTIONS.get(rid, "")))


def pairable(a_rows, b_rows):
    am = {r["id"]: r for r in a_rows}
    bm = {r["id"]: r for r in b_rows}
    ids = sorted(set(am) & set(bm))
    return [(am[i], bm[i]) for i in ids]


def boot_diff(pairs, seed=11, n=2000):
    diffs = [int(b["exact"]) - int(a["exact"]) for a, b in pairs]
    if not diffs:
        return None
    rng = random.Random(seed)
    k = len(diffs)
    means = sorted(sum(rng.choice(diffs) for _ in range(k)) / k for _ in range(n))
    return {
        "n": k,
        "delta": round(sum(diffs) / k, 4),
        "ci95": [round(means[int(0.025 * n)], 4), round(means[int(0.975 * n) - 1], 4)],
        "win": sum(1 for d in diffs if d > 0),
        "lose": sum(1 for d in diffs if d < 0),
    }


def main() -> None:
    tags = sorted(p.stem.replace(".summary", "") for p in RES.glob("*.summary.json"))
    print("| 运行 | 模型 | n | exact | F1 | 过度选择 | 空答 | 错误 | p50 ms |")
    print("|---|---|---|---|---|---|---|---|---|")
    for t in tags:
        s, _ = load(t)
        if not s:
            continue
        o = s["overall"]
        print(
            f"| {t} | {s['model_id']} | {o['n']} | {o['exact']:.3f} | {o['f1']:.3f} | "
            f"{o['over_select']:.1%} | {o['empty']:.1%} | {o['errors']} | {o['latency_p50_ms']:.0f} |"
        )

    print("\n### single / multi 拆分")
    print("| 运行 | 类别 | n | exact | F1 | 过度选择 | 空答 |")
    print("|---|---|---|---|---|---|---|")
    for t in tags:
        s, _ = load(t)
        if not s:
            continue
        for k, v in s["by_kind"].items():
            if v:
                print(f"| {t} | {k} | {v['n']} | {v['exact']:.3f} | {v['f1']:.3f} | {v['over_select']:.1%} | {v['empty']:.1%} |")

    print("\n### 否定式提问（not / irrelevant / insignificant…）")
    print("| 运行 | 正向 n | 正向 exact | 否定 n | 否定 exact |")
    print("|---|---|---|---|---|")
    for t in tags:
        _, rows = load(t)
        if not rows:
            continue
        pos = [r for r in rows if not is_neg(r["id"])]
        neg = [r for r in rows if is_neg(r["id"])]
        pf = f"{sum(r['exact'] for r in pos) / len(pos):.3f}" if pos else "-"
        nf = f"{sum(r['exact'] for r in neg) / len(neg):.3f}" if neg else "-"
        print(f"| {t} | {len(pos)} | {pf} | {len(neg)} | {nf} |")

    print("\n### 配对差异（exact match，bootstrap 95% CI）")
    base = "gw-off-n124"
    _, b_rows = load(base)
    if b_rows:
        for t in tags:
            if t == base:
                continue
            _, rows = load(t)
            if not rows:
                continue
            d = boot_diff(pairable(b_rows, rows))
            if d:
                print(f"- {t} vs {base}: n={d['n']} Δexact={d['delta']:+.3f} CI={d['ci95']} 胜{d['win']}/负{d['lose']}")

    print("\n### 选择条数分布")
    for t in tags:
        _, rows = load(t)
        if rows:
            print(f"- {t}: {dict(sorted(Counter(len(r['pred']) for r in rows).items()))}")

    print("\n### 按资产（single exact）")
    for t in tags:
        _, rows = load(t)
        if not rows:
            continue
        s = [r for r in rows if r["kind"] == "single"]
        if not s:
            continue
        buckets: dict[str, list[int]] = {}
        for r in s:
            buckets.setdefault(r["asset"], []).append(int(r["exact"]))
        cells = ", ".join(f"{a}={sum(v) / len(v):.2f}({len(v)})" for a, v in sorted(buckets.items()))
        print(f"- {t}: {cells}")


if __name__ == "__main__":
    main()
