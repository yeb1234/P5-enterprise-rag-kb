"""准备 Industrial-Instruction 语料：下载 → 剥离内联图片 → 落 jsonl。

三个必须处理的坑（不处理会让后续所有指标失真）：

1. **config 名与 HuggingFace 页面文案不一致**：页面写的是 `panasonic_qa_v1` /
   `corpus_panasonic_md_v0_1`，实际只注册了 `pana_qa_v1` / `pana_qa_claude_v1`，
   且 `corpus_panasonic_md_v0_1` 并未发布。可用语料只有 `pana_v0_0`（页级 Markdown）。
2. **原始语料 99% 的体积是内联 base64 图片**：990MB 里只有 13MB 是正文，
   单页最大 5MB。不剥离就没法向量化，也没法检索。
3. **国内直连 HuggingFace 会 SSL 失败**，需 `HF_ENDPOINT=https://hf-mirror.com`。

产物：
- .data/industrial-instruction/corpus_pages_clean.jsonl   （7,495 页）
- .data/industrial-instruction/qa_test_pana_v1.jsonl       （1,000 题）
"""
from __future__ import annotations

import json
import os
import re

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

DATA = os.path.join(".data", "industrial-instruction")
REPO = "Parssky/industrial-instruction-dataset"
SHARDS = 10

IMG_B64 = re.compile(r"!\[[^\]]*\]\(\s*data:image/[^)]*\)", re.I)
IMG_LONG = re.compile(r"!\[[^\]]*\]\([^)]{200,}\)")     # 超长链接大概率也是内联资源
WS = re.compile(r"\n{3,}")


def clean_markdown(md: str) -> str:
    md = IMG_B64.sub("", md or "")
    md = IMG_LONG.sub("", md)
    return WS.sub("\n\n", md).strip()


def page_id(file_path: str, page_no: int) -> str:
    stem = os.path.basename(file_path or "").rsplit(".", 1)[0]
    return f"{stem}_p{page_no}"


def download_corpus() -> list[dict]:
    from huggingface_hub import hf_hub_download
    import pyarrow.parquet as pq

    rows: list[dict] = []
    for i in range(SHARDS):
        f = hf_hub_download(REPO, f"pana_v0_0/train-0000{i}-of-00010.parquet",
                            repo_type="dataset")
        part = pq.read_table(f, columns=["page_no", "file_path", "md_content"]).to_pylist()
        rows.extend(part)
        print(f"  shard {i}: {len(part)} rows (total {len(rows)})", flush=True)
    return rows


def main() -> None:
    os.makedirs(DATA, exist_ok=True)
    from datasets import load_dataset

    print("[1/2] corpus ...", flush=True)
    rows = download_corpus()

    pages, before, after = [], 0, 0
    for r in rows:
        raw = r.get("md_content") or ""
        before += len(raw)
        md = clean_markdown(raw)
        after += len(md)
        if len(md) < 50:                  # 清洗后基本是空页（封面/纯图）
            continue
        pages.append({
            "page_id": page_id(r.get("file_path"), r.get("page_no")),
            "doc_id": os.path.basename(r.get("file_path") or "").rsplit(".", 1)[0],
            "page_no": r.get("page_no"),
            "md_content": md,
            "chars": len(md),
        })

    path = os.path.join(DATA, "corpus_pages_clean.jsonl")
    with open(path, "w", encoding="utf-8") as fh:
        for p in pages:
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")

    lens = sorted(p["chars"] for p in pages)
    print(f"  pages kept {len(pages)}/{len(rows)}  "
          f"{before/1e6:.1f}MB -> {after/1e6:.1f}MB "
          f"(-{100*(1-after/max(before,1)):.0f}%)")
    print(f"  median={lens[len(lens)//2]} p90={lens[int(len(lens)*.9)]} max={lens[-1]}")
    print(f"  -> {path}")

    print("[2/2] qa test ...", flush=True)
    qa = load_dataset(REPO, "pana_qa_v1", split="test")
    qa_path = os.path.join(DATA, "qa_test_pana_v1.jsonl")
    qa.to_json(qa_path, force_ascii=False)
    print(f"  {len(qa)} items -> {qa_path}")


if __name__ == "__main__":
    main()
