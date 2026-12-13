"""把工业语料里的 HTML 表格拆成「表级 chunk」，供检索与证据打包共用。

为什么单独建一层：
    现有 chunks.jsonl 是 800 字符窗口切出来的，一张 27 行的 BOM 表会被拦腰切成 2–3 块，
    而 95.5% 的测试题答案落在表格页上。表级 chunk 以「一张表」为单位，表头随行重复，
    既是更好的检索单元，也是更完整的证据单元。

产物（.data/industrial-instruction/，gitignore）：
    table_chunks.jsonl          {tid, page_id, table_idx, kind, text}
    table_vectors_<tag>.npy     float32 (n_tables, dim)
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
DATA = ROOT / ".data" / "industrial-instruction"

MAX_CHARS = 1800          # 单块上限，超过就按行开窗
WINDOW_ROWS = 12          # 开窗时每块的数据行数

_TABLE_RE = re.compile(r"<table[^>]*>(.*?)</table>", re.I | re.S)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.I | re.S)
_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _cell_text(raw: str) -> str:
    raw = re.sub(r"<br\s*/?>", " / ", raw, flags=re.I)
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", raw))).strip()


def _caption_before(md: str, pos: int) -> str:
    head = md[:pos].rstrip().splitlines()
    for line in reversed(head[-4:]):
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:120]
    return ""


def _rows_of(table_html: str) -> list[list[str]]:
    rows = []
    for tr in _ROW_RE.findall(table_html):
        cells = [_cell_text(c) for c in _CELL_RE.findall(tr)]
        if any(cells):
            rows.append(cells)
    return rows


def _serialize(page_id: str, t_idx: int, rows: list[list[str]], caption: str) -> list[dict]:
    ncols = max(len(r) for r in rows)
    header: list[str] | None = None
    body = rows
    first = rows[0]
    # 表头判定：末列像说明、首行无纯数字，或首行全短词
    looks_header = len(first) == ncols and all(len(c) <= 24 for c in first) and not any(
        re.fullmatch(r"[\d.,%\-–/ ]+", c) for c in first if c
    )
    if looks_header and len(rows) > 1:
        header, body = first, rows[1:]

    def fmt(row: list[str]) -> str:
        row = row + [""] * (ncols - len(row))
        return " | ".join(row).strip(" |")

    head_line = fmt(header) if header else ""
    prefix_bits = [f"page={page_id}", f"table={t_idx}", f"rows={len(body)}", f"cols={ncols}"]
    if caption:
        prefix_bits.append(f"caption={caption}")
    prefix = "[" + " ".join(prefix_bits) + "]"

    out: list[dict] = []
    # 小表直接整张；大表按行开窗，每窗重复表头
    if len(prefix) + len(head_line) + sum(len(fmt(r)) + 1 for r in body) <= MAX_CHARS:
        text = prefix + ("\n" + head_line if head_line else "") + "\n" + "\n".join(fmt(r) for r in body)
        out.append({"tid": f"{page_id}#t{t_idx}", "page_id": page_id, "table_idx": t_idx, "kind": "whole", "text": text})
        return out

    for start in range(0, len(body), WINDOW_ROWS):
        chunk_rows = body[start:start + WINDOW_ROWS]
        tag = f"[page={page_id} table={t_idx} rows={start + 1}-{start + len(chunk_rows)}/{len(body)} cols={ncols}" + (
            f" caption={caption}]" if caption else "]")
        text = tag + ("\n" + head_line if head_line else "") + "\n" + "\n".join(fmt(r) for r in chunk_rows)
        out.append({"tid": f"{page_id}#t{t_idx}w{start // WINDOW_ROWS}",
                    "page_id": page_id, "table_idx": t_idx, "kind": "window", "text": text})
    return out


def build_table_chunks() -> list[dict]:
    pages = [json.loads(x) for x in (DATA / "corpus_pages_clean.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    out: list[dict] = []
    for p in pages:
        md = p["md_content"]
        for i, m in enumerate(_TABLE_RE.finditer(md), 1):
            rows = _rows_of(m.group(1))
            if len(rows) < 2:
                continue
            out.extend(_serialize(p["page_id"], i, rows, _caption_before(md, m.start())))
    path = DATA / "table_chunks.jsonl"
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in out) + "\n", encoding="utf-8")
    print(f"表级 chunk {len(out)} 条（来自 {len(pages)} 页）-> {path.name}")
    return out


def load_table_chunks() -> list[dict]:
    return [json.loads(x) for x in (DATA / "table_chunks.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]


def embed_tables(tag: str, model: str, concurrency: int = 4, batch_size: int = 16) -> Path:
    """用 embed_alt.embed_batch 把表级 chunk 嵌入；tag 与页面块保持一致便于配对。"""
    from embed_alt import embed_batch  # 同目录脚本，运行时 sys.path[0] 已包含

    from webapp.envfile import load_env

    load_env()
    base = os.environ["EXTERNAL_EMBED_BASE_URL"].rstrip("/")
    key = os.environ["WEBAPP_EMBEDDING_API_KEY"]
    chunks = load_table_chunks()
    texts = [c["text"] for c in chunks]
    probe = embed_batch(base, key, model, texts[:1])
    dim = len(probe[0])
    out = DATA / f"table_vectors_{tag}.npy"
    mm = np.lib.format.open_memmap(out, mode="w+", dtype="float32", shape=(len(texts), dim))
    mm[0] = np.asarray(probe[0], dtype="float32")
    starts = list(range(1, len(texts), batch_size))
    done = [1]
    t0 = time.perf_counter()

    def work(s: int) -> None:
        vecs = embed_batch(base, key, model, texts[s:s + batch_size])
        mm[s:s + len(vecs)] = np.asarray(vecs, dtype="float32")
        done[0] += len(vecs)
        if done[0] % 1024 < batch_size:
            print(f"  {done[0]}/{len(texts)}  {(done[0]/max(time.perf_counter()-t0,1e-9)):.1f} 块/s", flush=True)

    with ThreadPoolExecutor(max_workers=concurrency) as ex:
        list(ex.map(work, starts))
    mm.flush()
    print(f"写出 {out.name} dim={dim} 用时 {(time.perf_counter()-t0)/60:.1f} min")
    return out


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--embed", default="", help="tag，如 bge-m3 / qwen3-8b")
    ap.add_argument("--model", default="BAAI/bge-m3")
    ap.add_argument("--conc", type=int, default=4)
    args = ap.parse_args()
    if args.build:
        build_table_chunks()
    if args.embed:
        embed_tables(args.embed, args.model, args.conc)
