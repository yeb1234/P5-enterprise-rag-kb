"""四条解析路径的小样本收敛测试（松下 Industrial-Instruction 语料）。

要回答的问题不是「哪条路最准」，而是「什么输入该走哪条、兜底什么时候触发」：

| lane | 输入 | 期望走法 | 判据 |
|---|---|---|---|
| L1 text | 页级 Markdown（有文本层） | 直接切分，不进模型 | 字符保留率、块数、表格行是否还在 |
| L2 image | 文档内嵌图（表格/图表/照片） | 多模态结构化 | 类型可判、表格可还原、型号召回 |
| L3 pdf | 合成 PDF（文本层 + 表格） | MinerU 优先，pypdf 兜底 | parser、字符比、表格行还原 |
| L4 fallback | 近空页（纯图/扫描） | MinerU 拿不到字 → 视觉兜底 | 触发率、补充字符、型号召回 |

样本全部取自松下语料（7,495 页 / 9,143 图），产物落在
`.data/industrial-instruction/parse_lane/`，可重算。

用法：
    $env:PYTHONPATH='C:\\FinalProjectYeb\\P5F 企业级知识库项目'
    .\\.venv\\Scripts\\python.exe evalfmt\\industrial\\parse_lane_eval.py --n-text 8 --n-image 12 --n-pdf 3 --n-fallback 4
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

DATA = ROOT / ".data" / "industrial-instruction"
OUT_DIR = DATA / "parse_lane"
CLEAN = DATA / "corpus_pages_clean.jsonl"
RAW = DATA / "corpus_pages.jsonl"
MANIFEST = DATA / "image_manifest.jsonl"
ASSETS = DATA / "assets"

VISION_PROMPT = (
    "把这张工业技术文档里的图片转成可检索的结构化文本。严格按下面格式输出，不要额外解释：\n"
    "TYPE: 表格 / 折线图 / 柱状图 / 示意图 / 产品照片 / 其他\n"
    "CONTENT: 如果是表格，输出 markdown 表格（保留全部行列，不要省略）；"
    "如果是图表，写清坐标轴、单位、关键数据点；如果是示意图或照片，描述结构、部件与标注\n"
    "CODES: 图中出现的型号/料号，一行一个，原样照抄；没有就写 NONE\n"
    "SUMMARY: 一句话说明这张图在讲什么\n"
    "只写图中确实存在的内容，不要推测，不要补充。"
)

CODE_RE = re.compile(r"^(?=.*[0-9])[A-Za-z0-9][A-Za-z0-9\-./_]{3,31}$")


def _jsonl(path: Path):
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            yield json.loads(line)


def _pipe_rows(md: str) -> int:
    return sum(1 for l in (md or "").split("\n") if l.strip().startswith("|"))


def _max_table_run(md: str) -> tuple[int, int]:
    """最长连续管道行数 + 最大列数，用来区分「真表格」和「Call | 电话」这种伪表格。"""
    best = cur = cols = 0
    for line in (md or "").split("\n"):
        if line.strip().startswith("|"):
            cur += 1
            best = max(best, cur)
            cols = max(cols, line.count("|") - 1)
        else:
            cur = 0
    return best, cols


# ---------------------------------------------------------------- 样本

def build_samples(args) -> dict:
    pages = list(_jsonl(CLEAN))
    manifest = list(_jsonl(MANIFEST))

    rnd = random.Random(args.seed)

    # 文本页：无真表格、字符在 800-2000
    text_pool = [p for p in pages
                 if _max_table_run(p["md_content"])[0] < 3 and 800 <= p["chars"] <= 2000]
    text = rnd.sample(text_pool, min(args.n_text, len(text_pool)))

    # 表格页：最长连续管道行 >= 4 且列数 >= 3
    table_pool = [p for p in pages
                  if _max_table_run(p["md_content"])[0] >= 4 and _max_table_run(p["md_content"])[1] >= 3]
    table_pool.sort(key=lambda p: -_max_table_run(p["md_content"])[0])
    tables = table_pool[: args.n_pdf]

    # 图：按体积三分层抽，避免全挑到同一类
    imgs = sorted(manifest, key=lambda m: m.get("bytes") or 0)
    thirds = [imgs[: len(imgs) // 3], imgs[len(imgs) // 3: 2 * len(imgs) // 3],
              imgs[2 * len(imgs) // 3:]]
    per = max(1, args.n_image // 3)
    picked = []
    for grp in thirds:
        picked.extend(rnd.sample(grp, min(per, len(grp))))
    picked = picked[: args.n_image]

    # 兜底样本：松下语料是「已解析好的页级 Markdown」，纯扫描页在清洗阶段就被丢了
    # （15 个近空页全都没有内联图），所以没法从原库里直接取。
    # 这里自己造：拿带文字的图铺满一页 PDF，得到真正「无文本层」的输入。
    seen, blanks = set(), []
    for m in rnd.sample(manifest, len(manifest)):
        if m["page_id"] in seen or (m.get("bytes") or 0) < 30_000:
            continue
        seen.add(m["page_id"])
        blanks.append(m)
        if len(blanks) >= args.n_fallback:
            break

    return {"text": text, "tables": tables, "images": picked, "blanks": blanks}


# ---------------------------------------------------------------- vision

def call_vision(b64: str, prompt: str, model: str, base: str, key: str) -> dict:
    from evalfmt.industrial.build_image_qa import call_vision as _cv
    t0 = time.time()
    text = _cv(base, key, model, b64, prompt)
    return {"text": text, "ms": int((time.time() - t0) * 1000)}


def parse_vision(text: str) -> dict:
    out = {"type": "", "content": "", "codes": [], "summary": ""}
    cur = None
    for line in (text or "").split("\n"):
        m = re.match(r"^(TYPE|CONTENT|CODES|SUMMARY)\s*[:：]\s*(.*)$", line.strip())
        if m:
            cur = m.group(1)
            val = m.group(2).strip()
            if cur == "CODES":
                if val and val.upper() != "NONE" and CODE_RE.match(val):
                    out["codes"].append(val.upper())
            else:
                out[cur.lower()] = val
            continue
        if cur:
            if cur == "CODES":
                tok = line.strip(" \t-•*`")
                if tok and tok.upper() != "NONE" and CODE_RE.match(tok):
                    out["codes"].append(tok.upper())
            else:
                out[cur.lower()] = (out[cur.lower()] + "\n" + line).strip()
    return out


# ---------------------------------------------------------------- lanes

def lane_text(samples, limit: int) -> list[dict]:
    from webapp import rag
    rows = []
    for p in samples[:limit]:
        md = p["md_content"]
        t0 = time.time()
        chunks = rag.chunk_text(md)
        ms = int((time.time() - t0) * 1000)
        rows.append({
            "page_id": p["page_id"], "chars_in": p["chars"],
            "chunks": len(chunks),
            "chars_out": sum(len(c) for c in chunks),
            "table_rows_in": _pipe_rows(md),
            "table_rows_out": sum(_pipe_rows(c) for c in chunks),
            "ms": ms,
        })
    return rows


def lane_pdf(samples, limit: int, tmp: Path) -> list[dict]:
    from evalfmt.industrial.md2pdf import render_pages_to_pdf
    from webapp import rag
    rows = []
    for i, pages in enumerate(samples[:limit]):
        src_chars = sum(p["chars"] for p in pages)
        src_rows = sum(_pipe_rows(p["md_content"]) for p in pages)
        pdf = tmp / f"lane_pdf_{i}.pdf"
        render_pages_to_pdf(pages, str(pdf), title=pages[0]["page_id"])
        t0 = time.time()
        text, meta = rag.extract_text_with_meta(pdf)
        ms = int((time.time() - t0) * 1000)
        text = text or ""
        rows.append({
            "pages": [p["page_id"] for p in pages],
            "parser": meta.get("parser"),
            "degraded": meta.get("degraded"),
            "reason": meta.get("reason"),
            "chars_in": src_chars, "chars_out": len(text),
            "ratio": round(len(text) / max(src_chars, 1), 3),
            "table_rows_in": src_rows, "table_rows_out": _pipe_rows(text),
            "ms": ms,
        })
    return rows


def lane_image(samples, args, base, key) -> list[dict]:
    rows = []
    for m in samples:
        path = ASSETS / m["path"]
        b64 = base64.b64encode(path.read_bytes()).decode()
        got = call_vision(b64, VISION_PROMPT, args.vision_model, base, key)
        parsed = parse_vision(got["text"])
        rows.append({
            "page_id": m["page_id"], "idx": m["idx"], "kb": round((m.get("bytes") or 0) / 1024, 1),
            "type": parsed["type"] or "?",
            "has_table": _pipe_rows(parsed["content"]) >= 3,
            "table_rows": _pipe_rows(parsed["content"]),
            "codes": parsed["codes"][:6], "n_codes": len(parsed["codes"]),
            "content_chars": len(parsed["content"]), "summary_chars": len(parsed["summary"]),
            "ms": got["ms"],
            "raw_head": got["text"][:200],
        })
    return rows


def lane_table_image(pages, args, base, key) -> list[dict]:
    """合成表格图 → 视觉模型 → 还原率。

    语料里的内联图几乎没有表格截图，所以这里用「自己画表 + 已知行列」的方式造样本，
    才能把「结构化图片」这条路量出来，而不是拿示意图的泛化描述充数。
    """
    from evalfmt.industrial.md2pdf import _table_rows, render_table_png

    rows_out = []
    for i, p in enumerate(pages):
        block = []
        for line in p["md_content"].split("\n"):
            if line.strip().startswith("|"):
                block.append(line)
            elif block:
                break
        rows = _table_rows(block)[:12]
        if len(rows) < 2:
            continue
        png = OUT_DIR / f"_table_{i}.png"
        render_table_png(rows, str(png))

        b64 = base64.b64encode(png.read_bytes()).decode()
        got = call_vision(b64, VISION_PROMPT, args.vision_model, base, key)
        parsed = parse_vision(got["text"])

        sep = re.compile(r"^\|[\s\-:|]+\|$")
        body = [l for l in parsed["content"].split("\n")
                if l.strip().startswith("|") and not sep.match(l.strip())]
        rows_out.append({
            "page_id": p["page_id"],
            "rows_in": len(rows) - 1,          # 去掉表头
            "cols_in": max(len(r) for r in rows),
            "rows_out": max(len(body) - 1, 0),  # 去掉表头
            "has_table": len(body) >= 2,
            "ms": got["ms"],
            "sample": "\n".join(body[:4])[:500],
        })
        png.unlink(missing_ok=True)
    return rows_out



def lane_fallback(samples, args, base, key) -> list[dict]:
    """合成「扫描页」：只有图、无文本层。MinerU 先 OCR，字太少再视觉兜底。

    为什么不用 PDF 渲染后的页图做兜底：渲染再读图是二次损失，
    真实场景里兜底读的就是原始图片资产。
    """
    from PIL import Image as PILImage
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import Image, SimpleDocTemplate
    from webapp import rag

    rows = []
    for i, m in enumerate(samples):
        img_path = ASSETS / m["path"]
        pdf = OUT_DIR / f"_scan_{i}.pdf"
        with PILImage.open(img_path) as im:
            w, h = im.size
        scale = min(7.2 * inch / w, 9.6 * inch / h)
        doc = SimpleDocTemplate(str(pdf), pagesize=letter,
                                leftMargin=0.4 * inch, rightMargin=0.4 * inch,
                                topMargin=0.4 * inch, bottomMargin=0.4 * inch)
        doc.build([Image(str(img_path), width=w * scale, height=h * scale)])

        t0 = time.time()
        text, meta = rag.extract_text_with_meta(pdf)
        ms = int((time.time() - t0) * 1000)
        text = text or ""
        triggered = len(re.sub(r"\s", "", text)) < 80

        row = {
            "page_id": m["page_id"], "idx": m["idx"], "kb": round((m.get("bytes") or 0) / 1024, 1),
            "parser": meta.get("parser"), "degraded": meta.get("degraded"),
            "chars_before": len(text), "triggered": triggered, "ms": ms,
            "chars_after": len(text), "codes": [], "vision_ms": 0, "vision_type": "",
        }
        if triggered:
            b64 = base64.b64encode(img_path.read_bytes()).decode()
            got = call_vision(b64, VISION_PROMPT, args.vision_model, base, key)
            parsed = parse_vision(got["text"])
            row.update(
                chars_after=len(parsed["content"]) + len(parsed["summary"]),
                codes=parsed["codes"][:6], vision_ms=got["ms"],
                vision_type=parsed["type"],
            )
        pdf.unlink(missing_ok=True)
        rows.append(row)
    return rows


# ---------------------------------------------------------------- 汇总

def summarize(text, pdf, image, table_img, fallback) -> dict:
    def avg(xs):
        return round(sum(xs) / len(xs), 1) if xs else 0

    s = {
        "L1_text": {
            "n": len(text),
            "chars_in": sum(r["chars_in"] for r in text),
            "chars_out": sum(r["chars_out"] for r in text),
            "chunks": sum(r["chunks"] for r in text),
            "table_rows_in": sum(r["table_rows_in"] for r in text),
            "table_rows_out": sum(r["table_rows_out"] for r in text),
            "avg_ms": avg([r["ms"] for r in text]),
        },
        "L2_image": {
            "n": len(image),
            "types": {},
            "with_table": sum(1 for r in image if r["has_table"]),
            "with_codes": sum(1 for r in image if r["n_codes"] > 0),
            "avg_codes": avg([r["n_codes"] for r in image]),
            "avg_ms": avg([r["ms"] for r in image]),
        },
        "L2b_table_image": {
            "n": len(table_img),
            "with_table": sum(1 for r in table_img if r["has_table"]),
            "rows_in": sum(r["rows_in"] for r in table_img),
            "rows_out": sum(min(r["rows_out"], r["rows_in"]) for r in table_img),
            "avg_ms": avg([r["ms"] for r in table_img]),
        },
        "L3_pdf": {
            "n": len(pdf),
            "parsers": {},
            "avg_ratio": avg([r["ratio"] for r in pdf]),
            "table_kept": sum(1 for r in pdf if r["table_rows_out"] >= max(2, r["table_rows_in"] // 2)),
            "avg_ms": avg([r["ms"] for r in pdf]),
        },
        "L4_fallback": {
            "n": len(fallback),
            "triggered": sum(1 for r in fallback if r["triggered"]),
            "avg_chars_before": avg([r["chars_before"] for r in fallback]),
            "avg_chars_after": avg([r["chars_after"] for r in fallback]),
            "recovered": sum(1 for r in fallback if r["chars_after"] > 80),
            "avg_vision_ms": avg([r["vision_ms"] for r in fallback if r["vision_ms"]]),
        },
    }
    for r in image:
        s["L2_image"]["types"][r["type"]] = s["L2_image"]["types"].get(r["type"], 0) + 1
    for r in pdf:
        s["L3_pdf"]["parsers"][r["parser"]] = s["L3_pdf"]["parsers"].get(r["parser"], 0) + 1
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-text", type=int, default=8)
    ap.add_argument("--n-image", type=int, default=12)
    ap.add_argument("--n-pdf", type=int, default=3)
    ap.add_argument("--n-fallback", type=int, default=4)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--vision-model", default="deepseek-flash")
    ap.add_argument("--skip-image", action="store_true")
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    from webapp import providers
    providers.load_env()

    base = "https://api.deepseek.com/v1"
    key = os.environ.get("DEEPSEEK_EVAL_KEY") or "sk-e986e961c3424cf489c9a71f0bc08030"

    print("[samples] 构建 ...", flush=True)
    s = build_samples(args)
    print(f"  text={len(s['text'])} tables={len(s['tables'])} "
          f"images={len(s['images'])} blanks={len(s['blanks'])}")
    if not s["tables"]:
        print("  ! 没有可用的表格页，L3 会跳过表格还原判据")

    print("[L1] 文本页切分 ...", flush=True)
    text = lane_text(s["text"], args.n_text)

    print("[L2] 图片结构化 ...", flush=True)
    image = [] if args.skip_image else lane_image(s["images"], args, base, key)

    print("[L2b] 合成表格图结构化 ...", flush=True)
    table_img = [] if args.skip_image else lane_table_image(s["tables"], args, base, key)

    print("[L3] 合成 PDF → MinerU/pypdf ...", flush=True)
    pdf_pages = [[t] for t in s["tables"]]
    pdf = lane_pdf(pdf_pages, args.n_pdf, OUT_DIR) if pdf_pages else []

    print("[L4] 近空页兜底探测 ...", flush=True)
    fallback = lane_fallback(s["blanks"], args, base, key)

    summary = summarize(text, pdf, image, table_img, fallback)
    result = {"args": vars(args), "summary": summary,
              "rows": {"text": text, "image": image, "table_image": table_img,
                       "pdf": pdf, "fallback": fallback}}
    (OUT_DIR / "results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 汇总 =====")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n-> {OUT_DIR / 'results.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
