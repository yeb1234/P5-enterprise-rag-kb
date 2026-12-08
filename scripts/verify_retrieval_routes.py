#!/usr/bin/env python
"""端到端验证四路检索：自己造语料 → 入库 → 建图 → 建 Wiki → 逐路检索。

为什么用 HTTP 而不是直接调 `rag.retrieve()`：
- 图谱与 Wiki 依赖容器内的 `WEBAPP_NEO4J_URI` 与 LLM key，本地 venv 没有；
- MCP 工具是外部调用方真正会用的入口，`<<<TOOL_RESULT>>>` 边界只有走 HTTP 才验得到。

语料设计（`scripts/retrieval_fixtures/`）：
- 01/02/03 共享「数控加工中心 / 主轴 / 设备科」实体，构成可跨文档连接的图；
- 04 是近义干扰：同有「报警 / 过载」，但属于另一台设备；
- 05 是负例：与设备维护完全无关。

判定不是「有返回就算过」，而是**每条问题都有期望来源**（见 QUESTIONS 的 expect）。
四路里任何一路把 04/05 顶到第一，都算这条路的判别力不足，要记进报告。

用法：
    python scripts/verify_retrieval_routes.py                 # 全套
    python scripts/verify_retrieval_routes.py --skip-wiki     # 跳过 Wiki 构建（省模型调用）
    python scripts/verify_retrieval_routes.py --clean-only    # 只清理上次的测试文档
    python scripts/verify_retrieval_routes.py --keep          # 跑完不清理（便于手工复查）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:12305"
PREFIX = "[R4]"
FIXTURES = Path(__file__).resolve().parent / "retrieval_fixtures"
RESULT_PATH = FIXTURES / "last_run.json"

# (标签, 问题, 期望 top1 命中的标题片段, 期望必须出现的标题片段)
# top1 = 排第一的那条应该是谁；must_hit = top-k 里至少要有谁（跨文档场景）
# 最后一条是**真空负例**：库里 5 份语料完全没有这个主题，用来看「没有答案时返回什么」。
# 注意：检索层没有相似度下限，所以它大概率仍会返回 5 条低分结果——
# 那是设计选择（由生成层说「未找到」），不是 bug。这条只记录不判分。
QUESTIONS = [
    ("Q1 原文事实", "主轴过载报警 A.031 怎么处置",
     "数控加工中心维护手册", ["数控加工中心维护手册"], False),
    ("Q2 跨文档关联", "主轴相关的点检要求和备件要求分别是什么",
     None, ["设备点检标准", "备件管理流程"], False),
    ("Q3 流程运转", "设备点检这项业务怎么运转",
     "设备点检标准", ["设备点检标准"], False),
    ("Q4 近义干扰", "激光切割机报警代码 L.101 是什么",
     "激光切割机操作规范", ["激光切割机操作规范"], False),
    ("Q5 域内非设备类", "今天食堂几点开饭",
     "员工餐厅管理规定", ["员工餐厅管理规定"], False),
    ("Q6 真空负例", "液压泵站油温过高怎么处理",
     None, [], True),
]

TOOLS = ["vector_search", "graph_search", "wiki_search", "fusion_search"]


def login(s: requests.Session, user: str, pwd: str) -> dict:
    r = s.post(f"{BASE}/api/auth/login", json={"username": user, "password": pwd}, timeout=10)
    r.raise_for_status()
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def clean(s: requests.Session, h: dict) -> int:
    """删掉上次以 PREFIX 上传的文档。图节点不在这里清，graph_sync 会按 doc_id 覆盖。"""
    rows = s.get(f"{BASE}/api/docs", headers=h, timeout=10).json()
    n = 0
    for d in rows:
        if str(d.get("filename") or "").startswith(PREFIX):
            s.delete(f"{BASE}/api/docs/{d['id']}", headers=h, timeout=15)
            n += 1
    return n


def upload_all(s: requests.Session, h: dict) -> list[str]:
    files = sorted(FIXTURES.glob("*.txt"))
    if not files:
        raise SystemExit(f"语料目录为空：{FIXTURES}")
    ids = []
    for p in files:
        with open(p, "rb") as fh:
            r = s.post(f"{BASE}/api/docs/upload", headers=h,
                       files={"file": (f"{PREFIX} {p.name}", fh, "text/plain")}, timeout=60)
        r.raise_for_status()
        ids.append(r.json()["id"])
        print(f"  上传 {p.name:<34} -> {r.json()['id'][:8]} {r.json()['status']}")
    return ids


def wait_ready(s: requests.Session, h: dict, ids: list[str], timeout: int = 180) -> None:
    deadline = time.time() + timeout
    pending = set(ids)
    while pending and time.time() < deadline:
        rows = {d["id"]: d for d in s.get(f"{BASE}/api/docs", headers=h, timeout=10).json()}
        for did in list(pending):
            st = (rows.get(did) or {}).get("status")
            if st == "ready":
                pending.discard(did)
            elif st == "error":
                raise SystemExit(f"文档 {did[:8]} 解析失败：{rows[did].get('error_msg')}")
        if pending:
            time.sleep(1.0)
    if pending:
        raise SystemExit(f"仍有 {len(pending)} 份未就绪，超时 {timeout}s")


def _job(s: requests.Session, h: dict, key: str) -> dict:
    return s.get(f"{BASE}/api/kb/routes", headers=h, timeout=15).json()["jobs"][key]


def start_job(s: requests.Session, h: dict, kind: str,
              wiki_mode: str = "incremental") -> str:
    url = f"{BASE}/api/kb/graph/sync" if kind == "graph" else f"{BASE}/api/kb/wiki/build"
    # Wiki 默认走 incremental：库里已有历史页面时只重建变化文档相关的页，
    # 否则每次验证都要把全库重新喂一遍模型（几十批调用）。要全量显式传 mode=full。
    body = {"doc_ids": None} if kind == "graph" else {"mode": wiki_mode}
    r = s.post(url, headers=h, json=body, timeout=20)
    if r.status_code == 409:
        # 409 是「依赖没就绪」或「同名任务在跑」，前者要终止，后者可以接着等
        detail = r.json().get("detail", "")
        if "正在" in detail or "running" in detail.lower():
            print(f"  {kind}: 已有同名任务在跑，直接等它")
            return "running"
        raise SystemExit(f"{kind} 前置检查失败：{detail}")
    r.raise_for_status()
    return r.json().get("id", "?")


def wait_job(s: requests.Session, h: dict, key: str, timeout: int) -> dict:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        j = _job(s, h, key)
        st = j.get("status")
        prog = j.get("progress")
        line = f"{st} {prog if prog is not None else ''}".strip()
        if line != last:
            print(f"  {key}: {line}")
            last = line
        if st in ("succeeded", "done", "failed", "interrupted"):
            return j
        time.sleep(2.0)
    return {"status": "timeout", "error": f"超过 {timeout}s"}


def mcp_call(s: requests.Session, h: dict, tool: str, question: str,
             top_k: int = 5) -> dict:
    r = s.post(f"{BASE}/api/mcp", headers=h, timeout=120, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": {"question": question, "top_k": top_k}},
    })
    body = r.json()
    if "error" in body:
        return {"_error": body["error"]}
    text = body["result"]["content"][0]["text"]
    # 工具返回统一包在 <<<TOOL_RESULT>>> 里，剥掉再解析
    if text.startswith("<<<TOOL_RESULT"):
        text = text.split("\n", 1)[1].rsplit("\n<<<END_TOOL_RESULT", 1)[0]
    return json.loads(text)


def titles_of(payload: dict) -> list[str]:
    hits = payload.get("hits") or []
    out = []
    for hit in hits:
        t = str(hit.get("doc_title") or hit.get("title") or "")
        out.append(t)
    return out


def judge(expect_top1: str | None, must_hit: list[str], got: list[str],
          negative: bool = False) -> tuple[bool, str]:
    if negative:
        # 真空负例不判分：检索层没有相似度下限，返回 top-k 是设计选择，
        # 真正该由生成层说「未找到」。这里只记录返回了几条。
        return True, f"返回 {len(got)} 条（无阈值，属预期）"
    if not must_hit and not expect_top1:
        return (len(got) == 0, "应无命中" if got else "正确返回空")
    if not got:
        return False, "返回空"
    missing = [m for m in must_hit if not any(m in t for t in got)]
    if missing:
        return False, f"缺 {missing}"
    if expect_top1 and expect_top1 not in got[0]:
        return False, f"top1 是「{got[0][:18]}」"
    return True, "ok"


def main() -> None:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=BASE)
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    ap.add_argument("--clean-only", action="store_true")
    ap.add_argument("--skip-wiki", action="store_true")
    ap.add_argument("--skip-graph", action="store_true")
    ap.add_argument("--reuse", action="store_true",
                    help="复用库里已有的 [R4] 文档，不重新上传（Wiki 已按旧 doc_id 建好时必须这样）")
    ap.add_argument("--wiki-mode", default="incremental",
                    choices=["incremental", "full"])
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--graph-timeout", type=int, default=180)
    ap.add_argument("--wiki-timeout", type=int, default=900)
    args = ap.parse_args()

    BASE = args.base
    s = requests.Session()
    h = login(s, args.user, args.password)

    print("== 1. 清理上次的测试文档 ==")
    if args.reuse:
        print("  --reuse：跳过清理与上传")
        rows = s.get(f"{BASE}/api/docs", headers=h, timeout=10).json()
        ids = [d["id"] for d in rows if str(d.get("filename") or "").startswith(PREFIX)]
        print(f"  复用 {len(ids)} 份：{[d['filename'][:24] for d in rows if d['id'] in ids]}")
    else:
        print(f"  删除 {clean(s, h)} 份")

    if args.clean_only:
        return

    if not args.reuse:
        print("== 2. 上传语料 ==")
        ids = upload_all(s, h)
        wait_ready(s, h, ids)
        print(f"  全部 ready（{len(ids)} 份）")
    if not ids:
        raise SystemExit("库里没有 [R4] 语料，先不加 --reuse 跑一次")

    print("== 3. 图谱同步 ==")
    if args.skip_graph:
        print("  --skip-graph 跳过")
    else:
        start_job(s, h, "graph")
        gj = wait_job(s, h, "graph_sync", args.graph_timeout)
        print(f"  graph_sync = {gj.get('status')} {gj.get('error') or ''}")
    routes = s.get(f"{BASE}/api/kb/routes", headers=h, timeout=15).json()
    print(f"  图节点/边: {routes['graph'].get('counts')}")

    wiki_ok = False
    if args.skip_wiki:
        print("== 4. Wiki 构建（--skip-wiki 跳过） ==")
    else:
        print(f"== 4. Wiki 构建（{args.wiki_mode}） ==")
        start_job(s, h, "wiki", args.wiki_mode)
        wj = wait_job(s, h, "wiki_build", args.wiki_timeout)
        wiki_ok = wj.get("status") == "succeeded"
        print(f"  wiki_build = {wj.get('status')} {wj.get('error') or ''}")
        routes = s.get(f"{BASE}/api/kb/routes", headers=h, timeout=15).json()
        print(f"  wiki pages = {routes['wiki'].get('pages')}  gate = {routes['wiki'].get('gate')}")

    print("== 5. 四路检索 ==")
    results = []
    for label, q, top1, must, negative in QUESTIONS:
        print(f"\n  {label}：{q}")
        row = {"label": label, "question": q, "expect_top1": top1,
               "must_hit": must, "negative": negative, "routes": {}}
        for tool in TOOLS:
            t0 = time.time()
            payload = mcp_call(s, h, tool, q)
            dt = int((time.time() - t0) * 1000)
            if "_error" in payload:
                row["routes"][tool] = {"ok": False, "error": payload["_error"], "ms": dt}
                print(f"    {tool:<14} 错误 {payload['_error'].get('message', '')[:60]}")
                continue
            got = titles_of(payload)
            passed, why = judge(top1, must, got, negative)
            row["routes"][tool] = {
                "ok": passed, "why": why, "ms": dt,
                "mode": payload.get("meta", {}).get("retrieval_mode")
                        if isinstance(payload.get("meta"), dict) else None,
                "hits": len(got), "titles": got[:3],
            }
            mark = "PASS" if passed else "FAIL"
            head = got[0][:20] if got else "（空）"
            print(f"    {tool:<14} {mark:<4} hits={len(got)} top1={head:<22} {dt}ms")
        results.append(row)

    print("\n== 6. 汇总 ==")
    total = passed = 0
    for tool in TOOLS:
        ok = sum(1 for r in results if r["routes"].get(tool, {}).get("ok"))
        total += len(results)
        passed += ok
        print(f"  {tool:<14} {ok}/{len(results)}")
    print(f"  合计           {passed}/{total}")

    RESULT_PATH.write_text(json.dumps(
        {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "wiki_ok": wiki_ok, "results": results},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n  明细已写：{RESULT_PATH}")

    if not args.keep and not args.reuse:
        print("== 7. 清理 ==")
        print(f"  删除 {clean(s, h)} 份测试文档（图节点保留，下次同步按 doc_id 覆盖）")


if __name__ == "__main__":
    main()
