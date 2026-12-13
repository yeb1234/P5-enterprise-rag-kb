"""文档结构化识别流水线：把「版面 → 识别 → 结构 → 语义」四段摊开给前端看。

为什么单独一个路由，而不是复用 `/api/parse/probe`：
- `parse/probe` 回答的是「哪一级策略生效、预算闸门有没有拦住」，是**调参视角**，
  产物是 traces 表格；
- 这里回答的是「一份文件怎么一步步变成结构化数据」，是**讲清楚视角**，
  产物是四段流水线，每段都要有可直接看的中间结果。

四段对应业界 Document Intelligence 的通用拆法（Azure DI / AWS Textract /
Google Document AI / Unstructured / LlamaParse 都是这个骨架）：
  ① 版面分析 Layout     —— 这一页有哪些区块、什么类型、什么顺序
  ② 文字识别 Recognition —— 区块里的字是什么，谁认的（文本层 / OCR / 视觉模型）
  ③ 结构还原 Structure   —— 二维关系（表格行列、阅读顺序）不能压成一维字符串
  ④ 语义结构化 Semantic  —— 抽成字段，让下游能按 key 取值而不是重新读一遍

边界要说清楚：①③ 是**规则级**实现，认的是「已有结构线索」（Markdown 管道表、
缩进、标题层级），不是版面模型；② 的 PDF 分支走本地 MinerU，图片分支走多模态
模型；④ 走当前配置的 LLM，失败时退化为规则抽取并**明确标注 mode=rule**。
不承诺对无边框扫描表、跨页合并单元格的效果——那是版面模型的活。
"""
from __future__ import annotations

import base64
import html
import io
import json
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from webapp import db, modelstring, prompts, providers, rag
from webapp.deps import get_current_user

router = APIRouter(prefix="/api/docai", tags=["docai"])

MAX_BYTES = 20 * 1024 * 1024  # 演示上限；再大就该走异步队列，不占请求线程

