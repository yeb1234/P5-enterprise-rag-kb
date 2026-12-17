"""MinerU 本地解析服务客户端（标准库实现，零第三方依赖）。

为什么要走 HTTP 服务，而不是把模型塞进 webapp 进程或每次调 CLI：

1. **模型加载是一次性成本，不是每次成本。** 实测 llama.cpp 的 VLM 冷启动要 34 秒，
   而真正解析 3 页只要 2 秒。CLI 每次调用都重付这 34 秒；常驻服务只付一次。
2. **解析是 CPU/GPU 密集型。** 放进 webapp 进程会和 SSE 问答抢资源，
   一次扫描件解析就能把并发问答拖慢。
3. **必须能降级。** 服务没起、崩了、超时，上传链路都不能 500——
   回退到 pypdf 文本层，并把降级原因记进 `documents.parse_meta`。

服务端是 MinerU 4.x 的 `mineru-api`（异步 Tasks API）：
    创建任务 → 按服务端给的上传链接传内容 → 轮询 → 下载 zip（markdown + middle_json）

配置（都在 `.env`）：
    WEBAPP_MINERU_URL     服务地址，空则整体禁用（默认空）
    WEBAPP_MINERU_TIER    flash / basic / standard / advanced（默认 basic）
    WEBAPP_MINERU_TIMEOUT 单份文件最长等待秒数（默认 180）
    WEBAPP_MINERU_POLL    轮询间隔秒数（默认 1.0）
"""
from __future__ import annotations

import io
import json
import os
import time
import urllib.error
import urllib.request
import uuid
import zipfile

from webapp.envfile import load_env

load_env()


class MinerUError(RuntimeError):
    """解析服务不可用 / 返回异常。调用方必须捕获并降级，不能让它冒到上传接口。"""


def base_url() -> str:
    return (os.getenv("WEBAPP_MINERU_URL") or "").strip().rstrip("/")


def enabled() -> bool:
    return bool(base_url())


def tier() -> str:
    return (os.getenv("WEBAPP_MINERU_TIER") or "basic").strip() or "basic"


def _timeout() -> float:
    try:
        return float(os.getenv("WEBAPP_MINERU_TIMEOUT") or 180)
    except ValueError:
        return 180.0


def _poll() -> float:
    try:
        return max(0.2, float(os.getenv("WEBAPP_MINERU_POLL") or 1.0))
    except ValueError:
        return 1.0


# 档位优先级：先按配置/入参，再按「显存占用从小到大」退。flash 只做原生文本抽取
# 与轻量 OCR，不加载版面模型，所以它是兜底而不是升级目标。
_TIER_FALLBACK = ("flash", "basic", "standard", "advanced")


def _tier_candidates(preferred: str) -> list[str]:
    out = [preferred]
    for t in _TIER_FALLBACK:
        if t not in out:
            out.append(t)
    return out


