"""P5 + 本地 Strata LLM + 硅基流动 Embedding/Reranker 全链路评测。

复用 `scripts_eval_local_llm.py` 的 18 题题集与判定口径（gold 标题 / 事实正则 / 拒答 / 引用），
补齐三块证据：
1) 检索消融（18 题，纯检索）：全路由+重排 / 全路由不重排 / 纯向量+重排 / 纯向量不重排；
2) 端到端质量（18 题，生效档案）：rag.retrieve + 本地 Strata 流式生成，记录召回/重排分段耗时、
   rerank 状态、首字、总耗时、tok/s、事实/拒答/引用；
3) 输出 JSONL 供报告汇总，不修改库内业务数据（直调 rag.retrieve + provider.stream）。

用法（容器内，镜像已含源码）：
    docker exec -e PYTHONPATH=/app/backend:/app/agent/graphs:/app/agent/retriever:/app/agent/harness:/app/evals \
        kb-webapp python /app/backend/webapp/scripts_eval_stack_combo.py \
        --out /tmp/p5_combo_e2e.jsonl --retrieval-out /tmp/p5_combo_retrieval.jsonl
"""
from __future__ import annotations

import argparse
import json
import re
import statistics as st
import time
import traceback
from pathlib import Path
from unittest import mock

from scripts_eval_local_llm import CITE_RE, ITEMS, REFUSAL_RE
from webapp import providers, rag, settings


def _pct(xs, p):
    xs = sorted(float(x) for x in xs)
    if not xs:
        return 0.0
    k = min(len(xs) - 1, max(0, int(round((p / 100) * (len(xs) - 1)))))
    return round(xs[k], 1)


def _stat_row(values):
    vals = [float(v) for v in values if v is not None]
    if not vals:
        return {"n": 0}
    return {
        "n": len(vals),
        "mean": round(st.mean(vals), 1),
        "p50": round(st.median(vals), 1),
        "p95": _pct(vals, 95),
        "min": round(min(vals), 1),
        "max": round(max(vals), 1),
    }


def _retrieve(q: str, routes, rerank_off: bool):
    timings: dict = {}
    t0 = time.perf_counter()
    if rerank_off:
        # effective_profile 会用运行配置里的 rerank_provider 覆盖档案值，
        # 所以不能只改档案 dict；这里把 get_all 临时包一层返回 off。
        real_get_all = settings.get_all

        def _get_all_off():
            c = dict(real_get_all())
            c["rerank_provider"] = "off"
            return c

        with mock.patch.object(settings, "get_all", _get_all_off):
            hits, meta = rag.retrieve(q, with_meta=True, routes=routes, timings=timings)
    else:
        hits, meta = rag.retrieve(q, with_meta=True, routes=routes, timings=timings)
    return hits, meta, timings, round((time.perf_counter() - t0) * 1000)


def _gold_hit(item, hits):
    gold = item.get("gold")
    if not gold:
        return None
    return any(gold in (h.get("doc_title") or "") for h in hits)


def _retrieval_configs():
    return [
        ("full_rerank", None, False, "全路由(vector+graph+wiki) + 外置重排"),
        ("full_no_rerank", None, True, "全路由，不重排"),
        ("vector_rerank", ["vector"], False, "仅向量路 + 外置重排"),
        ("vector_no_rerank", ["vector"], True, "仅向量路，不重排"),
    ]


