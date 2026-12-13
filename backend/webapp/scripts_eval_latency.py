"""延迟对比：在**交替顺序**下测 base / wide / wide0，避开 KV 缓存冷热造成的假差异。

背景：2026-12-13 第一轮扫参按「配置跑完整批」执行，后跑的 temp0 首字只有 1.7–3 秒，
先跑的 base 要 5–10 秒。差异来自 LM Studio 的系统提示前缀缓存逐步预热，不是参数本身。
所以延迟必须交替测：每一轮把配置顺序轮转一次，丢掉第 1 轮（预热），取后两轮中位数。

用法：
    docker exec -e PYTHONPATH=/app/backend:/app/agent/retriever kb-webapp \
        python /app/scripts_eval_latency.py --out /app/eval_latency.jsonl
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time

from scripts_eval_local_llm import CONFIGS, ITEMS, apply, run_one

CONFIG_NAMES = ["base", "wide", "wide0"]
QUESTION_IDS = ["q01", "q06", "q09", "q11", "q13"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--out", default="/app/eval_latency.jsonl")
    args = ap.parse_args()

    items = {i["id"]: i for i in ITEMS if i["id"] in QUESTION_IDS}
    rows = []
    with open(args.out, "w", encoding="utf-8") as f:
        for rnd in range(1, args.rounds + 1):
            order = CONFIG_NAMES[rnd % len(CONFIG_NAMES):] + CONFIG_NAMES[: rnd % len(CONFIG_NAMES)]
            for qid in QUESTION_IDS:
                for name in order:
                    cfg = apply(CONFIGS[name])
                    row = run_one(items[qid], {"label": name, **cfg})
                    row["round"] = rnd
                    rows.append(row)
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    f.flush()
                    print(f"[lat] r{rnd} {qid} {name} ttft={row['ttft_ms']} total={row['total_ms']} "
                          f"tok={row['completion_tokens']} {row['tok_per_s']}t/s", flush=True)

    # 只统计第 2 轮及以后：第 1 轮当预热
    warm = [r for r in rows if r["round"] >= 2 and "error" not in r]
    print("\n| 配置 | 首字中位 | 总耗时中位 | tok/s 中位 | 样本 |")
    print("|---|---|---|---|---|")
    for name in CONFIG_NAMES:
        rs = [r for r in warm if r["config"] == name]
        if not rs:
            continue
        print(f"| {name} | {st.median([r['ttft_ms'] for r in rs]):.0f}ms | "
              f"{st.median([r['total_ms'] for r in rs]):.0f}ms | "
              f"{st.median([r['tok_per_s'] for r in rs]):.2f} | {len(rs)} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