def _req(url: str, *, data: bytes | None = None, method: str = "GET",
         headers: dict | None = None, timeout: float = 30.0) -> bytes:
    h = dict(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise MinerUError(f"HTTP {e.code} {url} {body}") from e
    except Exception as e:  # 连接拒绝、超时、DNS
        raise MinerUError(f"请求失败 {url}: {e}") from e


def _json(url: str, **kw) -> dict:
    raw = _req(url, **kw)
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise MinerUError(f"响应不是 JSON: {raw[:200]!r}") from e


def health(timeout: float = 3.0) -> bool:
    """轻量探活。失败返回 False，不抛异常——调用方只关心「能不能用」。"""
    if not enabled():
        return False
    try:
        d = _json(f"{base_url()}/v1/health", timeout=timeout)
        return (d.get("status") or "").lower() == "ok"
    except Exception:
        return False


# ----------------------------------------------------------------------
# 结果结构
# ----------------------------------------------------------------------
def _block_text(block: dict) -> str:
    """把一个 middle_json block 的正文取出来。

    content 是数组，元素按 type 区分：text / equation / table / image，
    表格还会再细一层成 table_caption / table_body / table_footnote。

    踩过：早期只认 `table` 且要求 `content` 是字符串，于是**表格块整块被当成空块丢掉**
    （`if not text: continue` 直接跳过）。表现是 markdown 里表格好好的、页面 bbox 里却
    一个表格框都没有——因为 markdown 来自 MinerU 生成的 .md，不走这个函数，
    只有 `pages` 的结构走它，两条路的数据源不一样。
    """
    parts = []
    for c in block.get("content") or []:
        if not isinstance(c, dict):
            continue
        t = c.get("type")
        if t == "text":
            parts.append(str(c.get("content") or ""))
        elif t == "equation":
            latex = c.get("content") or c.get("latex") or ""
            if latex:
                parts.append(f"${latex}$")
        elif t in ("table", "image"):
            v = c.get("content")
            if isinstance(v, str) and v.strip():
                parts.append(v)
        elif t in ("table_caption", "table_footnote", "table_body",
                   "image_caption", "image_footnote"):
            # 这几类 content 可能是字符串，也可能再嵌一层 {'type':'text','content':...}
            v = c.get("content")
            if isinstance(v, str) and v.strip():
                parts.append(v)
            elif isinstance(v, list):
                for sub in v:
                    if not isinstance(sub, dict):
                        continue
                    sv = sub.get("content")
                    if isinstance(sv, str) and sv.strip():
                        parts.append(sv)
    return "\n".join(p for p in parts if p).strip()


_BLOCK_TYPE = {
    "paragraph_title": "heading",
    "title": "heading",
    "doc_title": "heading",
    "text": "paragraph",
    "list": "paragraph",
    "table": "table",
    "page_number": "header",
    "image": "image",
    "figure": "image",
    "equation": "equation",
    "interline_equation": "equation",
}


def _pages_from_middle(mj: dict) -> list[dict]:
    pages = []
    for p in mj.get("pages") or []:
        idx = p.get("page_idx")
        blocks = []
        for b in p.get("blocks") or []:
            text = _block_text(b)
            if not text:
                continue
            blocks.append({
                "block_type": _BLOCK_TYPE.get(b.get("type") or "", "paragraph"),
                "text": text,
                "level": b.get("level"),
                "bbox": b.get("bbox"),
                "raw_type": b.get("type"),
            })
        pages.append({
            "page_no": (int(idx) + 1) if isinstance(idx, int) else len(pages) + 1,
            "text": "\n".join(x["text"] for x in blocks),
            "blocks": blocks,
        })
    return pages


def parse_pdf(payload: bytes, filename: str, *, tier_name: str | None = None,
              timeout: float | None = None) -> dict:
    """把一份 PDF/图片交给本地 MinerU 解析，返回 markdown + 页级结构。

    返回：
        {
          "markdown": str,          # 用于入库的正文（含标题层级、表格、公式）
          "pages": [...],           # 按页拆开的 block 列表，便于引用定位
          "tier": "basic",
          "duration_ms": int | None,
          "parser_version": str | None,
          "task_id": str,
        }

    任一环节失败抛 MinerUError；调用方负责降级并记录原因。
    """
    if not enabled():
        raise MinerUError("MinerU 未启用（WEBAPP_MINERU_URL 为空）")
    url = base_url()
    use_tier = (tier_name or tier()).strip() or "basic"
    budget = _timeout() if timeout is None else float(timeout)

    # 1) 建任务：只声明文件清单，服务端分配 file_id 与上传链接
    #
    # 档位协商（2026-12-15 修）：服务端是用 `mineru-api --tier flash` 起的，
    # 能提供哪些档由启动参数决定，而健康检查不返回档位列表。客户端如果死按
    # 默认 basic 发请求，会拿到 400 `Tier 'basic' is not available`，然后被上层
    # 当成「MinerU 崩了」降级到 pypdf——扫描件直接 no_text_layer，看起来像
    # 解析器坏了，其实是档位对不上。所以这里遇到档位类 400 就按 flash → basic
    # 的顺序换档重试一次：宁可降画质，也不要整条链路失败。
    created = None
    tried: list[str] = []
    for cand in _tier_candidates(use_tier):
        tried.append(cand)
        try:
            created = _json(f"{url}/v1/tasks", method="POST",
                            data=json.dumps({
                                "tier": cand,
                                "ocr_mode": "auto",
                                "output_formats": ["default"],
                                "files": [{"file_name": filename or "upload.pdf",
                                           "bytes": len(payload)}],
                            }).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            timeout=30)
            use_tier = cand
            break
        except MinerUError as e:
            if "Tier" not in str(e) and "tier" not in str(e):
                raise
            continue
    if created is None:
        raise MinerUError(f"没有可用档位（尝试过 {tried}）")
    task_id = created.get("task_id")
    files = created.get("files") or []
    if not task_id or not files:
        raise MinerUError(f"创建任务响应异常: {created}")
    up = files[0].get("upload") or {}
    up_url = up.get("url")
    if not up_url:
        raise MinerUError(f"未拿到上传链接: {files[0]}")

    # 2) 上传正文：地址与请求头都用服务端给的，不自己拼
    _req(up_url, data=payload, method="PUT",
         headers=up.get("headers") or {"Content-Type": "application/octet-stream"},
         timeout=120)

    # 3) 轮询到终态
    deadline = time.time() + budget
    detail = None
    while time.time() < deadline:
        detail = _json(f"{url}/v1/tasks/{task_id}", timeout=30)
        st = (detail.get("status") or "").lower()
        if st in ("completed", "partial", "failed", "canceled"):
            break
        time.sleep(_poll())
    if detail is None or (detail.get("status") or "").lower() not in (
            "completed", "partial"):
        raise MinerUError(
            f"任务未成功: status={(detail or {}).get('status')} "
            f"error={(detail or {}).get('error')}")

    fd = (detail.get("files") or [{}])[0]
    result_url = fd.get("result_url")
    if not result_url:
        raise MinerUError(f"无结果下载地址: {fd}")

    # 4) 下载 zip 并解出 markdown + middle_json
    blob = _req(result_url, timeout=120)
    markdown, pages = "", []
    if blob[:2] == b"PK":
        try:
            z = zipfile.ZipFile(io.BytesIO(blob))
            names = z.namelist()
            md_name = next((n for n in names if n.endswith(".md")), None)
            if md_name:
                markdown = z.read(md_name).decode("utf-8", "replace")
            mj_name = next((n for n in names if n.endswith("middle_json.json")), None)
            if mj_name:
                pages = _pages_from_middle(json.loads(z.read(mj_name).decode("utf-8")))
        except zipfile.BadZipFile as e:
            raise MinerUError(f"结果不是合法 zip: {e}") from e
    else:
        # 非 zip 时退一步：当作纯 markdown 处理
        markdown = blob.decode("utf-8", "replace")

    if not markdown.strip() and not pages:
        raise MinerUError("解析结果为空")

    parse = fd.get("parse") or {}
    return {
        "markdown": markdown.strip(),
        "pages": pages,
        "tier": parse.get("tier") or use_tier,
        "duration_ms": parse.get("duration_ms"),
        "parser_version": parse.get("parser_version"),
        "task_id": task_id,
    }


def markdown_from_pages(pages: list[dict]) -> str:
    """兜底：结果 zip 里没有 markdown.md 时，用页级 blocks 重建一份。

    标题按 level 还原 `#` 层级——丢层级会让 chunk_text 认不出章节边界，
    整份文档会退化成一个大段落。
    """
    out = []
    for p in pages:
        for b in p.get("blocks") or []:
            t = b.get("block_type")
            text = b.get("text") or ""
            if not text:
                continue
            if t == "heading":
                lvl = b.get("level")
                lvl = lvl if isinstance(lvl, int) and 1 <= lvl <= 6 else 2
                out.append("#" * lvl + " " + text)
            elif t == "table":
                out.append(text)
            else:
                out.append(text)
    return "\n\n".join(out).strip()