def run_retrieval_eval(out_path: str | None) -> list[dict]:
    rows = []
    # 预热一次，避免第一次调用把连接/缓存冷启动算进首题
    try:
        _retrieve("预热检索", ["vector"], False)
    except Exception:
        pass
    fh = open(out_path, "w", encoding="utf-8") if out_path else None
    try:
        for name, routes, rerank_off, note in _retrieval_configs():
            # 每个配置独立清空 query embedding 缓存，保证四种配置的延迟可公平对比
            try:
                providers.QUERY_VEC_CACHE.clear()
            except Exception:
                pass
            for item in ITEMS:
                try:
                    hits, meta, timings, dur = _retrieve(item["q"], routes, rerank_off)
                    row = {
                        "config": name, "config_note": note,
                        "id": item["id"], "kind": item["kind"], "q": item["q"],
                        "gold": item.get("gold"),
                        "gold_hit": _gold_hit(item, hits),
                        "top_titles": [h.get("doc_title") for h in hits],
                        "top_scores": [h.get("score") for h in hits],
                        "top_routes": [h.get("routes") for h in hits],
                        "retrieval_ms": dur,
                        "recall_ms": timings.get("recall"),
                        "rerank_ms": timings.get("rerank"),
                        "post_ms": timings.get("post"),
                        "retrieval_mode": meta.get("retrieval_mode"),
                        "rerank": meta.get("rerank"),
                        "rerank_depth": meta.get("rerank_depth"),
                        "embedding_model": meta.get("embedding_model"),
                        "rerank_model": meta.get("rerank_model"),
                        "profile": meta.get("profile"),
                        "params_version": meta.get("params_version"),
                    }
                except Exception as exc:  # noqa: BLE001
                    row = {"config": name, "id": item["id"], "kind": item["kind"],
                           "q": item["q"], "error": f"{type(exc).__name__}: {exc}",
                           "trace": traceback.format_exc()[-600:]}
                rows.append(row)
                if fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
                    fh.flush()
    finally:
        if fh:
            fh.close()

    print("\n=== 检索消融（18 题，top_k=3）", flush=True)
    for name, _, _, _ in _retrieval_configs():
        rs = [r for r in rows if r["config"] == name and "error" not in r]
        gold_rs = [r for r in rs if r.get("gold_hit") is not None]
        ans_rs = [r for r in rs if r["kind"] == "answerable"]
        trap_rs = [r for r in rs if r["kind"] == "trap"]
        notes = {}
        for r in rs:
            notes[r.get("rerank")] = notes.get(r.get("rerank"), 0) + 1
        print(
            f"[{name}] n={len(rs)} gold={sum(1 for r in gold_rs if r['gold_hit'])}/{len(gold_rs)} "
            f"answerable={sum(1 for r in ans_rs if r['gold_hit'])}/{len(ans_rs)} "
            f"trap={sum(1 for r in trap_rs if r['gold_hit'])}/{len(trap_rs)} "
            f"empty={sum(1 for r in rs if not r['top_titles'])} "
            f"ms mean={_stat_row([r['retrieval_ms'] for r in rs]).get('mean')} "
            f"p50={_stat_row([r['retrieval_ms'] for r in rs]).get('p50')} "
            f"p95={_stat_row([r['retrieval_ms'] for r in rs]).get('p95')} "
            f"rerank_notes={notes}",
            flush=True,
        )
    return rows


def run_one(item: dict, prof: dict) -> dict:
    cfg = settings.get_all()
    timings: dict = {}
    t0 = time.perf_counter()
    hits, meta = rag.retrieve(item["q"], with_meta=True, timings=timings)
    t_retr = (time.perf_counter() - t0) * 1000

    llm = providers.get_llm(cfg)
    llm.temperature = float(prof.get("temperature", 0.0))
    usage: dict = {}
    fit: dict = {}
    chunks: list[str] = []
    ttft = None
    t_gen0 = time.perf_counter()
    for delta in llm.stream(item["q"], hits, usage_sink=usage, fit_meta=fit):
        if ttft is None:
            ttft = (time.perf_counter() - t_gen0) * 1000
        chunks.append(delta)
    t_gen = (time.perf_counter() - t_gen0) * 1000
    answer = "".join(chunks)

    titles = [h.get("doc_title") or "" for h in hits]
    gold = item.get("gold")
    gold_hit = bool(gold) and any(gold in t for t in titles)
    hit_text = "\n".join(h.get("text", "") for h in hits)
    must_hits = [bool(re.search(p, answer)) for p in item.get("must") or []]
    cites = [int(x) for x in CITE_RE.findall(answer)]
    row = {
        "id": item["id"], "kind": item["kind"], "q": item["q"], "gold": gold,
        "profile": prof["key"], "params_version": prof["params_version"],
        "top_k": prof["top_k"], "rerank_depth": prof["rerank_depth"],
        "retrieval_ms": round(t_retr),
        "recall_ms": timings.get("recall"),
        "rerank_ms": timings.get("rerank"),
        "post_ms": timings.get("post"),
        "retrieval_mode": meta.get("retrieval_mode"),
        "rerank": meta.get("rerank"),
        "rerank_model": meta.get("rerank_model"),
        "embedding_model": meta.get("embedding_model"),
        "retrieved": titles,
        "gold_hit": gold_hit,
        "routes": [h.get("routes") for h in hits],
        "fusion_score": [h.get("fusion_score") for h in hits],
        "scores": [h.get("score") for h in hits],
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "ttft_ms": round(ttft) if ttft is not None else None,
        "gen_ms": round(t_gen),
        "total_ms": round(t_retr + t_gen),
        "tok_per_s": round((usage.get("completion_tokens") or 0) / (t_gen / 1000), 2) if t_gen > 0 else None,
        "chars": len(answer),
        "answer": answer,
        "must_hits": must_hits,
        "must_pass": all(must_hits) if must_hits else None,
        "refusal": bool(REFUSAL_RE.search(answer)),
        "citations": cites,
        "citation_ok": bool(cites) and all(1 <= c <= len(hits) for c in cites),
        "fit": fit,
        "context_chars": len(hit_text),
    }
    return row


