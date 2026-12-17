"""P5 全链路 HTTP 黑盒并发与稳定性压测（本地 Strata LLM + 硅基流动向量/重排）。

与 2026-12-15 旧压测同一口径，但修复了事实判定：`ITEMS[*].must` 是正则，
必须用 `re.search` 而不是子串匹配；同时按当前库内语料取前 4 道可答题。

档位：单并发 3 次；2/4/8 并发各 2 轮；重复一致性同题连打 3 次。
全部走 FastAPI 的真实 `/api/auth/login` + `/api/chat/stream` SSE。
"""
from __future__ import annotations

import argparse
import http.client
import json
import re
import statistics as st
import threading
import time
from concurrent.futures import ThreadPoolExecutor

HOST, PORT = "127.0.0.1", 8765
USER, PWD = "admin", "admin123"

_lock = threading.Lock()


def login() -> str:
    c = http.client.HTTPConnection(HOST, PORT, timeout=30)
    body = json.dumps({"username": USER, "password": PWD})
    c.request("POST", "/api/auth/login", body, {"Content-Type": "application/json"})
    r = c.getresponse()
    data = json.loads(r.read() or b"{}")
    c.close()
    return data.get("access_token") or ""


def ask(token: str, question: str) -> dict:
    t0 = time.perf_counter()
    out = {
        "question": question, "ok": False, "error": None,
        "ttft_ms": None, "total_ms": None, "tokens": 0, "answer": "",
        "degraded": None, "sources": 0, "usage": {}, "timings": {},
    }
    conn = http.client.HTTPConnection(HOST, PORT, timeout=180)
    try:
        body = json.dumps({"question": question})
        conn.request("POST", "/api/chat/stream", body, {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        })
        r = conn.getresponse()
        if r.status != 200:
            out["error"] = f"HTTP {r.status}"
            return out
        event = ""
        while True:
            raw = r.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line:
                event = ""
                continue
            if line.startswith("event: "):
                event = line[7:].strip()
                continue
            if not line.startswith("data: "):
                continue
            try:
                data = json.loads(line[6:])
            except Exception:
                continue
            if event == "error":
                out["error"] = str(data)[:200]
                return out
            if event == "done":
                out["answer"] = data.get("answer") or ""
                out["sources"] = len(data.get("sources") or [])
                out["degraded"] = data.get("degraded")
                out["usage"] = data.get("usage") or {}
                out["timings"] = data.get("timings") or {}
                out["total_ms"] = round((time.perf_counter() - t0) * 1000)
                out["ok"] = True
                continue
            out["tokens"] += 1
            if out["ttft_ms"] is None:
                out["ttft_ms"] = round((time.perf_counter() - t0) * 1000)
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"[:200]
    finally:
        conn.close()
    if out["total_ms"] is None:
        out["total_ms"] = round((time.perf_counter() - t0) * 1000)
    if out["ok"]:
        comp = (out["usage"] or {}).get("completion_tokens") or 0
        gen_ms = (out["total_ms"] - (out["ttft_ms"] or 0))
        out["tok_per_s"] = round(comp / (gen_ms / 1000), 2) if gen_ms > 0 else None
    return out


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, int(round((p / 100) * (len(xs) - 1)))))
    return round(xs[k], 1)


def pick_items(n: int) -> list[dict]:
    from webapp.scripts_eval_local_llm import ITEMS
    items = [i for i in ITEMS if i.get("kind") == "answerable"][:n]
    return [{"q": i["q"], "must": i.get("must") or []} for i in items]


def _must_ok(answer: str, patterns: list[str]) -> bool | None:
    if not patterns:
        return None
    return all(re.search(p, answer or "") for p in patterns)