_PIPE_SEP = re.compile(r"^\|?[\s:\-|]+\|[\s:\-|]*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_FENCE = re.compile(r"^\s*```")
_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")


# --------------------------------------------------------------------------
# ① 版面分析：把 Markdown 切成区块，给类型与顺序
# --------------------------------------------------------------------------
def analyze_layout(md: str) -> dict:
    """按 Markdown 结构线索切块。

    为什么以 Markdown 为输入：它是绝大多数解析器（MinerU / Docling / Unstructured）
    的共同出口，既有层级又有表格边界；换成 bbox 列表反而要引入版面模型。
    """
    lines = (md or "").split("\n")
    blocks: list[dict] = []
    buf: list[str] = []
    i, n = 0, len(lines)

    def flush(kind: str = "paragraph") -> None:
        if not buf:
            return
        text = "\n".join(buf).strip()
        buf.clear()
        if not text:
            return
        blocks.append({
            "type": kind,
            "order": len(blocks) + 1,
            "chars": len(text),
            "preview": text[:120].replace("\n", " "),
        })

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if _FENCE.match(line):
            flush()
            j = i + 1
            while j < n and not _FENCE.match(lines[j]):
                j += 1
            blocks.append({"type": "code", "order": len(blocks) + 1,
                           "chars": len("\n".join(lines[i:j + 1])),
                           "preview": stripped[:120]})
            i = j + 1
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            flush()
            j = i
            while j < n and lines[j].strip().startswith("|"):
                j += 1
            tbl = "\n".join(lines[i:j])
            blocks.append({"type": "table", "order": len(blocks) + 1,
                           "chars": len(tbl),
                           "preview": lines[i].strip()[:120]})
            i = j
            continue

        m = _HEADING.match(stripped)
        if m:
            flush()
            blocks.append({"type": "heading", "order": len(blocks) + 1,
                           "level": len(m.group(1)), "chars": len(m.group(2)),
                           "preview": m.group(2)[:120]})
            i += 1
            continue

        if not stripped:
            flush()
            i += 1
            continue

        if _LIST.match(line):
            buf.append(line)
            i += 1
            if i >= n or not _LIST.match(lines[i]):
                flush("list")
            continue

        buf.append(line)
        i += 1

    flush()

    counts: dict[str, int] = {}
    chars_by_type: dict[str, int] = {}
    for b in blocks:
        counts[b["type"]] = counts.get(b["type"], 0) + 1
        chars_by_type[b["type"]] = chars_by_type.get(b["type"], 0) + b["chars"]

    total = sum(chars_by_type.values()) or 1
    share = {k: round(v * 100 / total, 1) for k, v in chars_by_type.items()}

    return {
        "block_count": len(blocks),
        "by_type": counts,
        "chars_by_type": chars_by_type,
        "share_pct": share,
        "blocks": blocks[:40],          # 前端只画前 40 块，再多也看不过来
        "truncated": len(blocks) > 40,
        "heading_depth": max([b.get("level", 0) for b in blocks] or [0]),
    }


# --------------------------------------------------------------------------
# ③ 结构还原：管道表 → cells 矩阵
# --------------------------------------------------------------------------
def _clean_cell(v: str) -> str:
    """MinerU 会把单元格里的换行写成字面量 `&lt;br>`，直接展示就是一串实体。

    这类转义不处理的话，前端表格会出现 `C6&lt;br>R180` —— 看着像乱码，
    实际是两层转义叠加。先解实体，再把 <br> 折成空格（单元格内换行在表格里读不出来）。
    """
    s = v
    # MinerU 这一层的转义深度不稳定：实测有 `C6<br>R180`、`C6&lt;br>R180` 两种，
    # 后者解一次还是实体，所以循环解到不再变化为止（最多 3 次，防恶意深嵌套）。
    for _ in range(3):
        nxt = html.unescape(s)
        if nxt == s:
            break
        s = nxt
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    return re.sub(r"\s{2,}", " ", s).strip()


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [_clean_cell(c) for c in s.split("|")]


def extract_tables(md: str) -> list[dict]:
    """抽 Markdown 管道表并还原成 cells。

    为什么要拆到 cell 级：整表压成一行字符串后，行列表失、LLM 只能靠位置猜；
    拆成 (row, col, value) 之后，问答可以精确引用「第 3 行 Device 列」。
    """
    lines = (md or "").split("\n")
    tables: list[dict] = []
    i, n = 0, len(lines)

    while i < n:
        if not (lines[i].strip().startswith("|") and lines[i].strip().endswith("|")):
            i += 1
            continue
        j = i
        raw: list[str] = []
        while j < n and lines[j].strip().startswith("|"):
            raw.append(lines[j])
            j += 1

        rows = [_split_row(r) for r in raw]
        # 第二行是 |---|---| 分隔行，不参与内容
        if len(rows) >= 2 and all(_PIPE_SEP.match(x) or set(x) <= set("-: ") for x in rows[1]):
            header, body = rows[0], rows[2:]
        else:
            header, body = rows[0] if rows else [], rows[1:]

        cols = max((len(r) for r in rows), default=0)
        cells = []
        for ri, row in enumerate(body):
            for ci, val in enumerate(row):
                if val:
                    cells.append({"row": ri + 1, "col": ci + 1, "value": val[:80]})

        # 结构稳定性：列数是否整齐（不整齐说明有合并单元格或换行被吃掉）
        ragged = sum(1 for r in rows if len(r) != cols)
        bom_meta = None
        try:
            from parsing import bom as bom_parser
            bom_meta = bom_parser.parse_bom_rows([header] + body,
                                                  source="docai", source_kind="markdown")
        except Exception:
            bom_meta = None
        tables.append({
            "order": len(tables) + 1,
            "kind": "bom" if bom_meta else "table",
            "bom": ({k: bom_meta[k] for k in (
                "item_count", "confidence", "columns", "checks", "skipped")}
                    if bom_meta else None),
            "rows": len(body),
            "cols": cols,
            "header": header,
            "cells": cells[:200],
            "cells_total": len(cells),
            "ragged_rows": ragged,
            "stability": "ok" if ragged == 0 else f"ragged:{ragged}",
            # markdown 用**清洗后**的行重建，不要把 raw 原样透出去：
            # raw 里的单元格还是 `C6&amp;lt;br>R180` 这种实体，前端 esc 一次就又变回
            # 字面量 `C6&lt;br>R180`，看起来像修了其实没修。清洗只在这一处发生。
            "markdown": "\n".join(
                "| " + " | ".join(r) + " |" for r in [header] + body
            )[:4000],
        })
        i = j

    return tables


# --------------------------------------------------------------------------
# 版面坐标：给「左原图 / 右标注」用的 bbox
# --------------------------------------------------------------------------
PAGE_MAX_WIDTH = int(os.getenv("WEBAPP_DOCAI_PAGE_WIDTH") or 1000)


def _render_pdf_page(data: bytes, page_no: int = 1, max_width: int = PAGE_MAX_WIDTH):
    """把 PDF 指定页渲染成 JPEG data URL。

    为什么用 pypdfium2：它是 PDFium 的纯 wheel 绑定，pip 装完就能用，
    不需要 poppler / ghostscript 这类系统库——容器里少一层依赖就少一类起不来的原因。
    为什么出 JPEG 不出 PNG：1224×1584 的白纸黑字，PNG 要 600KB，JPEG q82 只 200KB 上下，
    缩略图放大看字一样清楚。
    """
    try:
        import pypdfium2 as pdfium
    except Exception as exc:  # 依赖缺失不该让整个接口 500，降级成「只给文本」
        raise RuntimeError(f"pypdfium2 不可用: {exc}") from exc

    doc = pdfium.PdfDocument(data)
    total = len(doc)
    idx = max(0, min(int(page_no) - 1, total - 1))
    page = doc[idx]
    w_pt = float((page.get_size() or (0, 0))[0] or 0)
    scale = min(2.5, (max_width / w_pt) if w_pt else 2.0)
    pil = page.render(scale=scale).to_pil().convert("RGB")
    buf = io.BytesIO()
    pil.save(buf, format="JPEG", quality=82, optimize=True)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    return url, pil.width, pil.height, total, idx + 1


def _overlay_blocks(pages: list[dict], page_no: int) -> list[dict]:
    """取某一页的版面块坐标。

    MinerU 的 bbox 已经是**归一化 0~1** 的 [x0, y0, x1, y1]（实测
    `[0.078, 0.061, 0.283, 0.075]` 对应页面左上角的标题），所以前端拿到直接乘 100%
    就能贴图，不用关心渲染分辨率，换多大的图都对齐。
    """
    page = next((p for p in (pages or []) if p.get("page_no") == page_no), None)
    if not page:
        return []
    out: list[dict] = []
    for b in page.get("blocks") or []:
        bb = b.get("bbox") or []
        if len(bb) != 4:
            continue
        try:
            box = [round(float(v), 4) for v in bb]
        except (TypeError, ValueError):
            continue
        text = b.get("text") or ""
        out.append({
            "i": len(out) + 1,
            "type": b.get("block_type") or "paragraph",
            "raw_type": b.get("raw_type"),
            "bbox": box,
            "text": text[:120],
            "chars": len(text),
        })
    return out


def _parse_pdf_full(data: bytes, name: str) -> tuple[str, dict, list[dict]]:
    """解析 PDF，并额外带回页级 bbox。

    与 `rag._pdf_text` **同一口径**（MinerU 优先、pypdf 兜底），区别只是不把 pages 丢掉。
    刻意在这里重写而不是改 rag 的返回值：`parse_meta` 要落业务库，往里塞 bbox
    既浪费存储又绑死了解析器；但代价是两处要同步改，改一处必须回头看一眼另一处，
    否则「页面里看到的」和「真正入库的」会悄悄分叉。
    """
    from webapp import mineru

    reason = ""
    if mineru.enabled():
        try:
            got = mineru.parse_pdf(data, name)
            md = got.get("markdown") or ""
            pages = got.get("pages") or []
            if md.strip():
                return md, {
                    "parser": "mineru",
                    "tier": got.get("tier"),
                    "duration_ms": got.get("duration_ms"),
                    "pages": len(pages) or 1,
                    "task_id": got.get("task_id"),
                }, pages
            reason = "mineru_empty"
        except Exception as exc:
            reason = f"mineru_failed: {str(exc)[:160]}"
    else:
        reason = "mineru_disabled"

    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        pages_text = [(p.extract_text() or "").strip() for p in reader.pages]
    except Exception:
        return "", {"parser": "pypdf", "degraded": "pdf_unreadable",
                    "reason": reason}, []
    text = "\n\n".join(t for t in pages_text if t)
    return text, {"parser": "pypdf", "pages": len(pages_text),
                  "degraded": "mineru_fallback", "reason": reason}, []


# --------------------------------------------------------------------------
# ② 文字识别
# --------------------------------------------------------------------------
MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".bmp": "image/bmp", ".gif": "image/gif",
    ".tif": "image/tiff", ".tiff": "image/tiff",
}


def _vision_mime(ext: str, declared: str) -> str:
    """data URL 里的 MIME 必须是图片类型，否则模型直接当没收到图。

    踩过：浏览器/客户端用 multipart 上传时 `content_type` 常给
    `application/octet-stream`，拼出来是 `data:application/octet-stream;base64,...`，
    网关不报错、模型回一句「当前模型不支持多模态输入」——看着像能力问题，其实是 MIME 错了。
    """
    if ext in MIME_BY_EXT:
        return MIME_BY_EXT[ext]
    return declared if declared.startswith("image/") else "image/png"


def _vision_describe(b64: str, mime: str) -> tuple[str, str]:
    """图片走多模态模型，返回 (描述, 模型名)。失败抛异常由上层降级。"""
    llm = providers.get_llm()
    base = getattr(llm, "base_url", "")
    key = getattr(llm, "api_key", "")
    model = getattr(llm, "model_label", "")
    if not base:
        raise RuntimeError("当前 LLM provider 不支持视觉调用（offline）")

    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompts.text("docai.vision.user")},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }],
        "max_tokens": 1200,
        "temperature": 0,
        **providers.thinking_fields(disabled=True),
    }
    status, data = providers._post_json(base.rstrip("/") + "/chat/completions",
                                        payload, key, timeout=90)
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"vision HTTP {status}: {str(data)[:200]}")
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    text = (msg.get("content") or "").strip()
    if not text:
        raise RuntimeError("vision 返回空内容（reasoning 可能吃光了 max_tokens）")
    return text, model


# --------------------------------------------------------------------------
# ④ 语义结构化
# --------------------------------------------------------------------------
SEMANTIC_SYSTEM = (
    "你是文档结构化引擎。只输出一个 JSON 对象，不要 Markdown 代码围栏，不要解释。"
)

# 语义阶段硬超时。网关忙时 deepseek-v4.1-flash 这一步实测在 15s ~ 56s 之间飘，
# 超过这个上限就不再等模型，直接给规则抽取的结果并把原因写进 note。
SEM_TIMEOUT = int(os.getenv("WEBAPP_DOCAI_SEM_TIMEOUT") or 45)

SEMANTIC_PROMPT = """把下面文档内容抽成结构化 JSON，字段固定为：
{{
  "document_type": "文档类型，如 技术手册 / 规格书 / 报价单 / 政策文件",
  "title": "文档标题，没有就空串",
  "sections": [{{"title": "小节标题", "key_points": ["要点，最多3条"]}}],
  "tables": [{{"name": "表名或首列表头", "columns": ["列名"], "row_count": 0}}],
  "metrics": [{{"name": "参数名", "value": "值", "unit": "单位"}}]
}}
约束：sections 最多 6 条，metrics 最多 12 条；抽不到就给空数组，不要编造。

文档内容：
---
{content}
---
"""


def semantic_struct(md: str) -> tuple[dict, str, str]:
    """返回 (json, mode, note)。mode=llm 表示真模型抽取，rule 表示规则兜底。"""
    # 只送前 3500 字：实测送 6000 字时模型会花 40s 反复读，抽出来的字段并没有变多。
    # 这一步要的是「骨架」，细节留在 markdown 里给下游按需取。
    content = (md or "")[:3500]
    if not content.strip():
        return {"document_type": "", "title": "", "sections": [], "tables": [], "metrics": []}, "rule", "无内容"

    try:
        llm = providers.get_llm()
        label = getattr(llm, "model_label", "")
        base = getattr(llm, "base_url", "")
        if label == "offline-stub" or not base:
            raise RuntimeError("offline provider")
        # 不走 llm.complete()：它内部 timeout=90，网关排队时会把这页卡死一分半。
        # 语义层要的是「骨架」，宁可 30s 拿规则结果，也不要把演示挂在这里。
        payload = {
            "model": label,
            "messages": [
                {"role": "system", "content": prompts.text("docai.semantic.system")},
                {"role": "user", "content": prompts.text("docai.semantic.user").format(content=content)},
            ],
            "stream": False, "temperature": 0, "max_tokens": 900,
            **providers.thinking_fields(disabled=True),
        }
        status, resp = providers._post_json(
            base.rstrip("/") + "/chat/completions", payload,
            getattr(llm, "api_key", ""), timeout=SEM_TIMEOUT)
        if status != 200 or not isinstance(resp, dict):
            raise RuntimeError(f"HTTP {status}: {str(resp)[:120]}")
        msg = (resp.get("choices") or [{}])[0].get("message") or {}
        raw = (msg.get("content") or "").strip()
        # 容错：模型偶尔仍会套 ```json
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            raise RuntimeError("模型输出里没有 JSON")
        data = json.loads(m.group(0))
        return data, "llm", f"model={label}"
    except Exception as exc:
        # 规则兜底：标题 + 「名称: 值 单位」行 + 表格列名
        title = ""
        hm = re.search(r"^#\s+(.+)$", content, re.M)
        if hm:
            title = hm.group(1).strip()[:80]
        metrics = []
        for line in content.split("\n"):
            mm = re.match(r"^[\s\-*]*([\w\u4e00-\u9fa5 .%/（）()\-]{2,30})[:：]\s*([\w.\-+/%]{1,20})\s*([a-zA-Z%℃Ω]{0,8})\s*$", line.strip())
            if mm:
                metrics.append({"name": mm.group(1).strip(), "value": mm.group(2), "unit": mm.group(3)})
            if len(metrics) >= 12:
                break
        tables = [{"name": t["header"][0] if t["header"] else f"table{t['order']}",
                   "columns": t["header"], "row_count": t["rows"]}
                  for t in extract_tables(md)[:4]]
        return ({
            "document_type": "", "title": title, "sections": [],
            "tables": tables, "metrics": metrics,
        }, "rule", f"llm 不可用（{type(exc).__name__}），规则抽取")


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
@router.post("/analyze")
async def analyze(file: UploadFile = File(...), user: dict = Depends(get_current_user)):
    """上传图片或 PDF，返回四段流水线。不落业务库、不写向量。"""
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="演示上限 20 MiB")

    name = file.filename or "unnamed"
    mime = (file.content_type or "").lower()
    ext = Path(name).suffix.lower()
    is_pdf = ext == ".pdf" or "pdf" in mime
    is_img = ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"} \
        or mime.startswith("image/")

    if not (is_pdf or is_img):
        raise HTTPException(status_code=415, detail="只支持 PDF 与常见图片格式")

    stages: list[dict] = []
    markdown = ""
    engine = ""

    # ---- ② 文字识别先跑：它决定后面三步有没有原料 ----
    t0 = time.perf_counter()
    recog_detail: dict = {"input": "pdf" if is_pdf else "image"}

    if is_pdf:
        pdf_pages: list[dict] = []
        try:
            text, meta, pdf_pages = _parse_pdf_full(data, name)
            markdown = text or ""
            engine = meta.get("parser", "unknown")
            recog_detail.update({
                "engine": engine,
                "degraded": bool(meta.get("degraded")),
                "reason": meta.get("reason"),
                "pages": meta.get("pages") or 1,
                "chars": len(markdown),
                "bbox_blocks": sum(len(p.get("blocks") or []) for p in pdf_pages),
            })
        except Exception as exc:
            recog_detail.update({"engine": "failed", "degraded": True,
                                 "reason": f"{type(exc).__name__}: {exc}", "chars": 0})
    else:
        try:
            b64 = base64.b64encode(data).decode()
            desc, model = _vision_describe(b64, _vision_mime(ext, mime))
            markdown = desc
            engine = f"vision:{model}"
            recog_detail.update({"engine": engine, "degraded": False, "chars": len(desc),
                                 "note": "图片没有文本层，这一步就是多模态模型的输出"})
        except Exception as exc:
            engine = "failed"
            recog_detail.update({"engine": engine, "degraded": True,
                                 "reason": f"{type(exc).__name__}: {exc}", "chars": 0})

    recog_ms = int((time.perf_counter() - t0) * 1000)
    stages.append({
        "id": "recognize", "step": 2, "label": "文字识别",
        "ms": recog_ms,
        "status": "degraded" if recog_detail.get("degraded") else "ok",
        "detail": recog_detail,
        "output": markdown[:6000],
        "output_chars": len(markdown),
    })

    # ---- ① 版面分析 ----
    t0 = time.perf_counter()
    layout = analyze_layout(markdown)
    stages.append({
        "id": "layout", "step": 1, "label": "版面分析",
        "ms": int((time.perf_counter() - t0) * 1000),
        "status": "ok" if layout["block_count"] else "empty",
        "detail": {k: v for k, v in layout.items() if k != "blocks"},
        "blocks": layout["blocks"],
    })

    # ---- ③ 结构还原 ----
    t0 = time.perf_counter()
    tables = extract_tables(markdown)
    stages.append({
        "id": "structure", "step": 3, "label": "结构还原",
        "ms": int((time.perf_counter() - t0) * 1000),
        "status": "ok" if tables else "no_table",
        "detail": {
            "table_count": len(tables),
            "cells_total": sum(t["cells_total"] for t in tables),
            "ragged": sum(1 for t in tables if t["ragged_rows"]),
            "reading_order": " → ".join(
                b["type"] for b in layout["blocks"][:12]
            ) + (" …" if layout["block_count"] > 12 else ""),
        },
        "tables": tables,
    })

    # ---- ④ 语义结构化 ----
    t0 = time.perf_counter()
    sem, mode, note = semantic_struct(markdown)
    stages.append({
        "id": "semantic", "step": 4, "label": "语义结构化",
        "ms": int((time.perf_counter() - t0) * 1000),
        "status": "ok" if mode == "llm" else "fallback",
        "detail": {"mode": mode, "note": note},
        "json": sem,
    })

    stages.sort(key=lambda s: s["step"])

    # ---- 版面坐标总览：左原图 / 右标注 ----
    overlay: dict = {"mode": "pdf" if is_pdf else "image", "page_no": 1,
                     "page_count": 1, "image": "", "width": 0, "height": 0,
                     "blocks": [], "note": ""}
    if is_pdf:
        try:
            url, w, h, total, real = _render_pdf_page(data, 1)
            boxes = _overlay_blocks(pdf_pages, real)
            overlay.update({"image": url, "width": w, "height": h,
                            "page_count": total, "page_no": real, "blocks": boxes})
            overlay["note"] = (
                f"坐标来自 MinerU 的版面检测（DocLayout-YOLO），共 {len(boxes)} 个块，"
                "已归一化到 0~1，换渲染分辨率也不偏。"
                "表格框画的是虚线：无边框表格的检测框常常只包住它认出的那几列，"
                "框偏窄不代表漏识别——完整的行列数看下方「结构还原」"
                if boxes else
                "MinerU 没有返回版面块（可能是纯文本层 PDF），这里只给整页图，不画框"
            )
        except Exception as exc:
            overlay["note"] = f"页面渲染失败（{type(exc).__name__}），只保留文本产物"
    else:
        try:
            overlay["image"] = ("data:" + _vision_mime(ext, mime) + ";base64,"
                                + base64.b64encode(data).decode())
            # 图片不画框：产品照片这类图没有文档版面，贴边一个 [0,0,1,1] 的框等于没信息量。
            # 想给图片细粒度坐标，得先跑一次版面检测（MinerU 对文档截图可用、对照片返回 0 块），
            # 那要额外 10s，而图片链路本身已经 50s+，这里不做。
            overlay["blocks"] = []
            overlay["note"] = ("图片没有文本层，也没有可检测的版面：整张图直接作为视觉模型的输入，"
                               "所以这里不给框——硬画一个贴边的整图框等于没标。"
                               "需要逐区域坐标时，把图当文档过一遍版面检测（MinerU）再标")
        except Exception as exc:
            overlay["note"] = f"图片回显失败（{type(exc).__name__}）"

    # ---- ⑤ 型号提取：文本层与解析产物交叉校验 ----
    # 依据 report/evaluation/model-recall-convergence.md 的实测：文本层字符 100% 保真但会丢表格结构，
    # MinerU 结构好但会吞占位符（N5□06-131 认成 N506-131，召回从 100% 掉到 10%）。
    # 两条来源都抽，取并集，并显式列出「只在文本层出现」的那些——那正是解析器弄丢的。
    model_info: dict = {"count": 0, "items": [], "sources": {}, "note": ""}
    if is_pdf:
        layer_text = ""
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            layer_text = "\n".join((p.extract_text() or "") for p in reader.pages)
        except Exception:
            layer_text = ""
        layer_models = modelstring.models_in(layer_text)
        parser_models = modelstring.models_in(markdown)
        merged = list(dict.fromkeys(layer_models + parser_models))
        only_layer = [m for m in layer_models if m not in parser_models]
        if only_layer:
            lost = "、".join(only_layer[:6])
            note = (f"文本层 {len(layer_models)} 个 / 解析产物 {len(parser_models)} 个，"
                    f"合并去重 {len(merged)} 个。其中 {len(only_layer)} 个只在文本层出现，"
                    f"解析产物把它们弄丢了：{lost}")
        elif merged:
            note = (f"文本层 {len(layer_models)} 个 / 解析产物 {len(parser_models)} 个，"
                    f"合并去重 {len(merged)} 个，两条来源一致。")
        else:
            note = "没有识别到像型号的字符串。"
        model_info = {
            "count": len(merged),
            "items": merged[:80],
            "sources": {"text_layer": len(layer_models), "parser": len(parser_models),
                        "only_in_layer": len(only_layer)},
            "note": note,
        }
    else:
        got = modelstring.models_in(markdown)
        model_info = {
            "count": len(got),
            "items": got[:80],
            "sources": {"vision": len(got)},
            "note": ("图片没有文本层，型号只能来自视觉模型的描述，没法交叉校验；"
                     "要更高保真得先把它当文档过一遍 OCR。" if got
                     else "视觉描述里没有出现像型号的字符串。"),
        }

    report = {
        "file": {"name": name, "bytes": len(data),
                 "kind": "pdf" if is_pdf else "image", "mime": mime},
        "engine": engine,
        "total_ms": sum(s["ms"] for s in stages),
        "stages": stages,
        "overlay": overlay,
        "models": model_info,
        "markdown": markdown[:12000],
    }

    db.log_action(user["username"], user["role"], "docai", "analyze",
                  f"file={name} engine={engine} chars={len(markdown)}")
    return report


