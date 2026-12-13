"""分层 RAG 答题：deepseek-v4.1-flash（外部网关）+ 检索证据 top-k。

    python evals/eval/benchmarks/multimodal_retrieval/run_gen.py --per-stratum 40 --conc 12

口径：
  答案准确率 = 多选题集合完全一致（exact）
  证据命中   = top-k 证据里含 gold 页
  条件准确率 = 仅统计「证据命中」的题，衡量读证据+整合的能力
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
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"

SYSTEM = "You are an industrial technical assistant. Answer only from the given evidence and reply with option letters only."
SYSTEM_MULTI = (
    "You are an industrial technical assistant. Answer only from the given evidence. "
    "Many questions have more than one correct option: judge every option separately against the evidence, "
    "then reply with all supported letters in order, e.g. A or A,C. Never stop at the first correct option."
)
SYSTEM_CAUTIOUS = (
    "You are an industrial technical assistant. Answer only from the given evidence. "
    "Most questions have exactly one correct option: reply with that single letter. "
    "Add further letters only when the evidence explicitly states that another option is also true; "
    "do not add a letter just because it sounds plausible. Reply with letters only, e.g. A or A,C."
)
SYSTEM_AUDIT = (
    "You are an industrial technical assistant. Answer only from the given evidence. "
    "Judge each option separately against the evidence, one line per option, e.g.\n"
    "A: YES - short quote or reason\nB: NO - short reason\n"
    "Then finish with one final line and nothing after it:\n"
    "ANSWER: A,C"
)
LETTERS = "ABCDEFGH"

_TABLE_RE = re.compile(r"<table[^>]*>.*?</table>", re.I | re.S)
_PAGE_RE = re.compile(r"^(?P<doc>.*)_p(?P<page>\d+)$")


def page_label(page_id: str, total_pages: dict[str, int]) -> str:
    m = _PAGE_RE.match(page_id)
    if not m:
        return page_id
    doc, page = m.group("doc"), int(m.group("page")) + 1
    total = total_pages.get(doc)
    return f"doc={doc} page={page}/{total}" if total else f"doc={doc} page={page}"


def _truncate_table(table_html: str, budget: int) -> str:
    """把表格截到 budget 内，但保留表头与「还有多少行」的说明。"""
    from table_index import _rows_of, _cell_text  # 同目录复用解析

    rows = _rows_of(table_html)
    if not rows:
        return table_html[:budget]
    head, body = rows[0], rows[1:] or rows
    lines, used = [], 0
    for i, r in enumerate([head] + body if len(rows) > 1 else body):
        line = " | ".join(c for c in r)
        if used + len(line) + 1 > budget and i > 1:
            lines.append(f"…（表未完整，余 {len(body) - (i - 1)} 行）")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)[:budget]


def pack_page(md: str, budget: int, keep_table: bool) -> str:
    """按预算打包一页：keep_table=True 时优先保住表格，宁可砍正文尾巴。"""
    if not keep_table:
        return md[:budget]
    pieces, pos = [], 0
    for m in _TABLE_RE.finditer(md):
        pieces.append(("text", md[pos:m.start()]))
        pieces.append(("table", m.group(0)))
        pos = m.end()
    pieces.append(("text", md[pos:]))

    out, used = [], 0
    for kind, seg in pieces:
        if not seg.strip():
            continue
        remain = budget - used
        if remain <= 80:
            break
        if len(seg) <= remain:
            out.append(seg)
            used += len(seg)
        elif kind == "table":
            piece = _truncate_table(seg, remain)
            out.append(piece)
            used = budget
            break
        else:
            out.append(seg[:remain])
            used = budget
            break
    return "".join(out)



def parse_letters(text: str, valid: list[str]) -> list[str]:
    if not text:
        return []
    up = text.upper()
    pool = re.findall(r"\b([A-H])\b", up)
    out = []
    for c in pool:
        if c in valid and c not in out:
            out.append(c)
    if not out:
        out = [c for c in up if c in valid][:4]
    return sorted(set(out))


def gold_letters(answer) -> list[str]:
    if isinstance(answer, (list, tuple)):
        letters = []
        for a in answer:
            letters.extend(re.findall(r"[A-H]", str(a).upper()))
        return sorted(set(letters))
    return sorted(set(re.findall(r"[A-H]", str(answer).upper())))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-stratum", type=int, default=40)
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--conc", type=int, default=12)
    ap.add_argument("--tag", default="v41-top5")
    ap.add_argument("--evidence-chars", type=int, default=1200)
    ap.add_argument("--only-stratum", default="", help="只跑某几层，逗号分隔，如 P,H")
    ap.add_argument("--pack", choices=("plain", "table"), default="plain",
                    help="plain=原口径按字符硬截；table=保表格完整、表头随行、带 doc/page 标签")
    ap.add_argument("--seed", type=int, default=20261130)
    ap.add_argument("--detail-tag", default="", help="用哪套检索明细，空=bge-m3 默认；如 qwen3-8b")
    ap.add_argument("--system", choices=("base", "multi", "cautious", "audit"), default="base",
                    help="base=原提示词；multi=显式要求逐项判断多选题；cautious=默认单选、有明证才多选；audit=逐项判定+ANSWER 行")
    args = ap.parse_args()

    from webapp.envfile import load_env

    load_env()
    base = os.environ["DISCOVERY_BASE_URL"].rstrip("/")
    key = os.environ["DISCOVERY_API_KEY"]
    model = os.environ["DISCOVERY_MODEL"]
    sys_prompt = {"multi": SYSTEM_MULTI, "cautious": SYSTEM_CAUTIOUS, "audit": SYSTEM_AUDIT}.get(args.system, SYSTEM)

    strata = [json.loads(x) for x in (HERE / "data" / "strata_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    qa = [json.loads(x) for x in (DATA / "qa_test_pana_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    pages = {
        json.loads(x)["page_id"]: json.loads(x)["md_content"]
        for x in (DATA / "corpus_pages_clean.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    detail_name = f"retrieval_strata_detail_{args.detail_tag}.jsonl" if args.detail_tag else "retrieval_strata_detail.jsonl"
    detail = [json.loads(x) for x in (HERE / "results" / detail_name).read_text(encoding="utf-8").splitlines() if x.strip()]
    order_by_index = {d["index"]: d for d in detail}
    total_pages: dict[str, int] = {}
    for pid in pages:
        m = _PAGE_RE.match(pid)
        if m:
            total_pages[m.group("doc")] = max(total_pages.get(m.group("doc"), 0), int(m.group("page")) + 1)

    rng = random.Random(args.seed)
    picked = []
    only = [s.strip().upper() for s in args.only_stratum.split(",") if s.strip()]
    for s in ("T", "I", "P", "H"):
        if only and s not in only:
            continue
        pool = [x for x in strata if x["stratum"] == s]
        rng.shuffle(pool)
        picked.extend(sorted(pool[: args.per_stratum], key=lambda x: x["index"]))

    def one(item):
        idx = item["index"]
        d = order_by_index[idx]
        # 用重排后的页序（若可用），否则退回向量序 —— 生产里就是用重排后的结果
        pages_rank = d.get("rr_pages") or d.get("vec_pages") or []
        # 同一页会被多个 chunk 命中，按页去重后再补位，否则 top5 可能只剩 1 页
        ev = []
        for p in pages_rank:
            if p in pages and p not in ev:
                ev.append(p)
            if len(ev) >= args.top_k:
                break
        blocks = "\n\n".join(
            f"[{page_label(p, total_pages)} rank={i}]\n{pack_page(pages[p], args.evidence_chars, args.pack == 'table')}"
            for i, p in enumerate(ev, 1)
        )
        q = qa[idx]["question"]
        prompt = f"Evidence:\n{blocks}\n\nQuestion:\n{q}\n\nReply with the correct option letter(s) only, e.g. A or A,C."
        body = {
            "model": model,
            "messages": [{"role": "system", "content": sys_prompt}, {"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 1024 if args.system == "audit" else 512,
            "thinking": {"type": "disabled"},
        }
        req = urllib.request.Request(
            base + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
        )
        t0 = time.perf_counter()
        txt, err = "", None
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    resp = json.loads(r.read().decode())
                txt = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                err = None
                break
            except urllib.error.HTTPError as exc:
                err = f"HTTPError {exc.code}"
                if exc.code in (429, 500, 502, 503, 504):
                    time.sleep(5 * (attempt + 1) + random.random() * 3)
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
                time.sleep(3 * (attempt + 1))
        lat = round((time.perf_counter() - t0) * 1000, 1)

        n_opts = len(re.findall(r"\b[A-H]\.", q))
        valid = [chr(65 + i) for i in range(max(n_opts, 4))]
        pred = parse_letters(txt, valid)
        if args.system == "audit":
            m = re.findall(r"ANSWER\s*[:：]\s*([A-H][A-H,\s]*)", txt.upper())
            pred = sorted(set(re.findall(r"[A-H]", m[-1]))) if m else pred
        gold = gold_letters(qa[idx]["answer"])
        gold_set = set(item["gold_pages"])
        hit = bool(gold_set & set(ev))
        return {
            "qid": item["qid"],
            "index": idx,
            "stratum": item["stratum"],
            "difficulty": item["difficulty"],
            "n_gold_pages": item["n_gold_pages"],
            "gold": gold,
            "pred": pred,
            "exact": set(pred) == set(gold),
            "evidence_hit": hit,
            "evidence": ev,
            "raw": txt[:200],
            "error": err,
            "latency_ms": lat,
        }

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.conc) as ex:
        rows = list(ex.map(one, picked))
    wall = time.perf_counter() - t0

    def agg(sel):
        if not sel:
            return None
        hit = [r for r in sel if r["evidence_hit"]]
        return {
            "n": len(sel),
            "exact": round(sum(r["exact"] for r in sel) / len(sel), 4),
            "evidence_hit": round(len(hit) / len(sel), 4),
            "exact_given_hit": round(sum(r["exact"] for r in hit) / len(hit), 4) if hit else None,
            "errors": sum(1 for r in sel if r["error"]),
            "latency_p50_ms": round(statistics.median([r["latency_ms"] for r in sel]), 1),
        }

    summary = {
        "tag": args.tag,
        "model": model,
        "top_k": args.top_k,
        "pack": args.pack,
        "system": args.system,
        "evidence_chars": args.evidence_chars,
        "n": len(rows),
        "wall_s": round(wall, 1),
        "overall": agg(rows),
        "by_stratum": {s: agg([r for r in rows if r["stratum"] == s]) for s in ("T", "I", "P", "H")},
        "by_difficulty": {d: agg([r for r in rows if r["difficulty"] == d]) for d in ("easy", "medium", "hard")},
    }
    res = HERE / "results"
    res.mkdir(exist_ok=True)
    (res / f"{args.tag}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )
    (res / f"{args.tag}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"wall={wall:.0f}s model={model} top_k={args.top_k}")
    print("| 分层 | n | 答案准确率 | 证据命中 | 命中后答对 | 错误 | p50 ms |")
    print("|---|---|---|---|---|---|---|")
    for s, v in summary["by_stratum"].items():
        if v:
            print(f"| {s} | {v['n']} | {v['exact']:.3f} | {v['evidence_hit']:.3f} | "
                  f"{(v['exact_given_hit'] or 0):.3f} | {v['errors']} | {v['latency_p50_ms']:.0f} |")
    o = summary["overall"]
    print(f"| 全部 | {o['n']} | {o['exact']:.3f} | {o['evidence_hit']:.3f} | "
          f"{(o['exact_given_hit'] or 0):.3f} | {o['errors']} | {o['latency_p50_ms']:.0f} |")
    print("\n难度：", {k: (v["n"], v["exact"]) for k, v in summary["by_difficulty"].items() if v})


if __name__ == "__main__":
    main()
