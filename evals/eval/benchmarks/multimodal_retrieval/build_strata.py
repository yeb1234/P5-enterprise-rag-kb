"""构建「多模态 × 难度」分层检索样本集 v1。

语料：Panasonic 工业文档（7,495 页 / 23,617 块，已有向量缓存）
标注：沿用 Industrial-Instruction 的 gold 页对齐（gold documents -> page_id 精确子串匹配）

分层规则（优先级高→低）：
  H  高难：gold 页 ≥2（多文档）或 gold 页字符数 > 5000（长页）
  P  表格：gold 页含 <table>
  I  图片：gold 页含图片占位 ![...](asset:...)
  T  文字：其余（纯文字、单文档、短页）

产物：evals/eval/benchmarks/multimodal_retrieval/data/strata_v1.jsonl
"""
from __future__ import annotations

import bisect
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"
OUT = Path(__file__).resolve().parent / "data"

TOKEN = re.compile(r"[a-z0-9]+")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def stem_of(q: str) -> str:
    i = q.find("Options:")
    return (q[:i] if i >= 0 else q).strip()


def main() -> None:
    pages = [json.loads(x) for x in (DATA / "corpus_pages_clean.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    anchored = {
        json.loads(x)["page_id"]: json.loads(x)["md_content"]
        for x in (DATA / "corpus_pages_imganchored.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    }
    qa = [json.loads(x) for x in (DATA / "qa_test_pana_v1.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]

    starts, buf, pos = [], [], 0
    for pg in pages:
        starts.append(pos)
        t = norm(pg["md_content"])
        buf.append(t)
        pos += len(t) + 1
    big = "\x00".join(buf)

    def locate(text: str) -> str | None:
        key = norm(text)[:80]
        if len(key) < 20:
            return None
        i = big.find(key)
        return pages[bisect.bisect_right(starts, i) - 1]["page_id"] if i >= 0 else None

    feat = {}
    for pg in pages:
        pid = pg["page_id"]
        md = pg["md_content"]
        anc = anchored.get(pid, "")
        feat[pid] = {
            "chars": len(md),
            "has_table": "<table" in md.lower(),
            "has_image": "![图" in anc,
        }

    rows = []
    for i, r in enumerate(qa):
        gold = sorted({g for g in ({locate(d) for d in r["documents"]}) if g})
        if not gold:
            continue
        f = [feat[g] for g in gold]
        multi = len(gold) >= 2
        long_page = max(x["chars"] for x in f) > 5000
        has_table = any(x["has_table"] for x in f)
        has_image = any(x["has_image"] for x in f)
        if multi or long_page:
            stratum, difficulty = "H", "hard"
        elif has_table:
            stratum, difficulty = "P", "medium"
        elif has_image:
            stratum, difficulty = "I", "medium"
        else:
            stratum, difficulty = "T", "easy"
        rows.append(
            {
                "qid": f"pana-{i}",
                "index": i,
                "question": stem_of(r["question"]),
                "answer": r["answer"],
                "gold_pages": gold,
                "n_gold_pages": len(gold),
                "stratum": stratum,
                "difficulty": difficulty,
                "gold_chars_max": max(x["chars"] for x in f),
                "gold_has_table": has_table,
                "gold_has_image": has_image,
                "gold_multi_doc": multi,
            }
        )

    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / "strata_v1.jsonl"
    out.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in rows) + "\n", encoding="utf-8")

    print("题目数:", len(rows), "| 对齐失败:", len(qa) - len(rows))
    print("分层:", dict(sorted(Counter(x["stratum"] for x in rows).items())))
    print("难度:", dict(sorted(Counter(x["difficulty"] for x in rows).items())))
    print("多文档:", sum(1 for x in rows if x["gold_multi_doc"]), "| 长页:", sum(1 for x in rows if x["gold_chars_max"] > 5000))
    for s in ("T", "P", "I", "H"):
        sel = [x for x in rows if x["stratum"] == s]
        if sel:
            print(f"  {s}: n={len(sel)} 平均 gold 页={sum(x['n_gold_pages'] for x in sel)/len(sel):.2f} "
                  f"平均最长页={sum(x['gold_chars_max'] for x in sel)/len(sel):.0f} 字符")
            print(f"     样例: {sel[0]['question'][:90]}")


if __name__ == "__main__":
    main()
