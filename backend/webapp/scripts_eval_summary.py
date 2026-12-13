"""把 scripts_eval_local_llm.py 产出的 JSONL 汇总成表（纯标准库，可跑在宿主机）。

用法：
    python backend/webapp/scripts_eval_summary.py eval_base.jsonl eval_wide.jsonl ...
"""
from __future__ import annotations

import json
import statistics as st
import sys
from collections import defaultdict


def pct(a: float | None) -> str:
    return "—" if a is None else f"{a * 100:.0f}%"


def agg(rows: list[dict]) -> dict:
    ans = [r for r in rows if r.get("kind") == "answerable" and "error" not in r]
    una = [r for r in rows if r.get("kind") == "unanswerable" and "error" not in r]
    trap = [r for r in rows if r.get("kind") == "trap" and "error" not in r]
    ok = [r for r in rows if "error" not in r]
    must_total = sum(len(r["must_hits"]) for r in ans)
    must_hit = sum(sum(r["must_hits"]) for r in ans)
    totals = sorted(r["total_ms"] for r in ok)
    return {
        "n": len(ok),
        "errors": len(rows) - len(ok),
        "gold": sum(r["gold_hit"] for r in ans) / len(ans) if ans else None,
        "must_pass": sum(bool(r["must_pass"]) for r in ans) / len(ans) if ans else None,
        "must_fact": must_hit / must_total if must_total else None,
        "cite": sum(r["citation_ok"] for r in ans) / len(ans) if ans else None,
        "wrong_refusal": sum(r["refusal"] for r in ans) / len(ans) if ans else None,
        "una_refusal": sum(r["refusal"] for r in una) / len(una) if una else None,
        "trap_pass": sum(bool(r["must_pass"]) for r in trap) / len(trap) if trap else None,
        "ttft": st.median([r["ttft_ms"] for r in ok if r["ttft_ms"]]) if ok else None,
        "total_med": st.median(totals) if totals else None,
        "total_p95": totals[int(len(totals) * 0.95) - 1] if totals else None,
        "tps": st.median([r["tok_per_s"] for r in ok if r["tok_per_s"]]) if ok else None,
        "tokens": st.median([r["completion_tokens"] for r in ok if r["completion_tokens"]]) if ok else None,
        "prompt": st.median([r["prompt_tokens"] for r in ok if r["prompt_tokens"]]) if ok else None,
    }


def main(paths: list[str]) -> int:
    by_cfg: dict[str, list[dict]] = defaultdict(list)
    for p in paths:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    r = json.loads(line)
                    by_cfg[r.get("config", "?")].append(r)

    print("| 配置 | 检索命中 | 事实全对 | 事实项覆盖 | 引用有效 | 误拒答 | 不可答拒答 | 陷阱识别 | 首字中位 | 总耗时中位 | 总耗时P95 | tok/s | 回答token | prompt token | 错误 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for cfg in by_cfg:
        a = agg(by_cfg[cfg])
        print(f"| {cfg} | {pct(a['gold'])} | {pct(a['must_pass'])} | {pct(a['must_fact'])} | {pct(a['cite'])} | "
              f"{pct(a['wrong_refusal'])} | {pct(a['una_refusal'])} | {pct(a['trap_pass'])} | "
              f"{a['ttft'] and round(a['ttft'])}ms | {a['total_med'] and round(a['total_med'])}ms | "
              f"{a['total_p95'] and round(a['total_p95'])}ms | {a['tps']} | {a['tokens']} | {a['prompt']} | {a['errors']} |")

    print("\n### 逐题（事实是否全对 / 是否拒答）\n")
    ids = sorted({r["id"] for rows in by_cfg.values() for r in rows})
    cfgs = list(by_cfg)
    print("| 题 | " + " | ".join(cfgs) + " |")
    print("|---|" + "---|" * len(cfgs))
    for i in ids:
        cells = []
        for c in cfgs:
            r = next((x for x in by_cfg[c] if x["id"] == i), None)
            if not r or "error" in r:
                cells.append("ERR")
            elif r["kind"] == "answerable":
                cells.append(("✅" if r["must_pass"] else "❌") + ("" if r["gold_hit"] else " 未检索"))
            else:
                cells.append("✅" if (r["refusal"] or r["must_pass"]) else "❌")
        print(f"| {i} | " + " | ".join(cells) + " |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
