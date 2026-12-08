"""链路压测探针：客户端视角的端到端延迟，与服务端分段耗时对照。

和普通压测脚本的差别在于**两个视角必须一起看**：

- 客户端量到的 p95 里包含排队、序列化、网络；
- 服务端 `done.timings` 只算请求内的阶段；
- 两者差额大，说明瓶颈不在业务代码，在事件循环/连接池/反代。

不引 locust / k6：这台机器上装一套压测框架的收益，不如 200 行 asyncio 直接把
「并发几路、每路几个、p95 多少」跑出来可控。要分布式压测再换工具，那是另一个问题。

用法：

    python scripts/perf_probe.py --levels 1,4,8,16 --n 24
    python scripts/perf_probe.py --only chat --levels 1,8
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from datetime import datetime
from pathlib import Path

import httpx

# 五个问题覆盖不同长度的问句，避免「所有请求都命中同一条」导致缓存效应失真。
QUESTIONS = [
    "设备点检的标准流程是什么",
    "换型的时候首件检验怎么做",
    "不良品隔离区有哪些要求",
    "空压机日常保养周期是多久",
    "焊接工序的关键参数有哪些",
]


def pct(values: list[float], q: float) -> float:
    """最近秩法，和 webapp/perf.py 同一口径，避免两边数字对不上。"""
    if not values:
        return 0.0
    s = sorted(values)
    idx = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return s[idx]


def summarize(values: list[float]) -> dict:
    if not values:
        return {}
    s = sorted(values)
    return {
        "n": len(s),
        "p50": round(pct(s, 0.50), 1),
        "p95": round(pct(s, 0.95), 1),
        "p99": round(pct(s, 0.99), 1),
        "max": round(s[-1], 1),
        "mean": round(sum(s) / len(s), 1),
    }


async def login(client: httpx.AsyncClient, base: str, user: str, password: str) -> str:
    r = await client.post(f"{base}/api/auth/login",
                          json={"username": user, "password": password})
    r.raise_for_status()
    return r.json()["access_token"]


async def one_search(client, base, token, q) -> dict:
    t0 = time.perf_counter()
    try:
        r = await client.get(f"{base}/api/search/preview",
                             params={"q": q, "top_k": 4},
                             headers={"Authorization": f"Bearer {token}"})
        ms = (time.perf_counter() - t0) * 1000
        return {"ok": r.status_code == 200, "status": r.status_code, "total_ms": ms}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": 0, "total_ms": (time.perf_counter() - t0) * 1000,
                "error": type(exc).__name__}


async def one_chat(client, base, token, q) -> dict:
    """走完整 SSE。TTFT 单独记——它才是用户感知的「快不快」。"""
    t0 = time.perf_counter()
    ttft = None
    status = 0
    timings = None
    try:
        async with client.stream(
            "POST", f"{base}/api/chat/stream",
            json={"question": q},
            headers={"Authorization": f"Bearer {token}"},
            timeout=120,
        ) as r:
            status = r.status_code
            if status != 200:
                await r.aread()
                return {"ok": False, "status": status,
                        "total_ms": (time.perf_counter() - t0) * 1000}
            async for line in r.aiter_lines():
                if not line.startswith("data: "):
                    continue
                if ttft is None:
                    ttft = (time.perf_counter() - t0) * 1000
                try:
                    obj = json.loads(line[6:])
                except json.JSONDecodeError:
                    continue
                # done 事件同时带 answer 与 timings，用它当结束标记
                if "timings" in obj and "answer" in obj:
                    timings = obj.get("timings")
        total = (time.perf_counter() - t0) * 1000
        return {"ok": True, "status": status, "total_ms": total,
                "ttft_ms": ttft, "timings": timings}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": status,
                "total_ms": (time.perf_counter() - t0) * 1000,
                "error": type(exc).__name__}


async def run_level(client, base, token, kind: str, level: int, n: int) -> dict:
    sem = asyncio.Semaphore(level)
    results: list[dict] = []

    async def worker(i: int) -> None:
        q = QUESTIONS[i % len(QUESTIONS)]
        async with sem:
            if kind == "search":
                results.append(await one_search(client, base, token, q))
            else:
                results.append(await one_chat(client, base, token, q))

    t0 = time.perf_counter()
    await asyncio.gather(*(worker(i) for i in range(n)))
    wall = time.perf_counter() - t0

    ok = [r for r in results if r["ok"]]
    codes: dict[str, int] = {}
    for r in results:
        codes[str(r.get("status", 0))] = codes.get(str(r.get("status", 0)), 0) + 1

    out = {
        "endpoint": kind,
        "concurrency": level,
        "n": n,
        "ok": len(ok),
        "err_pct": round((n - len(ok)) / n * 100, 1),
        "wall_s": round(wall, 2),
        "rps": round(n / wall, 2) if wall > 0 else 0,
        "status_codes": codes,
        "total": summarize([r["total_ms"] for r in results]),
    }
    if kind == "chat":
        out["ttft"] = summarize([r["ttft_ms"] for r in ok if r.get("ttft_ms") is not None])
    return out


def markdown(rows: list[dict]) -> str:
    lines = ["| 端点 | 并发 | 请求 | 成功率 | p50 | p95 | p99 | max | RPS |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        t = r.get("total") or {}
        lines.append(
            f"| {r['endpoint']} | {r['concurrency']} | {r['n']} | "
            f"{100 - r['err_pct']:.1f}% | {t.get('p50', '-')} | {t.get('p95', '-')} | "
            f"{t.get('p99', '-')} | {t.get('max', '-')} | {r['rps']} |")
    return "\n".join(lines)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:12305")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    ap.add_argument("--levels", default="1,4,8,16")
    ap.add_argument("--n", type=int, default=24)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--only", choices=["search", "chat"], default=None)
    ap.add_argument("--out", default="docs/perf")
    args = ap.parse_args()

    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    kinds = [args.only] if args.only else ["search", "chat"]

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=64)) as client:
        token = await login(client, args.base, args.user, args.password)

        # 预热：进程冷启动的第一发会被 import / 连接建立污染，单独丢掉
        for _ in range(args.warmup):
            await one_search(client, args.base, token, QUESTIONS[0])
            if "chat" in kinds:
                await one_chat(client, args.base, token, QUESTIONS[0])

        rows: list[dict] = []
        for kind in kinds:
            for level in levels:
                row = await run_level(client, args.base, token, kind, level, args.n)
                rows.append(row)
                t = row["total"]
                print(f"[{kind}] 并发 {level}: p50={t['p50']}ms p95={t['p95']}ms "
                      f"p99={t['p99']}ms rps={row['rps']} err={row['err_pct']}%",
                      flush=True)

        # 服务端视角：拿环形缓冲里的分位表，和客户端数字对照
        server = {}
        try:
            h = {"Authorization": f"Bearer {token}"}
            r = await client.get(f"{args.base}/api/system/latency", headers=h)
            if r.status_code == 200:
                server = r.json()
        except Exception:  # noqa: BLE001
            pass

    print()
    print(markdown(rows))

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    payload = {
        "base": args.base,
        "levels": levels,
        "n": args.n,
        "rows": rows,
        "server_side": server,
        "generated_at": stamp,
    }
    path = outdir / f"probe-{stamp}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细已写入 {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