def run_level(token: str, level: int, rounds: int, items: list[dict]) -> list[dict]:
    rows = []
    for r in range(rounds):
        with ThreadPoolExecutor(max_workers=level) as pool:
            futs = [pool.submit(ask, token, items[(r * level + k) % len(items)]["q"])
                    for k in range(level)]
            got = [f.result() for f in futs]
        for k, row in enumerate(got):
            item = items[(r * level + k) % len(items)]
            row["must"] = item["must"]
            row["must_ok"] = _must_ok(row["answer"], item["must"])
            row["level"] = level
            row["round"] = r + 1
            rows.append(row)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/p5_combo_load.jsonl")
    ap.add_argument("--quick", action="store_true", help="只跑 1/2/4 并发，跳过 8 并发")
    ap.add_argument("--skip-repeat", action="store_true")
    args = ap.parse_args()

    token = login()
    if not token:
        print("[fatal] 登录失败", flush=True)
        return 2
    print("[auth] ok", flush=True)

    items = pick_items(4)
    print(f"[items] {len(items)} 道，示例：{items[0]['q']}", flush=True)

    all_rows: list[dict] = []
    fh = open(args.out, "w", encoding="utf-8")

    def dump(rows: list[dict], tag: str) -> None:
        for row in rows:
            row["tag"] = tag
            all_rows.append(row)
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()

    base = run_level(token, 1, 3, items)
    dump(base, "baseline")
    ok = [r for r in base if r["ok"]]
    print(
        f"[baseline] n={len(base)} ok={len(ok)} "
        f"ttft={st.median([r['ttft_ms'] for r in ok]) if ok else 0:.0f}ms "
        f"total={st.median([r['total_ms'] for r in ok]) if ok else 0:.0f}ms "
        f"must={sum(1 for r in base if r['must_ok'])}/{len(base)}",
        flush=True,
    )

    levels = (2, 4) if args.quick else (2, 4, 8)
    for level in levels:
        rows = run_level(token, level, 2, items)
        dump(rows, f"conc{level}")
        ok = [r for r in rows if r["ok"]]
        print(
            f"[conc{level}] n={len(rows)} ok={len(ok)} "
            f"ttft_p50={pct([r['ttft_ms'] for r in ok], 50)} "
            f"ttft_p95={pct([r['ttft_ms'] for r in ok], 95)} "
            f"total_p50={pct([r['total_ms'] for r in ok], 50)} "
            f"total_p95={pct([r['total_ms'] for r in ok], 95)} "
            f"must={sum(1 for r in rows if r['must_ok'])}/{len(rows)} "
            f"degraded={sum(1 for r in rows if r['degraded'])} "
            f"err={sum(1 for r in rows if not r['ok'])}",
            flush=True,
        )

    if not args.skip_repeat:
        q = items[0]["q"]
        reps = [ask(token, q) for _ in range(3)]
        for i, row in enumerate(reps, 1):
            row["rep"] = i
            row["must"] = items[0]["must"]
            row["must_ok"] = _must_ok(row["answer"], items[0]["must"])
        dump(reps, "repeat")
        uniq = {r["answer"] for r in reps if r["ok"]}
        print(
            f"[repeat] runs=3 唯一答案数={len(uniq)} "
            f"逐字一致={'yes' if len(uniq) == 1 else 'no'} "
            f"长度={[len(r['answer']) for r in reps]}",
            flush=True,
        )

    ok_all = [r for r in all_rows if r["ok"]]
    print("\n=== 汇总", flush=True)
    print(f"总请求 {len(all_rows)}，成功 {len(ok_all)}，失败 {len(all_rows) - len(ok_all)}", flush=True)
    print(f"首字 p50={pct([r['ttft_ms'] for r in ok_all], 50)}ms "
          f"p95={pct([r['ttft_ms'] for r in ok_all], 95)}ms", flush=True)
    print(f"总耗时 p50={pct([r['total_ms'] for r in ok_all], 50)}ms "
          f"p95={pct([r['total_ms'] for r in ok_all], 95)}ms", flush=True)
    print(f"事实通过 {sum(1 for r in all_rows if r['must_ok'])}/"
          f"{len([r for r in all_rows if r['must']])}，"
          f"降级 {sum(1 for r in all_rows if r['degraded'])} 条", flush=True)
    fh.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())