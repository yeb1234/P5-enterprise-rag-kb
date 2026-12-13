"""用另一套向量模型重嵌同一批块与问题，供 eval_retrieval.py 做 A/B。

    python evals/eval/benchmarks/multimodal_retrieval/embed_alt.py --model Qwen/Qwen3-Embedding-8B --tag qwen3-8b
    python evals/eval/benchmarks/multimodal_retrieval/embed_alt.py --model Qwen/Qwen3-Embedding-8B --tag qwen3-8b --limit 64  # 冒烟

产出（都在 .data/industrial-instruction/ 下，已 gitignore）：
    vec_<tag>_chunks.npy      float32 (n_chunks, dim)
    vec_<tag>_queries.npy     float32 (n_queries, dim)
    vec_<tag>_progress.json   {"done": n, "dim": d, "model": ...}

为什么要单独一个脚本：现有 `chunk_vectors.npy` 是 bge-m3 的产物，A/B 必须保证
「同一批文本、同一套切分、只换模型」，所以只重算向量，不碰 chunks.jsonl。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"

_lock = threading.Lock()


def load_inputs() -> tuple[list[str], list[str]]:
    chunks = [json.loads(x) for x in (DATA / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = [json.loads(x) for x in (HERE / "data" / "strata_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    texts = [c["text"] for c in chunks]
    # 题目按 strata 的 index 对齐到 qa_test_pana_v1 的行序
    qa = [json.loads(x) for x in (DATA / "qa_test_pana_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    queries = [qa[r["index"]]["question"] for r in rows]
    return texts, queries


def embed_batch(base: str, key: str, model: str, batch: list[str], timeout: int = 120) -> list[list[float]]:
    body = {"model": model, "input": batch, "encoding_format": "float"}
    req = urllib.request.Request(
        base + "/embeddings",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode())
            data = sorted(d["data"], key=lambda x: x["index"])
            return [x["embedding"] for x in data]
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504):
                time.sleep(3 * (attempt + 1) + random.random() * 2)
                continue
            raise
        except Exception:
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("embedding 连续失败")


def run(texts: list[str], queries: list[str], base: str, key: str, model: str, tag: str,
        batch_size: int, conc: int, limit: int | None) -> None:
    n = len(texts) if limit is None else min(limit, len(texts))
    texts = texts[:n]
    # 先探一次维度（也验证 key/model 可用）
    probe = embed_batch(base, key, model, texts[:1])
    dim = len(probe[0])
    print(f"model={model} dim={dim} chunks={n} queries={len(queries)}", flush=True)

    out_path = DATA / f"vec_{tag}_chunks.npy"
    mm = np.lib.format.open_memmap(out_path, mode="w+", dtype="float32", shape=(n, dim))
    mm[:1] = np.asarray(probe[0], dtype="float32")

    starts = list(range(1, n, batch_size))
    done = [1]
    t0 = time.perf_counter()

    def work(start: int) -> None:
        batch = texts[start:start + batch_size]
        vecs = embed_batch(base, key, model, batch)
        arr = np.asarray(vecs, dtype="float32")
        with _lock:
            mm[start:start + len(batch)] = arr
            done[0] += len(batch)
            if done[0] % 512 < batch_size or done[0] >= n:
                el = time.perf_counter() - t0
                rate = done[0] / max(el, 1e-9)
                eta = (n - done[0]) / max(rate, 1e-9)
                print(f"  {done[0]}/{n}  {rate:.1f} 块/s  eta {eta/60:.1f} min", flush=True)

    with ThreadPoolExecutor(max_workers=conc) as ex:
        list(ex.map(work, starts))
    mm.flush()

    qv = np.zeros((len(queries), dim), dtype="float32")
    qstarts = list(range(0, len(queries), batch_size))

    def qwork(start: int) -> None:
        vecs = embed_batch(base, key, model, queries[start:start + batch_size])
        qv[start:start + len(vecs)] = np.asarray(vecs, dtype="float32")

    with ThreadPoolExecutor(max_workers=max(2, conc // 2)) as ex:
        list(ex.map(qwork, qstarts))
    np.save(DATA / f"vec_{tag}_queries.npy", qv)

    (DATA / f"vec_{tag}_progress.json").write_text(
        json.dumps({"done": n, "dim": dim, "model": model, "batch_size": batch_size,
                    "elapsed_s": round(time.perf_counter() - t0, 1)}, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"写出 {out_path.name} / vec_{tag}_queries.npy，用时 {(time.perf_counter()-t0)/60:.1f} min")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--tag", required=True, help="产物后缀，如 qwen3-8b")
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--conc", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="只嵌前 N 块，用于冒烟")
    args = ap.parse_args()

    from webapp.envfile import load_env

    load_env()
    base = os.environ["EXTERNAL_EMBED_BASE_URL"].rstrip("/")
    key = os.environ["WEBAPP_EMBEDDING_API_KEY"]
    texts, queries = load_inputs()
    run(texts, queries, base, key, args.model, args.tag, args.batch_size, args.conc, args.limit or None)


if __name__ == "__main__":
    main()
