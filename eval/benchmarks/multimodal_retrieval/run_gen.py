"""分层 RAG 答题：deepseek-v4.1-flash（外部网关）+ 检索证据 top-k。

    python eval/benchmarks/multimodal_retrieval/run_gen.py --per-stratum 40 --conc 12

口径：
  答案准确率 = 多选题集合完全一致（exact）
  证据命中   = top-k 证据里含 gold 页
  条件准确率 = 仅统计「证据命中」的题，衡量读证据+整合的能力
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"

SYSTEM = "You are an industrial technical assistant. Answer only from the given evidence and reply with option letters only."
LETTERS = "ABCDEFGH"


def parse_letters(text: str, valid: list[str]) -> list[str]:
    if not text:
        return []
    up = text.upper()
    pool = re.findall(r"\b([A-H])\b", up)
    out = []
    for c in pool:
        if c in valid and c not in out:
            out.append(c)
    if not out:
        out = [c for c in up if c in valid][:4]
    return sorted(set(out))


def gold_letters(answer) -> list[str]:
    if isinstance(answer, (list, tuple)):
        letters = []
        for a in answer:
            letters.extend(re.findall(r"[A-H]", str(a).upper()))
        return sorted(set(letters))
    return sorted(set(re.findall(r"[A-H]", str(answer).upper())))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-stratum", type=int, default=40)
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--conc", type=int, default=12)
    ap.add_argument("--tag", default="v41-top5")
    ap.add_argument("--evidence-chars", type=int, default=1200)
    ap.add_argument("--only-stratum", default="", help="只跑某几层，逗号分隔，如 P,H")
    ap.add_argument("--seed", type=int, default=20261130)
    args = ap.parse_args()

    from webapp.envfile import load_env

    load_env()
    base = os.environ["DISCOVERY_BASE_URL"].rstrip("/")
    key = os.environ["DISCOVERY_API_KEY"]
    model = os.environ["DISCOVERY_MODEL"]

    strata = [json.loads(x) for x in (HERE / "data" / "strata_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    qa = [json.loads(x) for x in (DATA / "qa_test_pana_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    pages = {
        json.loads(x)["page_id"]: json.loads(x)["md_content"]
        for x in (DATA / "corpus_pages_clean.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    detail = [json.loads(x) for x in (HERE / "results" / "retrieval_strata_detail.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    order_by_index = {d["index"]: d for d in detail}

    rng = random.Random(args.seed)
    picked = []
    only = [s.strip().upper() for s in args.only_stratum.split(",") if s.strip()]
    for s in ("T", "I", "P", "H"):
        if only and s not in only:
            continue
        pool = [x for x in strata if x["stratum"] == s]
        rng.shuffle(pool)
        picked.extend(sorted(pool[: args.per_stratum], key=lambda x: x["index"]))

    def one(item):
        idx = item["index"]
        d = order_by_index[idx]
        # 用重排后的页序（若可用），否则退回向量序 —— 生产里就是用重排后的结果
        pages_rank = d.get("rr_pages") or d.get("vec_pages") or []
        ev = [p for p in pages_rank[: args.top_k] if p in pages]
        blocks = "\n\n".join(f"[{p}]\n{pages[p][: args.evidence_chars]}" for p in ev)
        q = qa[idx]["question"]
        prompt = f"Evidence:\n{blocks}\n\nQuestion:\n{q}\n\nReply with the correct option letter(s) only, e.g. A or A,C."
        body = {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 512,
            "thinking": {"type": "disabled"},
        }
        req = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        t0 = time.perf_counter()
        txt, err = "", None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    resp = json.loads(r.read().decode())
                txt = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                err = None
                break
            except urllib.error.HTTPError as exc:
                err = f"HTTPError {exc.code}"
                if exc.code in (429, 500, 502, 503, 504):
                    time.sleep(5 * (attempt + 1) + random.random() * 3)
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
                time.sleep(3 * (attempt + 1))
        lat = round((time.perf_counter() - t0) * 1000, 1)

        n_opts = len(re.findall(r"\b[A-H]\.", q))
        valid = [chr(65 + i) for i in range(max(n_opts, 4))]
        pred = parse_letters(txt, valid)
        gold = gold_letters(qa[idx]["answer"])
        gold_set = set(item["gold_pages"])
        hit = bool(gold_set & set(ev))
        return {
            "qid": item["qid"],
            "index": idx,
            "stratum": item["stratum"],
            "difficulty": item["difficulty"],
            "n_gold_pages": item["n_gold_pages"],
            "gold": gold,
            "pred": pred,
            "exact": set(pred) == set(gold),
            "evidence_hit": hit,
            "evidence": ev,
            "raw": txt[:200],
            "error": err,
            "latency_ms": lat,
        }

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.conc) as ex:
        rows = list(ex.map(one, picked))
    wall = time.perf_counter() - t0

    def agg(sel):
        if not sel:
            return None
        hit = [r for r in sel if r["evidence_hit"]]
        return {
            "n": len(sel),
            "exact": round(sum(r["exact"] for r in sel) / len(sel), 4),
            "evidence_hit": round(len(hit) / len(sel), 4),
            "exact_given_hit": round(sum(r["exact"] for r in hit) / len(hit), 4) if hit else None,
            "errors": sum(1 for r in sel if r["error"]),
            "latency_p50_ms": round(statistics.median([r["latency_ms"] for r in sel]), 1),
        }

    summary = {
        "tag": args.tag,
        "model": model,
        "top_k": args.top_k,
        "n": len(rows),
        "wall_s": round(wall, 1),
        "overall": agg(rows),
        "by_stratum": {s: agg([r for r in rows if r["stratum"] == s]) for s in ("T", "I", "P", "H")},
        "by_difficulty": {d: agg([r for r in rows if r["difficulty"] == d]) for d in ("easy", "medium", "hard")},
    }
    res = HERE / "results"
    res.mkdir(exist_ok=True)
    (res / f"{args.tag}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )
    (res / f"{args.tag}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"wall={wall:.0f}s model={model} top_k={args.top_k}")
    print("| 分层 | n | 答案准确率 | 证据命中 | 命中后答对 | 错误 | p50 ms |")
    print("|---|---|---|---|---|---|---|")
    for s, v in summary["by_stratum"].items():
        if v:
            print(f"| {s} | {v['n']} | {v['exact']:.3f} | {v['evidence_hit']:.3f} | "
                  f"{(v['exact_given_hit'] or 0):.3f} | {v['errors']} | {v['latency_p50_ms']:.0f} |")
    o = summary["overall"]
    print(f"| 全部 | {o['n']} | {o['exact']:.3f} | {o['evidence_hit']:.3f} | "
          f"{(o['exact_given_hit'] or 0):.3f} | {o['errors']} | {o['latency_p50_ms']:.0f} |")
    print("\n难度：", {k: (v["n"], v["exact"]) for k, v in summary["by_difficulty"].items() if v})


if __name__ == "__main__":
    main()
