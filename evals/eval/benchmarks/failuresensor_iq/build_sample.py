"""FailureSensorIQ 小样本抽样：分层、可复现。

用法：
    python evals/eval/benchmarks/failuresensor_iq/build_sample.py

产物：
    evals/eval/benchmarks/failuresensor_iq/data/fsiq_sample_v1.jsonl
    evals/eval/benchmarks/failuresensor_iq/data/fsiq_sample_v1_manifest.json
"""
from __future__ import annotations

import hashlib
import json
import random
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

RAW_BASE = "https://raw.githubusercontent.com/IBM/FailureSensorIQ/HEAD/"
HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"
DATA = HERE / "data"

SOURCES = {
    "single": "eval_data/fmsr_processed/filtered_data_all_Mar_30_2025.jsonl",
    "multi": "eval_data/fmsr_processed/fmsr_filtered_mcmt_all.jsonl",
    "single10": "eval_data/fmsr_processed/filtered_data_all_Mar_30_2025_10options_all_simple.jsonl",
}

SEED = 20261130
PER_ASSET_SINGLE = 8
PER_ASSET_MULTI = 4


def fetch(rel: str) -> Path:
    dst = RAW / Path(rel).name
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(RAW_BASE + rel, timeout=120) as r:
        dst.write_bytes(r.read())
    return dst


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def asset_of(row: dict) -> str:
    """multi 集没有 asset_name，题干以 'For <asset>, ...' 开头。"""
    if row.get("asset_name"):
        return str(row["asset_name"]).strip().lower()
    q = row["question"]
    if q.lower().startswith("for "):
        head = q[4:].split(",")[0]
        return head.strip().lower()
    return "unknown"


def letters(row: dict) -> list[str]:
    ids = [i.strip().rstrip(")") for i in row["option_ids"]]
    return [ids[i] for i, ok in enumerate(row["correct"]) if ok]


def main() -> None:
    rng = random.Random(SEED)
    single = load_jsonl(fetch(SOURCES["single"]))
    multi = load_jsonl(fetch(SOURCES["multi"]))
    single10 = {r["id"]: r for r in load_jsonl(fetch(SOURCES["single10"]))}

    by_asset_s: dict[str, list[dict]] = defaultdict(list)
    for r in single:
        by_asset_s[asset_of(r)].append(r)
    by_asset_m: dict[str, list[dict]] = defaultdict(list)
    for r in multi:
        by_asset_m[asset_of(r)].append(r)

    picked: list[dict] = []
    for kind, pool, per in (("single", by_asset_s, PER_ASSET_SINGLE), ("multi", by_asset_m, PER_ASSET_MULTI)):
        for asset in sorted(pool):
            rows = sorted(pool[asset], key=lambda x: x["id"])
            take = rng.sample(rows, min(per, len(rows)))
            for r in sorted(take, key=lambda x: x["id"]):
                picked.append(
                    {
                        "id": f"{kind}-{r['id']}",
                        "source_id": r["id"],
                        "kind": kind,
                        "asset": asset,
                        "question": r["question"],
                        "options": r["options"],
                        "option_ids": r["option_ids"],
                        "gold": letters(r),
                        "n_options": len(r["options"]),
                        "n_gold": len(letters(r)),
                    }
                )

    # 10 选项扰动版：同 id 的单选，用于抗干扰对照
    pert = []
    for item in picked:
        if item["kind"] != "single":
            continue
        src = single10.get(item["source_id"])
        if not src:
            continue
        pert.append(
            {
                "id": "p10-" + str(item["source_id"]),
                "source_id": item["source_id"],
                "kind": "single",
                "asset": item["asset"],
                "question": src["question"],
                "options": src["options"],
                "option_ids": src["option_ids"],
                "gold": letters(src),
                "n_options": len(src["options"]),
                "n_gold": len(letters(src)),
            }
        )

    DATA.mkdir(parents=True, exist_ok=True)
    out = DATA / "fsiq_sample_v1.jsonl"
    out.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in picked) + "\n", encoding="utf-8")
    out10 = DATA / "fsiq_sample_v1_10opt.jsonl"
    out10.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in pert) + "\n", encoding="utf-8")

    manifest = {
        "seed": SEED,
        "per_asset_single": PER_ASSET_SINGLE,
        "per_asset_multi": PER_ASSET_MULTI,
        "n": len(picked),
        "n_by_kind": dict(Counter(x["kind"] for x in picked)),
        "n_by_asset": dict(sorted(Counter(x["asset"] for x in picked).items())),
        "n_10opt": len(pert),
        "sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
        "sha256_10opt": hashlib.sha256(out10.read_bytes()).hexdigest(),
        "source_rows": {"single": len(single), "multi": len(multi), "single10": len(single10)},
    }
    (DATA / "fsiq_sample_v1_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
