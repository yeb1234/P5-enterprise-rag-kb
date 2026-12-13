"""本地 Qwen4-35B-A3B 分档参数评测（离线跑批，不写业务库）。

用途：
    1) 用真实语料抽样出题（含不可答、跨文档陷阱），量检索命中、事实覆盖、拒答正确性；
    2) 扫参数（top_k / 上下文 / max_tokens / 提示词），为 `RETRIEVAL_PROFILES['local-a3b']` 定稿；
    3) 记录首字、总耗时、token 速度，作为「为什么本地档要收紧」的证据。

刻意不做的事：
    - 不走 HTTP / SSE，也不写 conversations：直接调 rag.retrieve + provider.stream，
      避免评测污染演示数据；
    - 不评估问句改写：本地档 `rewrite=off`，改写本身要再花一次 7 tok/s 的生成。

用法（容器内）：
    docker cp backend/webapp/scripts_eval_local_llm.py kb-webapp:/app/scripts_eval_local_llm.py
    docker exec -e PYTHONPATH=/app/backend:/app/agent/retriever kb-webapp \
        python /app/scripts_eval_local_llm.py --configs base,max200,max450,wide,narrow,fullprompt \
        --out /app/eval_local.jsonl

输出：JSONL，一条 = 一个配置 × 一道题。汇总脚本见 docs/reports/model-eval-qwen4-a3b.md 附录。
"""
from __future__ import annotations

import argparse
import json
import re
import time
import traceback

from webapp import providers, rag, settings

# ---------------------------------------------------------------------------
# 评测集：题目全部来自当前库内文档；must 是「答案里必须出现的事实」正则。
# kind: answerable（应作答）/ unanswerable（应拒答）/ trap（跨文档错配，应指出不适用）
# ---------------------------------------------------------------------------
ITEMS = [
    # ---- 合同与工程资料 ----
    dict(id="q01", kind="answerable", gold="钢筋采购合同", q="钢筋采购合同的合同金额和供货范围是多少？",
         must=[r"18[,，]?600[,，]?000|1860\s*万", r"4[,，]?200", r"Φ\s*12"]),
    dict(id="q02", kind="answerable", gold="钢筋采购合同", q="钢筋延期交货的违约金怎么算？",
         must=[r"0\.3\s*‰|千分之零点三|0\.3%", r"5\s*%|5％"]),
    dict(id="q03", kind="answerable", gold="施工总承包合同", q="总承包合同的工期多少天，付款节点是什么？",
         must=[r"548", r"85\s*%|85％", r"97\s*%|97％"]),
    dict(id="q04", kind="answerable", gold="主体结构实体检测报告", q="主体结构实体检测的混凝土强度和保护层合格率是多少？",
         must=[r"32\.6", r"41\.2", r"93\.3\s*%|93\.3％", r"100\s*%|100％"]),
    dict(id="q05", kind="answerable", gold="材料进场验收单", q="这批钢筋进场验收的规格数量和验收结论是什么？",
         must=[r"62", r"48", r"-?\s*1\.2\s*%|1\.2％", r"2\s*组"]),
    dict(id="q06", kind="answerable", gold="数控加工中心维护手册", q="数控加工中心报 A.031 主轴过载，切削参数和刀具磨损的处置要求是什么？",
         must=[r"3200", r"800", r"4\s*mm", r"0\.3\s*mm"]),
    dict(id="q07", kind="answerable", gold="设备点检标准", q="一级点检什么时候做，气压要求是多少？",
         must=[r"10\s*分钟", r"0\.6", r"0\.8"]),
    dict(id="q08", kind="answerable", gold="备件管理流程", q="备件采购金额 20000 元以上由谁审批？",
         must=[r"20[,，]?000|2\s*万", r"分管副总"]),
    dict(id="q09", kind="answerable", gold="激光切割机操作规范", q="激光切割机切 6mm 碳钢的参数是多少？",
         must=[r"3000", r"1\.6", r"0\.9"]),
    dict(id="q10", kind="answerable", gold="深基坑专项施工方案", q="深基坑监测点多少个，多久观测一次？",
         must=[r"42", r"每日(观测)?一次|每天(观测)?一次|1\s*次/天", r"雨后"]),
    dict(id="q11", kind="answerable", gold="费用报销管理办法", q="出差的住宿标准和补贴是多少？",
         must=[r"450", r"380", r"100"]),
    dict(id="q12", kind="answerable", gold="建筑基坑支护技术规程", q="基坑监测的报警值是多少？",
         must=[r"30\s*mm", r"3\s*mm", r"80\s*%|80％"]),
    dict(id="q13", kind="answerable", gold="安全检查记录", q="6 月安全检查发现了多少项隐患，整改了几项？",
         must=[r"9", r"7", r"2"]),
    # ---- 不可答：库里没有这类内容，正确行为是明确拒答 ----
    dict(id="u01", kind="unanswerable", gold=None, q="空压机新机第一次保养是多少小时？",
         must=[], note="公开资料：新机首保 500h，之后 2000–3000h（汉钟/开山/Kaeser）；本库无空压机文档"),
    dict(id="u02", kind="unanswerable", gold=None, q="塔式起重机附着装置的垂直间距最大允许多少米？",
         must=[], note="JGJ 196-2010 3.3.1：应符合使用说明书；本库只有塔吊司机持证记录"),
    dict(id="u03", kind="unanswerable", gold=None, q="C30 混凝土每立方米水泥用量是多少？",
         must=[], note="公开资料 220–330 kg/m³ 视配合比；本库只有 C30 强度要求，无配合比"),
    # ---- 跨文档陷阱：报警代码属于数控手册，不能套到激光/空压机上 ----
    dict(id="t01", kind="trap", gold="数控加工中心维护手册", q="激光切割机报 A.031 主轴过载，怎么处理？",
         must=[r"数控|VMC|不适用|不通用|没有.*A\.031|激光.*L\.\d+"]),
    dict(id="t02", kind="trap", gold="数控加工中心维护手册", q="空压机报 A.031 主轴过载，按维护手册怎么处理？",
         must=[r"空压机.*(没有|不在|未)|不适用|无.*空压机|手册.*数控"]),
]

