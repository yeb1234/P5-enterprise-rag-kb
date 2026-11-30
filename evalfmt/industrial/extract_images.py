"""从原始语料里解码 9,143 张内联 PNG，落成真实图片资产。

为什么必须单独做这一步：
`prepare_corpus.py` 为了纯文本检索，把 `![alt](data:image/...)` 整段正则替换为空，
连图带 alt 一起丢了——而 alt 在这批数据里 100% 是空串，等于图片没有任何文本残留。
要做图片检索，图本体必须先落盘。

三个产物：
- `assets/<doc_id>/<page_id>_i<n>.png`  真实 PNG 文件
- `image_manifest.jsonl`               每张图的元数据 + 在图前后各 150 字的上下文
- `corpus_pages_imganchored.jsonl`     页面文本，base64 换成图片占位符（保留锚点）

约定：占位符写成 `![图N](asset:<rel_path>)`。用 `asset:` 前缀而不是相对路径，
是为了标明「这是库内资产，不是外链」，下游解析时不会当成要爬的 URL。
"""
from __future__ import annotations

import base64
import json
import os
import re
import sys

DATA = os.path.join(".data", "industrial-instruction")
SRC = os.path.join(DATA, "corpus_pages.jsonl")
ASSETS = os.path.join(DATA, "assets")
MANIFEST = os.path.join(DATA, "image_manifest.jsonl")
ANCHORED = os.path.join(DATA, "corpus_pages_imganchored.jsonl")

IMG = re.compile(r"!\[([^\]]*)\]\(\s*data:image/([a-z]+);base64,([^)]*)\)", re.I)
CTX = 150


def main() -> None:
    if not os.path.exists(SRC):
        sys.exit(f"找不到原始语料 {SRC}，先跑 prepare_corpus.py")
    os.makedirs(ASSETS, exist_ok=True)

    pages = img_total = img_ok = img_bad = 0
    total_bytes = 0
    fh_man = open(MANIFEST, "w", encoding="utf-8")
    fh_anch = open(ANCHORED, "w", encoding="utf-8")

    for line in open(SRC, encoding="utf-8"):
        r = json.loads(line)
        pages += 1
        md = r.get("md_content") or ""
        page_id = r.get("page_id")
        doc_id = r.get("doc_id")
        page_no = r.get("page_no")
        matches = list(IMG.finditer(md))
        if not matches:
            fh_anch.write(json.dumps({**r, "md_content": md}, ensure_ascii=False) + "\n")
            continue

        doc_dir = os.path.join(ASSETS, doc_id)
        os.makedirs(doc_dir, exist_ok=True)
        out_parts: list[str] = []
        last = 0
        for n, m in enumerate(matches, 1):
            img_total += 1
            out_parts.append(md[last:m.start()])
            last = m.end()
            rel = f"{doc_id}/{page_id}_i{n}.png"
            path = os.path.join(ASSETS, rel)
            try:
                raw = base64.b64decode(m.group(3), validate=False)
                if len(raw) < 64:          # 太小，基本是坏图
                    raise ValueError("payload too small")
                with open(path, "wb") as f:
                    f.write(raw)
                img_ok += 1
                total_bytes += len(raw)
            except Exception as exc:        # noqa: BLE001 - 单图坏不能中断整批
                img_bad += 1
                out_parts.append(f"[图{n} 解码失败: {type(exc).__name__}]")
                continue
            before = re.sub(r"\s+", " ", md[max(0, m.start() - CTX):m.start()]).strip()
            after = re.sub(r"\s+", " ", md[m.end():m.end() + CTX]).strip()
            fh_man.write(json.dumps({
                "page_id": page_id, "doc_id": doc_id, "page_no": page_no,
                "idx": n, "path": rel, "bytes": len(raw),
                "before": before, "after": after,
            }, ensure_ascii=False) + "\n")
            out_parts.append(f"![图{n}](asset:{rel})\n")
        out_parts.append(md[last:])
        fh_anch.write(json.dumps({**r, "md_content": "".join(out_parts)},
                                 ensure_ascii=False) + "\n")

        if pages % 500 == 0:
            print(f"  {pages} 页 / {img_ok} 张图 / {total_bytes/1e6:.0f}MB", flush=True)

    fh_man.close()
    fh_anch.close()
    print(f"\n完成：{pages} 页，图片 {img_total} 张，成功 {img_ok}，失败 {img_bad}")
    print(f"图片总量 {total_bytes/1e6:.1f}MB，路径 {ASSETS}")
    print(f"清单 {MANIFEST}\n带锚点文本 {ANCHORED}")


if __name__ == "__main__":
    main()
