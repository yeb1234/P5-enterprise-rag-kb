"""在已固定的向量候选（top-20）上换重排模型，量 H@1/H@5/H@10/MRR。

只改重排顺序，候选集合不变，所以 H@20 必然一样，差异全部来自 top-k 的排序质量。

    python rerank_tag.py --vec-tag bge-m3-cloud --model BAAI/bge-reranker-v2-m3 --tag bge-rr-bge
    python rerank_tag.py --vec-tag bge-m3-cloud --model Qwen/Qwen3-Reranker-8B --tag bge-rr-qwen8b

产物：results/retrieval_strata_detail_<tag>.jsonl（rr_pages 已填）、results/rerank_<tag>.json
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DATA = ROOT / ".data" / "industrial-instruction"
RES = HERE / "results"
sys.path.insert(0, str(ROOT))


def load_pages() -> dict[str, str]:
    return {
        json.loads(x)["page_id"]: json.loads(x)["md_content"]
        for x in (DATA / "corpus_pages_clean.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }


def rerank(base: str, key: str, model: str, query: str, docs: list[str]) -> list[int]:
    body = {"model": model, "query": query, "documents": docs, "top_n": len(docs), "return_documents": False}
    req = urllib.request.Request(
        base + "/rerank",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                resp = json.loads(r.read().decode())
            res = resp.get("results") or []
            if not res:
                raise RuntimeError("empty rerank results")
            return [int(x["index"]) for x in sorted(res, key=lambda x: -float(x["relevance_score"]))]
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(4 * (attempt + 1) + random.random() * 2)
                continue
            raise
        except Exception:
            if attempt < 4:
                time.sleep(3 * (attempt + 1))
                continue
            raise
    raise RuntimeError("unreachable")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vec-tag", required=True, help="候选来源，如 bge-m3-cloud / qwen3-8b")
    ap.add_argument("--model", required=True, help="重排模型，如 Qwen/Qwen3-Reranker-8B")
    ap.add_argument("--tag", required=True, help="输出标签")
    ap.add_argument("--conc", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--doc-chars", type=int, default=2000)
    ap.add_argument("--unit", choices=("page", "chunk"), default="page",
                    help="page=现有页级候选；chunk=按生产口径先在块上取 top20 再重排")
    ap.add_argument("--indices-from", default="", help="只重排该结果文件里出现过的题号，如 results/n305-qwen.jsonl")
    args = ap.parse_args()

    from webapp.envfile import load_env

    load_env()
    base = os.environ["EXTERNAL_EMBED_BASE_URL"].rstrip("/")
    key = os.environ.get("RERANK_API_KEY") or os.environ.get("WEBAPP_EMBEDDING_API_KEY", "")
    if not key:
        raise SystemExit("缺少 RERANK_API_KEY / WEBAPP_EMBEDDING_API_KEY")

    pages = load_pages()
    qa = [json.loads(x) for x in (DATA / "qa_test_pana_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    src = RES / f"retrieval_strata_detail_{args.vec_tag}.jsonl"
    rows = [json.loads(x) for x in src.read_text(encoding="utf-8").splitlines() if x.strip()]
    if args.indices_from:
        keep = {json.loads(x)["index"] for x in (RES / args.indices_from).read_text(encoding="utf-8").splitlines() if x.strip()}
        rows = [r for r in rows if r["index"] in keep]
    if args.limit:
        rows = rows[: args.limit]
    print(f"vec={args.vec_tag} rerank={args.model} n={len(rows)} unit={args.unit}", flush=True)

    chunk_pages: list[str] = []
    chunk_texts: list[str] = []
    top_chunks: dict[int, list[int]] = {}
    if args.unit == "chunk":
        import numpy as np

        chunks = [json.loads(x) for x in (DATA / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        chunk_pages = [c["page_id"] for c in chunks]
        chunk_texts = [c["text"] for c in chunks]
        cv = np.load(DATA / f"vec_{args.vec_tag}_chunks.npy", mmap_mode="r")
        qv = np.load(DATA / f"vec_{args.vec_tag}_queries.npy")
        cv = np.asarray(cv, dtype="float32").copy()
        qv = np.asarray(qv, dtype="float32")
        cv /= np.linalg.norm(cv, axis=1, keepdims=True) + 1e-9
        qv /= np.linalg.norm(qv, axis=1, keepdims=True) + 1e-9
        for r in rows:
            scores = cv @ qv[r["index"]]
            idx = np.argpartition(-scores, 20)[:20]
            top_chunks[r["index"]] = idx[np.argsort(-scores[idx])].tolist()

    def candidates(row: dict) -> tuple[list[str], list[str], list[str]]:
        """返回 (候选键, 送重排的文本, 候选对应的页)。"""
        if args.unit == "chunk":
            idx = top_chunks[row["index"]]
            return [str(i) for i in idx], [chunk_texts[i][: args.doc_chars] for i in idx], [chunk_pages[i] for i in idx]
        cand = [p for p in row["vec_pages"] if p in pages]
        return cand, [pages[p][: args.doc_chars] for p in cand], cand

    def one(row: dict) -> dict:
        keys, docs, pages_of = candidates(row)
        order = rerank(base, key, args.model, qa[row["index"]]["question"], docs)
        ordered_pages: list[str] = []
        for i in order:
            p = pages_of[i]
            if p not in ordered_pages:
                ordered_pages.append(p)
        row = dict(row)
        row["rr_pages"] = ordered_pages
        row["rr_candidates"] = len(keys)
        row["rr_tag"] = args.tag
        return row

    out: list[dict] = []
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.conc) as ex:
        futs = {ex.submit(one, r): r for r in rows}
        for done, fut in enumerate(as_completed(futs), 1):
            try:
                out.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                r = dict(futs[fut])
                r["rr_pages"] = []
                r["rr_error"] = f"{type(exc).__name__}: {exc}"
                out.append(r)
            if done % 100 == 0:
                print(f"  {done}/{len(rows)}  {(done / max(time.perf_counter() - t0, 1e-9)):.1f} 题/s", flush=True)

    out.sort(key=lambda r: r["index"])
    (RES / f"retrieval_strata_detail_{args.tag}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in out) + "\n", encoding="utf-8"
    )

    def metrics(sel: list[dict]) -> dict:
        n = len(sel)
        hit = {1: 0, 5: 0, 10: 0}
        mrr = 0.0
        for r in sel:
            gold = set(r["gold"])
            rr = r.get("rr_pages") or []
            for k in hit:
                if gold & set(rr[:k]):
                    hit[k] += 1
            for i, p in enumerate(rr, 1):
                if p in gold:
                    mrr += 1 / i
                    break
        return {"n": n, **{f"H@{k}": round(v / n, 4) for k, v in hit.items()}, "MRR": round(mrr / n, 4)}

    by: dict[str, dict] = {}
    for s in ("T", "P", "I", "H"):
        sel = [r for r in out if r["stratum"] == s]
        if sel:
            by[s] = metrics(sel)
    summary = {"tag": args.tag, "vec_tag": args.vec_tag, "rerank": args.model, "unit": args.unit,
               "overall": metrics(out), "by_stratum": by,
               "vector_overall": metrics([dict(r, rr_pages=r["vec_pages"]) for r in out]),
               "latency_s_per_q": round((time.perf_counter() - t0) / max(len(rows), 1), 2)}
    (RES / f"rerank_{args.tag}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    o = summary["overall"]
    print(f"| {args.tag} | {o['n']} | {o['H@1']:.3f} | {o['H@5']:.3f} | {o['H@10']:.3f} | {o['MRR']:.3f} |")
    vo = summary["vector_overall"]
    print(f"  （同批纯向量基线 H@1 {vo['H@1']:.3f}  H@5 {vo['H@5']:.3f}  H@10 {vo['H@10']:.3f}  MRR {vo['MRR']:.3f}）")
    for s, m in by.items():
        print(f"  {s}: H@1 {m['H@1']:.3f}  H@5 {m['H@5']:.3f}  H@10 {m['H@10']:.3f}  MRR {m['MRR']:.3f}")


if __name__ == "__main__":
    main()