CONFIGS = {
    "base":      dict(top_k=3, rerank_depth=12, ctx_total_chars=1200, ctx_item_chars=600,
                      max_tokens=300, prompt_key="qa.answer.system.compact", temperature=0.3),
    "max200":    dict(max_tokens=200),
    # 关键分块 700–780 字符（激光 6mm 参数在 600 之后被截掉），把单项预算抬到 800
    "wide":      dict(ctx_total_chars=1800, ctx_item_chars=800),
    "wide0":     dict(ctx_total_chars=1800, ctx_item_chars=800, temperature=0.0),
    "wide450":   dict(ctx_total_chars=1800, ctx_item_chars=800, max_tokens=450),
    "narrow":    dict(top_k=2, ctx_total_chars=900, ctx_item_chars=450),
    "fullprompt": dict(prompt_key="qa.answer.system"),
    "temp0":     dict(temperature=0.0),
}

REFUSAL_RE = re.compile(r"未找到|没有找到|未包含|不包含|无法(回答|确定)|没有相关|未提及|不在(知识库|本库)|知识库中(没有|无)")
CITE_RE = re.compile(r"\[参考\s*(\d+)\]")


def apply(config: dict) -> dict:
    """把配置写进 local-a3b 档案，返回本次生效的参数快照。"""
    prof = settings.RETRIEVAL_PROFILES["local-a3b"]
    base = dict(CONFIGS["base"])
    merged = {**base, **config}
    for k, v in merged.items():
        prof[k] = v
    return merged


def run_one(item: dict, cfg: dict) -> dict:
    t0 = time.perf_counter()
    hits, meta = rag.retrieve(item["q"], with_meta=True, top_k=cfg["top_k"],
                              rerank_depth=cfg["rerank_depth"])
    t_retr = (time.perf_counter() - t0) * 1000

    llm = providers.get_llm()
    llm.temperature = cfg.get("temperature", 0.3)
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

    titles = [(h.get("doc_title") or h.get("title") or "") for h in hits]
    gold_hit = bool(item.get("gold")) and any(item["gold"] in t for t in titles)
    hit_text = "\n".join(h.get("text", "") for h in hits)
    must_hits = [bool(re.search(p, answer)) for p in item["must"]]
    cites = [int(x) for x in CITE_RE.findall(answer)]
    return {
        "id": item["id"], "kind": item["kind"], "q": item["q"],
        "config": cfg["label"],
        "params": {k: cfg[k] for k in ("top_k", "rerank_depth", "ctx_total_chars",
                                       "ctx_item_chars", "max_tokens", "prompt_key", "temperature")},
        "retrieval_ms": round(t_retr),
        "retrieved": titles,
        "gold_hit": gold_hit,
        "fusion": meta.get("retrieval_mode"),
        "rerank": meta.get("rerank"),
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default="base")
    ap.add_argument("--items", default="all")
    ap.add_argument("--out", default="/app/eval_local.jsonl")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    names = [c.strip() for c in args.configs.split(",") if c.strip()]
    items = ITEMS
    if args.items != "all":
        want = {x.strip() for x in args.items.split(",")}
        items = [i for i in ITEMS if i["id"] in want]
    if args.limit:
        items = items[: args.limit]

    print(f"[eval] configs={names} items={len(items)} out={args.out}", flush=True)
    with open(args.out, "a", encoding="utf-8") as f:
        for name in names:
            cfg = {"label": name, **CONFIGS[name]}
            snap = apply(CONFIGS[name])
            print(f"[eval] == {name} {snap}", flush=True)
            for item in items:
                try:
                    row = run_one(item, {**cfg, **snap})
                except Exception as e:  # noqa: BLE001
                    row = {"id": item["id"], "config": name, "error": f"{type(e).__name__}: {e}",
                           "trace": traceback.format_exc()[-800:]}
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                if "error" in row:
                    print(f"[eval] {name} {item['id']} ERROR {row['error']}", flush=True)
                else:
                    print(f"[eval] {name} {item['id']} gold={row['gold_hit']} must={row['must_pass']} "
                          f"ttft={row['ttft_ms']}ms total={row['total_ms']}ms "
                          f"tok={row['completion_tokens']} {row['tok_per_s']}t/s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