def run_e2e(out_path: str, limit: int = 0, skip_warmup: bool = False) -> list[dict]:
    cfg = settings.get_all()
    prof = settings.effective_profile(cfg)
    print(
        "[profile] key=%s version=%s top_k=%s depth=%s ctx=%s/%s max_tokens=%s temp=%s "
        "prompt=%s@%s reasoning_effort=%s rerank=%s/%s routes=%s"
        % (prof["key"], prof["params_version"], prof["top_k"], prof["rerank_depth"],
           prof["ctx_total_chars"], prof["ctx_item_chars"], prof["max_tokens"],
           prof["temperature"], prof["prompt_key"], prof.get("prompt_version"),
           prof.get("reasoning_effort"), prof.get("rerank_provider"),
           prof.get("rerank_model"), settings.routes_on(cfg)),
        flush=True,
    )
    if not skip_warmup:
        try:
            run_one(ITEMS[0], prof)
            print("[warmup] done（不计入统计）", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"[warmup] failed: {exc}", flush=True)

    items = ITEMS[:limit] if limit else ITEMS
    rows = []
    with open(out_path, "a", encoding="utf-8") as fh:
        for item in items:
            try:
                row = run_one(item, prof)
            except Exception as exc:  # noqa: BLE001
                row = {"id": item["id"], "kind": item["kind"], "q": item["q"],
                       "error": f"{type(exc).__name__}: {exc}",
                       "trace": traceback.format_exc()[-800:]}
            rows.append(row)
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if "error" in row:
                print(f"[run] {row['id']} ERROR {row['error']}", flush=True)
            else:
                print(
                    f"[run] {row['id']} gold={row['gold_hit']} must={row['must_pass']} "
                    f"reject={row['refusal']} cite={row['citation_ok']} "
                    f"retr={row['retrieval_ms']}ms(r={row['recall_ms']}/rr={row['rerank_ms']}) "
                    f"rerank={row['rerank']} ttft={row['ttft_ms']}ms total={row['total_ms']}ms "
                    f"tok={row['completion_tokens']} {row['tok_per_s']}t/s",
                    flush=True,
                )

    ok_rows = [r for r in rows if "error" not in r]
    ans = [r for r in ok_rows if r["kind"] == "answerable"]
    un = [r for r in ok_rows if r["kind"] == "unanswerable"]
    tr = [r for r in ok_rows if r["kind"] == "trap"]
    print("\n=== 端到端汇总", flush=True)
    print(f"题数={len(ok_rows)}/{len(rows)} errors={len(rows)-len(ok_rows)}", flush=True)
    if ans:
        print(f"可答 {len(ans)}：gold_hit {sum(1 for r in ans if r['gold_hit'])} "
              f"must_pass {sum(1 for r in ans if r['must_pass'])} "
              f"citation_ok {sum(1 for r in ans if r['citation_ok'])}", flush=True)
    if un:
        print(f"不可答 {len(un)}：refusal {sum(1 for r in un if r['refusal'])}", flush=True)
    if tr:
        print(f"陷阱 {len(tr)}：must_pass {sum(1 for r in tr if r['must_pass'])} "
              f"gold_hit {sum(1 for r in tr if r['gold_hit'])}", flush=True)
    for field in ("retrieval_ms", "recall_ms", "rerank_ms", "ttft_ms", "total_ms", "completion_tokens", "tok_per_s"):
        print(f"  {field}: {_stat_row([r.get(field) for r in ok_rows])}", flush=True)
    notes = {}
    for r in ok_rows:
        notes[r.get("rerank")] = notes.get(r.get("rerank"), 0) + 1
    print(f"  rerank_notes: {notes}", flush=True)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/p5_combo_e2e.jsonl")
    ap.add_argument("--retrieval-out", default="/tmp/p5_combo_retrieval.jsonl")
    ap.add_argument("--skip-retrieval", action="store_true")
    ap.add_argument("--skip-e2e", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--skip-warmup", action="store_true")
    args = ap.parse_args()
    if not args.skip_retrieval:
        run_retrieval_eval(args.retrieval_out)
    if not args.skip_e2e:
        run_e2e(args.out, limit=args.limit, skip_warmup=args.skip_warmup)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())