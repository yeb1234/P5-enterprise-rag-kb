"""本地 LLM（qwen4-35b-a3b-compact / Strata）参数收敛网格。

只临时改内存里的 `local-a3b-strata` 档案，不改数据库、不碰 cloud-flash 外部档；
每个候选跑完整 18 题端到端（检索 + 本地生成），结果写 JSONL 供报告汇总。

候选（对应旧 2026-12-15 网格，这次换 RX 7800 XT + 硅基流动 embedding/rerank 复测）：
- base_k3_1800_t300：现行档（top_k=3 / 1800·800 / 300 token）
- tight_k3_1200_t300：更省上下文档（1200·600），验证是否会丢激光参数事实
- wide_k3_2400_t300：更宽单条/总预算（2400·1000）
- k4_1800_t300：多召回一条
- k4_wide_t300：多召回 + 宽上下文
- k4_wide_t400：多召回 + 宽上下文 + 400 token（验证 300 是否触顶）
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
import traceback

from scripts_eval_stack_combo import ITEMS, _stat_row, run_one
from webapp import providers, settings

CANDIDATES = [
    ("base_k3_1800_t300", {"top_k": 3, "ctx_total_chars": 1800, "ctx_item_chars": 800, "max_tokens": 300}),
    ("tight_k3_1200_t300", {"top_k": 3, "ctx_total_chars": 1200, "ctx_item_chars": 600, "max_tokens": 300}),
    ("wide_k3_2400_t300", {"top_k": 3, "ctx_total_chars": 2400, "ctx_item_chars": 1000, "max_tokens": 300}),
    ("k4_1800_t300", {"top_k": 4, "ctx_total_chars": 1800, "ctx_item_chars": 800, "max_tokens": 300}),
    ("k4_wide_t300", {"top_k": 4, "ctx_total_chars": 2400, "ctx_item_chars": 1000, "max_tokens": 300}),
    ("k4_wide_t400", {"top_k": 4, "ctx_total_chars": 2400, "ctx_item_chars": 1000, "max_tokens": 400}),
]


def summarize(rows: list[dict], name: str) -> dict:
    ok = [r for r in rows if "error" not in r]
    ans = [r for r in ok if r["kind"] == "answerable"]
    un = [r for r in ok if r["kind"] == "unanswerable"]
    tr = [r for r in ok if r["kind"] == "trap"]
    q07 = next((r for r in ok if r["id"] == "q07"), {})
    q09 = next((r for r in ok if r["id"] == "q09"), {})
    return {
        "candidate": name,
        "n": len(rows),
        "errors": len(rows) - len(ok),
        "ans_n": len(ans),
        "ans_gold": sum(1 for r in ans if r["gold_hit"]),
        "ans_must": sum(1 for r in ans if r["must_pass"]),
        "ans_cite": sum(1 for r in ans if r["citation_ok"]),
        "un_n": len(un),
        "un_refusal": sum(1 for r in un if r["refusal"]),
        "trap_must": sum(1 for r in tr if r["must_pass"]),
        "trap_n": len(tr),
        "trap_gold": sum(1 for r in tr if r["gold_hit"]),
        "q07_gold": q07.get("gold_hit"),
        "q07_must": q07.get("must_pass"),
        "q07_retrieved": q07.get("retrieved"),
        "q09_must": q09.get("must_pass"),
        "retrieval": _stat_row([r.get("retrieval_ms") for r in ok]),
        "ttft": _stat_row([r.get("ttft_ms") for r in ok]),
        "total": _stat_row([r.get("total_ms") for r in ok]),
        "prompt_tokens": _stat_row([r.get("prompt_tokens") for r in ok]),
        "completion_tokens": _stat_row([r.get("completion_tokens") for r in ok]),
        "tps": _stat_row([r.get("tok_per_s") for r in ok]),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/p5_tune.jsonl")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--skip-warmup", action="store_true")
    args = ap.parse_args()

    orig = dict(settings.RETRIEVAL_PROFILES["local-a3b-strata"])
    items = ITEMS[:args.limit] if args.limit else ITEMS
    summaries: list[dict] = []

    try:
        if not args.skip_warmup:
            settings.RETRIEVAL_PROFILES["local-a3b-strata"] = {
                **orig,
                **CANDIDATES[0][1],
                "params_version": f"rp-local-a3b-strata@2026.12.17-tune-{CANDIDATES[0][0]}",
            }
            prof0 = settings.effective_profile(settings.get_all())
            try:
                run_one(items[0], prof0)
                print("[warmup] done（不计入统计）", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[warmup] failed: {exc}", flush=True)

        with open(args.out, "w", encoding="utf-8") as fh:
            for name, patch in CANDIDATES:
                settings.RETRIEVAL_PROFILES["local-a3b-strata"] = {
                    **orig, **patch,
                    "params_version": f"rp-local-a3b-strata@2026.12.17-tune-{name}",
                }
                prof = settings.effective_profile(settings.get_all())
                print(
                    f"\n=== {name}: top_k={prof['top_k']} ctx={prof['ctx_total_chars']}/{prof['ctx_item_chars']} "
                    f"max_tokens={prof['max_tokens']}",
                    flush=True,
                )
                # 每个候选单独清空 query embedding 缓存，避免后跑的候选吃缓存少算延迟
                try:
                    providers.QUERY_VEC_CACHE.clear()
                except Exception:
                    pass
                rows = []
                t0 = time.perf_counter()
                for item in items:
                    try:
                        row = run_one(item, prof)
                    except Exception as exc:  # noqa: BLE001
                        row = {
                            "id": item["id"], "kind": item["kind"], "q": item["q"],
                            "error": f"{type(exc).__name__}: {exc}",
                            "trace": traceback.format_exc()[-800:],
                        }
                    row["candidate"] = name
                    row["candidate_params"] = patch
                    rows.append(row)
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    fh.flush()
                    if "error" in row:
                        print(f"  [run] {row['id']} ERROR {row['error']}", flush=True)
                    else:
                        print(
                            f"  [run] {row['id']} gold={row['gold_hit']} must={row['must_pass']} "
                            f"reject={row['refusal']} cite={row['citation_ok']} "
                            f"ttft={row['ttft_ms']} total={row['total_ms']} tok={row['completion_tokens']} "
                            f"{row['tok_per_s']}t/s",
                            flush=True,
                        )
                s = summarize(rows, name)
                s["wall_s"] = round(time.perf_counter() - t0, 1)
                summaries.append(s)
                print(
                    f"[sum] {name} ans gold={s['ans_gold']}/{s['ans_n']} must={s['ans_must']}/{s['ans_n']} "
                    f"cite={s['ans_cite']}/{s['ans_n']} un_refusal={s['un_refusal']}/{s['un_n']} "
                    f"trap={s['trap_must']}/{s['trap_n']} "
                    f"q07 gold={s['q07_gold']} must={s['q07_must']} q09 must={s['q09_must']} "
                    f"ttft_p50={s['ttft'].get('p50')} total_p50={s['total'].get('p50')} "
                    f"tps_p50={s['tps'].get('p50')} wall={s['wall_s']}s",
                    flush=True,
                )
    finally:
        settings.RETRIEVAL_PROFILES["local-a3b-strata"] = orig

    print("\n=== 收敛汇总（18 题端到端）", flush=True)
    print(
        f"{'candidate':22s} {'gold':>5s} {'must':>5s} {'cite':>5s} {'ref':>4s} {'trap':>4s} "
        f"{'q07g':>5s} {'q09m':>5s} {'ttft50':>7s} {'tot50':>7s} {'tps50':>6s} "
        f"{'prompt50':>8s} {'comp50':>6s} {'compMax':>7s}",
        flush=True,
    )
    for s in summaries:
        print(
            f"{s['candidate']:22s} {s['ans_gold']:>2d}/{s['ans_n']:<2d} {s['ans_must']:>2d}/{s['ans_n']:<2d} "
            f"{s['ans_cite']:>2d}/{s['ans_n']:<2d} {s['un_refusal']:>2d}/{s['un_n']:<2d} {s['trap_must']:>2d}/2  "
            f"{str(s['q07_gold']):>5s} {str(s['q09_must']):>5s} "
            f"{s['ttft'].get('p50', 0):>7.0f} {s['total'].get('p50', 0):>7.0f} {s['tps'].get('p50', 0):>6.1f} "
            f"{s['prompt_tokens'].get('p50', 0):>8.0f} {s['completion_tokens'].get('p50', 0):>6.0f} "
            f"{s['completion_tokens'].get('max', 0):>7.0f}",
            flush=True,
        )
    with open(args.out + ".summary.json", "w", encoding="utf-8") as fh:
        json.dump(summaries, fh, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())