"""把松下语料的页级 Markdown 渲染成 PDF，给「PDF 解析」这条链路做往返一致性测试。

为什么是合成的：HuggingFace 上这个数据集只发布了页级 Markdown，原始 PDF 没随包发。
合成的价值在于 ground truth 明确——源 md 已知，渲染成 PDF 再解析回来，
丢字、表格塌陷都能量化。代价是排版比真实 PDF 干净，所以结论只用于
「链路是否可用 / 会丢什么」，不用于绝对精度排名。

渲染范围只覆盖这批语料实际出现的结构：标题、段落、管道表格、列表。
"""
from __future__ import annotations

import json
import re
import sys
from xml.sax.saxutils import escape

DATA = ".data/industrial-instruction"


def load_page(page_id: str) -> dict:
    with open(f"{DATA}/corpus_pages_clean.jsonl", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            if r["page_id"] == page_id:
                return r
    raise SystemExit(f"page not found: {page_id}")


def _table_rows(block: list[str]) -> list[list[str]]:
    """把连续的 `| a | b |` 行转成二维数组；分隔行（---|---）丢掉。"""
    rows = []
    for line in block:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c or "-") for c in cells):
            continue
        rows.append(cells)
    return rows


def to_flowables(md: str, styles) -> list:
    from reportlab.lib import colors
    from reportlab.lib.units import inch  # noqa: F401  (保持与页面设置一致)
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    out: list = []
    lines = md.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line.strip():
            i += 1
            continue
        if line.startswith("|"):
            block = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                block.append(lines[i])
                i += 1
            rows = _table_rows(block)
            if rows:
                ncol = max(len(r) for r in rows)
                rows = [r + [""] * (ncol - len(r)) for r in rows]
                t = Table(rows, hAlign="LEFT")
                t.setStyle(TableStyle([
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
                    ("FONTSIZE", (0, 0), (-1, -1), 7),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]))
                out.append(t)
                out.append(Spacer(1, 6))
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            lvl = min(len(m.group(1)), 3)
            out.append(Paragraph(escape(m.group(2)), styles[f"H{lvl}"]))
            i += 1
            continue
        if re.match(r"^\s*[-*]\s+", line):
            out.append(Paragraph("&bull; " + escape(re.sub(r"^\s*[-*]\s+", "", line)),
                                 styles["Body"]))
            i += 1
            continue
        out.append(Paragraph(escape(line), styles["Body"]))
        i += 1
    return out


def _styles():
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    base = getSampleStyleSheet()
    return {
        "H1": ParagraphStyle("H1", parent=base["Heading1"], fontSize=14, leading=17),
        "H2": ParagraphStyle("H2", parent=base["Heading2"], fontSize=12, leading=15),
        "H3": ParagraphStyle("H3", parent=base["Heading3"], fontSize=10.5, leading=13),
        "Body": ParagraphStyle("Body", parent=base["BodyText"], fontSize=8.5, leading=11),
    }


def render_pages_to_pdf(pages: list[dict], out_path: str, title: str = "pana") -> str:
    """pages 里每个元素至少要有 page_id / md_content。返回输出路径。"""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import PageBreak, SimpleDocTemplate

    styles = _styles()
    doc = SimpleDocTemplate(out_path, pagesize=letter,
                            leftMargin=0.6 * inch, rightMargin=0.6 * inch,
                            topMargin=0.6 * inch, bottomMargin=0.6 * inch,
                            title=title)
    story = []
    for i, p in enumerate(pages):
        story.extend(to_flowables(p.get("md_content") or "", styles))
        if i != len(pages) - 1:
            story.append(PageBreak())
    doc.build(story)
    return out_path


def render_table_png(rows: list[list[str]], out_path: str,
                     cell_w: int = 150, cell_h: int = 26, font_size: int = 10) -> str:
    """把二维表渲染成 PNG，给「结构化图片」这条路做 ground truth 明确的样本。

    松下语料里的内联图以示意图/产品照片为主，整批 9,143 张里几乎没有纯表格截图，
    所以表格图只能自己画：行列数、单元格内容全部已知，vision 还原得好不好可以直接算。
    用 PIL 而不是 reportlab.renderPM：后者在 Windows 上要 cairo 后端，装不动。
    """
    from PIL import Image, ImageDraw, ImageFont

    nrow = len(rows)
    ncol = max((len(r) for r in rows), default=1)
    W, H = ncol * cell_w + 1, nrow * cell_h + 1
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", font_size)
    except OSError:
        font = ImageFont.load_default()

    for r in range(nrow + 1):
        y = min(r * cell_h, H - 1)
        d.line([(0, y), (W, y)], fill="black", width=1)
    for c in range(ncol + 1):
        x = min(c * cell_w, W - 1)
        d.line([(x, 0), (x, H)], fill="black", width=1)
    for r, row in enumerate(rows):
        for c in range(ncol):
            txt = (row[c] if c < len(row) else "")[:22]
            d.text((c * cell_w + 4, r * cell_h + 6), txt, fill="black", font=font)

    img.save(out_path, "PNG")
    return out_path


def main() -> None:
    page_ids = sys.argv[1:]
    if not page_ids:
        raise SystemExit("usage: md2pdf.py <page_id> [page_id ...]")
    pages = [load_page(p) for p in page_ids]
    out = f".data/tmp/pana_{page_ids[0]}.pdf"
    render_pages_to_pdf(pages, out, title=page_ids[0])
    print(out)
    print(f"pages={len(pages)} source_chars={sum(p['chars'] for p in pages)}")


if __name__ == "__main__":
    main()