@router.get("/methods")
def methods(_: dict = Depends(get_current_user)):
    """业界方法对照表。前端直接渲染，避免把讲法散落在 JS 里。"""
    return {
        "pipeline": [
            {"step": 1, "id": "layout", "name": "版面分析 Layout",
             "what": "判断这一页有哪些区块：标题、正文、表格、图、页眉页脚，以及它们的阅读顺序",
             "industry": "Azure DI 用 Layout 模型输出段落角色；Textract 给 BLOCK/LINE/WORD 树；MinerU 用 DocLayout-YOLO 出 bbox",
             "here": "按 Markdown 结构线索切块（标题层级 / 表格边界 / 代码围栏），不跑版面模型"},
            {"step": 2, "id": "recognize", "name": "文字识别 Recognition",
             "what": "把区块里的像素变成字符，并给出「谁认的、可不可信」",
             "industry": "有文本层就直接抽（pypdf / pdfplumber）；扫描件走 OCR（PaddleOCR / Tesseract）；复杂版面走端到端模型（MinerU / Docling）",
             "here": "PDF 先本地 MinerU（自带 OCR），不可达降级 pypdf；图片直接交给多模态模型"},
            {"step": 3, "id": "structure", "name": "结构还原 Structure",
             "what": "把二维关系还原出来：表格的行列、合并单元格、跨页接续、阅读顺序",
             "industry": "Textract 给单元格级 CELL 与 row/col 索引；Azure DI 的 table 带 rowSpan/colSpan；这一步做不好，后面全是错的",
             "here": "管道表解析到 cell 级（row/col/value），并用 ragged_rows 标记「列数不齐」的可疑表"},
            {"step": 4, "id": "semantic", "name": "语义结构化 Semantic",
             "what": "抽成字段：文档类型、章节要点、参数名值单位，让下游按 key 取值",
             "industry": "Azure DI 的自定义抽取模型、AWS Comprehend、LLM 直抽（LlamaParse / Unstructured 的 hi_res + schema）",
             "here": "LLM 按固定 schema 抽 JSON，失败退化为规则抽取并标注 mode=rule"},
        ],
        "vendors": [
            {"name": "Azure Document Intelligence", "strength": "预置模型多、表格 rowSpan 完整", "cost": "按页计费"},
            {"name": "AWS Textract", "strength": "表格/表单 cell 级稳定", "cost": "按页计费，表格另计"},
            {"name": "Google Document AI", "strength": "OCR 质量与多语言强", "cost": "按页计费"},
            {"name": "MinerU", "strength": "开源、公式/表格/扫描件一体，可本地部署", "cost": "自建算力"},
            {"name": "Docling (IBM)", "strength": "开源、版面模型 + 阅读顺序", "cost": "自建算力"},
            {"name": "Unstructured / LlamaParse", "strength": "面向 RAG 的分块友好、支持 schema 抽取", "cost": "开源版 / 按页"},
        ],
        "warning": "①②③ 里任何一步错了，④ 抽出来的字段就是「看起来对的错数据」，所以本页把中间产物全部摊开。",
    }
