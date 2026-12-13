"""FailureSensorIQ 小样本评测执行器。

    python evals/eval/benchmarks/failuresensor_iq/run_fsiq.py --model gateway --thinking off --tag gw-off
    python evals/eval/benchmarks/failuresensor_iq/run_fsiq.py --model local --tag local

产物：evals/eval/benchmarks/failuresensor_iq/results/<tag>.jsonl + <tag>.summary.json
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
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

LETTERS = "ABCDEFGHIJ"

SYSTEM = (
    "You are an industrial reliability engineer. Choose the option letters that answer the question. "
    "Reply with letters only, comma-separated, no explanation. Example: A,C"
)


def build_prompt(item: dict, noise: list[str] | None = None) -> str:
    opts = "\n".join(f"{k}. {v}" for k, v in zip(item["option_ids"], item["options"]))
    ids = [x.strip().rstrip(")") for x in item["option_ids"]]
    multi = len(item["gold"]) > 1
    rule = (
        "More than one option is correct. Output every correct letter."
        if multi
        else "Exactly one option is correct. Output that one letter."
    )
    ctx = ""
    if noise:
        blocks = "\n\n".join(f"[片段 {i + 1}]\n{t}" for i, t in enumerate(noise))
        ctx = f"Reference context retrieved from the knowledge base:\n{blocks}\n\n"
    return f"{ctx}{item['question']}\n\n{opts}\n\n{rule} Selected letters (from {ids[0]}-{ids[-1]}):"


def load_noise_pool() -> list[str]:
    """从仓库自带文档切块，作为“无关召回”噪声池（模拟检索召回错片段）。"""
    srcs = [
        ROOT / "docs" / "security-hardening.md",
        ROOT / "docs" / "rbac-decision.md",
        ROOT / "docs" / "perf" / "latency-report.md",
        ROOT / "docs" / "industrial-instruction-benchmark.md",
    ]
    chunks: list[str] = []
    for p in srcs:
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        for i in range(0, len(text), 400):
            piece = text[i : i + 400].strip()
            if len(piece) > 80:
                chunks.append(piece)
    return chunks


def parse_letters(text: str, valid: list[str]) -> list[str]:
    if not text:
        return []
    up = text.upper()
    pool = [c for c in re.findall(r"\b([A-J])\b", up)]
    if not pool:
        pool = [c for c in up if c in LETTERS]
    out = []
    for c in pool:
        if c in valid and c not in out:
            out.append(c)
    return sorted(out)


def call_gateway(prompt: str, base: str, key: str, model: str, thinking: str, timeout: int = 300, max_tokens: int = 512):
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    if thinking == "off":
        body["thinking"] = {"type": "disabled"}
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    usage = d.get("usage") or {}
    return {
        "text": msg.get("content") or "",
        "reasoning": msg.get("reasoning_content") or "",
        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
    }


def call_local(prompt: str, base: str, model: str, timeout: int = 180):
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 128,
    }
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode())
    msg = (d.get("choices") or [{}])[0].get("message", {}) or {}
    usage = d.get("usage") or {}
    return {
        "text": msg.get("content") or "",
        "reasoning": msg.get("reasoning_content") or "",
        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
    }


def score(item: dict, pred: list[str]) -> dict:
    gold = sorted(item["gold"])
    tp = len(set(pred) & set(gold))
    precision = tp / len(pred) if pred else 0.0
    recall = tp / len(gold) if gold else 0.0
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return {
        "exact": set(pred) == set(gold),
        "f1": round(f1, 4),
        "over_select": len(pred) > len(gold),
        "empty": not pred,
    }


def bootstrap_ci(values: list[float], n: int = 2000, alpha: float = 0.05, seed: int = 7):
    if not values:
        return [0.0, 0.0]
    rng = random.Random(seed)
    means = []
    k = len(values)
    for _ in range(n):
        means.append(sum(rng.choice(values) for _ in range(k)) / k)
    means.sort()
    return [round(means[int(alpha / 2 * n)], 4), round(means[int((1 - alpha / 2) * n) - 1], 4)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", choices=["gateway", "local"], default="gateway")
    ap.add_argument("--thinking", choices=["off", "on"], default="off")
    ap.add_argument("--data", default="data/fsiq_sample_v1.jsonl")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--conc", type=int, default=8)
    ap.add_argument("--max-tokens", type=int, default=512)
    ap.add_argument("--noise-k", type=int, default=0, help="注入 k 段无关上下文（模拟检索噪声）")
    ap.add_argument("--kind", default="", help="只跑 single / multi")
    args = ap.parse_args()

    from webapp.envfile import load_env

    load_env()
    if args.model == "gateway":
        base = os.environ["DISCOVERY_BASE_URL"]
        key = os.environ["DISCOVERY_API_KEY"]
        model = os.environ["DISCOVERY_MODEL"]
    else:
        base = os.environ.get("LOCAL_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
        key = ""
        model = os.environ.get("LOCAL_LLM_MODEL", "qwen2.5-coder-7b-instruct")

    path = HERE / args.data
    items = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if args.kind:
        items = [x for x in items if x["kind"] == args.kind]
    if args.limit:
        items = items[: args.limit]

    noise_pool = load_noise_pool() if args.noise_k else []

    def one(item):
        noise = None
        if noise_pool:
            local_rng = random.Random(f"{item['id']}-{args.noise_k}")
            noise = local_rng.sample(noise_pool, min(args.noise_k, len(noise_pool)))
        prompt = build_prompt(item, noise)
        valid = [x.strip().rstrip(")") for x in item["option_ids"]]
        try:
            if args.model == "gateway":
                res = call_gateway(prompt, base, key, model, args.thinking, max_tokens=args.max_tokens)
            else:
                res = call_local(prompt, base, model)
            pred = parse_letters(res["text"], valid)
            err = None
        except Exception as exc:  # noqa: BLE001
            res = {"text": "", "reasoning": "", "latency_ms": None, "prompt_tokens": None, "completion_tokens": None}
            pred = []
            err = f"{type(exc).__name__}: {exc}"
        return {
            "id": item["id"],
            "kind": item["kind"],
            "asset": item["asset"],
            "question": item["question"][:300],
            "n_options": item["n_options"],
            "n_gold": item["n_gold"],
            "gold": item["gold"],
            "pred": pred,
            "raw": (res["text"] or "")[:400],
            "error": err,
            "latency_ms": res["latency_ms"],
            "completion_tokens": res["completion_tokens"],
            **score(item, pred),
        }

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.conc) as ex:
        rows = list(ex.map(one, items))
    wall = time.perf_counter() - t0

    out_dir = HERE / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / f"{args.tag}.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    def agg(sel):
        if not sel:
            return None
        lat = [r["latency_ms"] for r in sel if r["latency_ms"]]
        return {
            "n": len(sel),
            "exact": round(statistics.mean(r["exact"] for r in sel), 4),
            "f1": round(statistics.mean(r["f1"] for r in sel), 4),
            "over_select": round(statistics.mean(r["over_select"] for r in sel), 4),
            "empty": round(statistics.mean(r["empty"] for r in sel), 4),
            "errors": sum(1 for r in sel if r["error"]),
            "latency_p50_ms": round(statistics.median(lat), 1) if lat else None,
            "latency_p95_ms": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 1) if lat else None,
        }

    summary = {
        "tag": args.tag,
        "model": args.model,
        "model_id": model,
        "thinking": args.thinking if args.model == "gateway" else "n/a",
        "max_tokens": args.max_tokens,
        "noise_k": args.noise_k,
        "data": args.data,
        "n": len(rows),
        "wall_s": round(wall, 1),
        "overall": agg(rows),
        "by_kind": {k: agg([r for r in rows if r["kind"] == k]) for k in ("single", "multi")},
        "by_asset": {a: agg([r for r in rows if r["asset"] == a]) for a in sorted({r["asset"] for r in rows})},
        "exact_ci95": bootstrap_ci([1.0 if r["exact"] else 0.0 for r in rows]),
        "f1_ci95": bootstrap_ci([r["f1"] for r in rows]),
    }
    (out_dir / f"{args.tag}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("tag", "model_id", "thinking", "n", "wall_s", "overall", "by_kind", "exact_ci95", "f1_ci95")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
