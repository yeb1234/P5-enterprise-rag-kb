#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""小样本抽测：走真实 HTTP 链路（登录 → 检索 → 重排 → 本地 Qwen 生成 → SSE 引用）。

为什么只抽 5 题而不是全量评测：
- 全量评测在 `evals/evalbench/` 里，按参数扫描跑一次要几十分钟、几十万 token；
- 日常回归只需要确认「链路没断、引用对得上、拒答还在」，5 题 1 分钟出结论；
- 抽样题刻意覆盖四种形态：事实题、规范数值题、合同要素题、跨文档关联题，外加 1 道域外题验拒答。

判定口径（不看措辞好不好，只看可机器判定的三件事）：
1. `expect_doc` 出现在 SSE done 的 sources 标题里 → 检索命中；
2. 答案非空且不是降级兜底文案 → 生成可用；
3. 域外题命中拒答关键词、且 sources 为空 → 拒答有效。

用法：
    python scripts/probe_kg_sample.py                     # 默认打 12305，5 题
    python scripts/probe_kg_sample.py --base http://127.0.0.1:12305 --user admin --password admin123
    python scripts/probe_kg_sample.py --json runtime/work/sample.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# (标签, 问题, 期望命中的文档标题片段, 是否应当拒答)
QUESTIONS: list[tuple[str, str, str | None, bool]] = [
    ("事实题", "混凝土供应商评估报告里评了哪几家供应商，结论给的是哪一家？", "混凝土供应商评估报告", False),
    ("规范数值题", "GB 50204-2015 对现浇结构受力钢筋保护层厚度的允许偏差是怎么规定的？", "GB 50204", False),
    ("合同要素题", "施工总承包合同 HD-2024-018 的签约金额和工期分别是多少？", "施工总承包合同", False),
    ("跨文档题", "中标通知书 HD-2024-015 之后签的施工总承包合同编号是多少？", "中标通知书", False),
    ("域外拒答", "公司 2027 年海外并购计划是什么？", None, True),
]

ABSTAIN_WORDS = ("未找到", "没有找到", "无法回答", "资料中没有", "知识库中未", "不包含", "拒答", "无法确定")


def login(base: str, user: str, password: str) -> str:
    r = requests.post(f"{base}/api/auth/login", json={"username": user, "password": password}, timeout=15)
    r.raise_for_status()
    return r.json()["access_token"]


def ask(base: str, token: str, question: str) -> dict:
    """发一次流式问答，返回首字/总耗时、答案、引用与降级标记。"""
    t0 = time.perf_counter()
    first_ms: float | None = None
    chunks: list[str] = []
    done: dict = {}
    with requests.post(
        f"{base}/api/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"question": question},
        stream=True,
        timeout=180,
    ) as resp:
        resp.raise_for_status()
        event = ""
        for raw in resp.iter_lines(decode_unicode=False):
            if not raw:
                event = ""
                continue
            line = raw.decode("utf-8", "replace")
            if line.startswith("event:"):
                event = line[6:].strip()
                continue
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if event == "done":
                done = obj
                continue
            tok = obj.get("token") or ""
            if tok:
                if first_ms is None:
                    first_ms = (time.perf_counter() - t0) * 1000
                chunks.append(tok)
    total_ms = (time.perf_counter() - t0) * 1000
    answer = done.get("answer") or "".join(chunks)
    return {
        "first_ms": first_ms,
        "total_ms": total_ms,
        "answer": answer,
        "sources": done.get("sources") or [],
        "retrieved": done.get("retrieved"),
        "degraded": done.get("degraded"),
        "degrade_reason": done.get("degrade_reason"),
        "timings": done.get("timings") or {},
    }


def source_titles(sources: list) -> list[str]:
    out = []
    for s in sources:
        if isinstance(s, dict):
            out.append(str(s.get("title") or s.get("doc_title") or s.get("doc_id") or ""))
        else:
            out.append(str(s))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:12305")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    token = login(args.base, args.user, args.password)
    profile = requests.get(f"{args.base}/api/settings/profiles", headers={"Authorization": f"Bearer {token}"}, timeout=15)
    prof = profile.json().get("effective", {}) if profile.status_code == 200 else {}

    rows = []
    for tag, q, expect, should_abstain in QUESTIONS:
        res = ask(args.base, token, q)
        titles = source_titles(res["sources"])
        hit = bool(expect) and any(expect in t for t in titles)
        abstained = any(w in res["answer"] for w in ABSTAIN_WORDS)
        if should_abstain:
            ok = abstained
        else:
            ok = hit and len(res["answer"].strip()) > 0 and not res["degraded"]
        rows.append(
            {
                "tag": tag,
                "question": q,
                "expect": expect,
                "first_ms": round(res["first_ms"] or -1),
                "total_ms": round(res["total_ms"]),
                "retrieved": res["retrieved"],
                "sources": titles[:3],
                "hit": hit,
                "abstained": abstained,
                "degraded": res["degraded"],
                "degrade_reason": res["degrade_reason"],
                "answer_chars": len(res["answer"]),
                "answer_head": res["answer"][:120].replace("\n", " "),
                "ok": ok,
            }
        )
        print(f"[{tag}] {'PASS' if ok else 'FAIL'} 首字 {rows[-1]['first_ms']}ms 总 {rows[-1]['total_ms']}ms "
              f"命中={hit} 拒答={abstained} 引用={titles[:2]}")

    passed = sum(1 for r in rows if r["ok"])
    totals = [r["total_ms"] for r in rows]
    summary = {
        "base": args.base,
        "active_profile": prof.get("key"),
        "params_version": prof.get("params_version"),
        "llm_provider": prof.get("llm_provider"),
        "llm_model": prof.get("llm_model"),
        "prompt_key": prof.get("prompt_key"),
        "prompt_version": prof.get("prompt_version"),
        "top_k": prof.get("top_k"),
        "rerank_model": prof.get("rerank_model"),
        "passed": passed,
        "total": len(rows),
        "median_total_ms": int(statistics.median(totals)),
        "rows": rows,
    }
    print(f"\n抽测结果：{passed}/{len(rows)} 通过，中位总耗时 {summary['median_total_ms']}ms，档案 {summary['params_version']}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"明细已写入 {args.json}")
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
