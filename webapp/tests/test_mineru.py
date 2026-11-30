"""MinerU 接入层的契约测试：不依赖真实服务，只钉住「映射」与「降级」两件事。

为什么这两件事必须钉死：
- 映射错了（block_type / 页码），引用会指到错误的页，比解析失败更难发现；
- 降级没兜住，MinerU 一挂上传链路就 500，整条知识库不可用。
"""
import json
import zipfile
from io import BytesIO

import pytest

from webapp import mineru, rag


# ---------------------------------------------------------------- 映射
def test_pages_from_middle_maps_types_and_page_numbers():
    mj = {"pages": [
        {"page_idx": 0, "blocks": [
            {"type": "paragraph_title", "level": 2,
             "content": [{"type": "text", "content": "一、总则"}]},
            {"type": "text", "content": [{"type": "text", "content": "正文一"}]},
            {"type": "table",
             "content": [{"type": "table", "content": "| a | b |\n|---|---|\n| 1 | 2 |"}]},
        ]},
        {"page_idx": 2, "blocks": [
            {"type": "interline_equation",
             "content": [{"type": "equation", "content": "E=mc^2"}]},
        ]},
    ]}
    pages = mineru._pages_from_middle(mj)
    assert [p["page_no"] for p in pages] == [1, 3]  # page_idx 从 0 起，页码从 1 起
    assert [b["block_type"] for b in pages[0]["blocks"]] == ["heading", "paragraph", "table"]
    assert pages[0]["blocks"][0]["level"] == 2
    assert pages[1]["blocks"][0]["block_type"] == "equation"


def test_empty_blocks_are_dropped():
    mj = {"pages": [{"page_idx": 0, "blocks": [
        {"type": "text", "content": [{"type": "text", "content": "   "}]},
        {"type": "text", "content": [{"type": "text", "content": "有内容"}]},
    ]}]}
    pages = mineru._pages_from_middle(mj)
    assert len(pages[0]["blocks"]) == 1


def test_markdown_from_pages_restores_heading_level():
    pages = [{"page_no": 1, "blocks": [
        {"block_type": "heading", "text": "一级标题", "level": 1},
        {"block_type": "heading", "text": "无 level 的标题", "level": None},
        {"block_type": "paragraph", "text": "正文"},
    ]}]
    md = mineru.markdown_from_pages(pages)
    assert md.startswith("# 一级标题")
    assert "\n\n## 无 level 的标题" in md  # 缺 level 时降级为 h2，而不是丢掉层级


# ---------------------------------------------------------------- 降级
def test_parse_pdf_raises_when_disabled(monkeypatch):
    monkeypatch.setenv("WEBAPP_MINERU_URL", "")
    with pytest.raises(mineru.MinerUError):
        mineru.parse_pdf(b"%PDF-1.4", "x.pdf")


def _fake_pypdf(monkeypatch, page_text: str):
    """替换 sys.modules 里的 pypdf，让降级分支可测而不依赖真实 PDF/xref。

    这里要验证的是「MinerU 失败后我们怎么决策」，不是 pypdf 能不能解析 PDF；
    手写合法 xref 的代价远大于收益。
    """
    import sys
    import types

    class _Page:
        def extract_text(self):
            return page_text

    class _Reader:
        def __init__(self, *a, **kw):
            self.pages = [_Page()]

    monkeypatch.setitem(sys.modules, "pypdf",
                        types.SimpleNamespace(PdfReader=_Reader))


def test_pdf_text_falls_back_to_pypdf_when_mineru_fails(monkeypatch, tmp_path):
    """MinerU 抛错时，必须回退 pypdf 并把原因写进 meta，而不是把异常冒出去。"""
    def boom(*a, **kw):
        raise mineru.MinerUError("connection refused")

    monkeypatch.setenv("WEBAPP_MINERU_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(mineru, "parse_pdf", boom)
    _fake_pypdf(monkeypatch, "hello pypdf fallback")

    p = tmp_path / "t.pdf"
    p.write_bytes(b"%PDF-1.4 fake")

    text, meta = rag._pdf_text(p)
    assert "hello" in (text or "")
    assert meta["parser"] == "pypdf"
    assert meta["degraded"] == "mineru_fallback"
    assert "connection refused" in meta["reason"]


def test_pdf_text_reports_no_text_layer(monkeypatch, tmp_path):
    """扫描件 + MinerU 不可用：返回 None 且标明原因，不能塞占位文本进检索。"""
    monkeypatch.setenv("WEBAPP_MINERU_URL", "")
    _fake_pypdf(monkeypatch, "   ")  # 有页但抽不出字

    p = tmp_path / "blank.pdf"
    p.write_bytes(b"%PDF-1.4 fake")
    text, meta = rag._pdf_text(p)
    assert text is None
    assert meta["degraded"] == "no_text_layer"
    assert meta["reason"] == "mineru_disabled"


def test_extract_text_with_meta_for_plain_text(tmp_path):
    p = tmp_path / "a.md"
    p.write_text("# 标题\n正文", encoding="utf-8")
    text, meta = rag.extract_text_with_meta(p)
    assert text == "# 标题\n正文"
    assert meta["parser"] == "text"


def test_extract_text_unsupported_format(tmp_path):
    p = tmp_path / "a.docx"
    p.write_bytes(b"x")
    text, meta = rag.extract_text_with_meta(p)
    assert text is None and meta["degraded"] == "unsupported_format"


def test_parse_pdf_reads_markdown_and_pages_from_zip(monkeypatch):
    """core: 结果 zip 解包后能同时拿到 markdown 与页级结构。"""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("markdown.md", "## 标题\n正文")
        z.writestr("middle_json.json", json.dumps({"pages": [
            {"page_idx": 0, "blocks": [{"type": "text",
                                        "content": [{"type": "text", "content": "正文"}]}]}]}))
    blob = buf.getvalue()

    monkeypatch.setenv("WEBAPP_MINERU_URL", "http://stub")

    calls = {"n": 0}

    def fake_json(url, **kw):
        calls["n"] += 1
        if url.endswith("/v1/tasks"):
            return {"task_id": "t1", "status": "waiting-file", "files": [
                {"file_id": "f1", "file_name": "x.pdf", "status": "waiting-file",
                 "upload": {"url": "http://stub/up", "headers": {}, "expires_at": 0}}]}
        return {"task_id": "t1", "status": "completed", "files": [
            {"file_id": "f1", "status": "completed",
             "parse": {"tier": "basic", "duration_ms": 1234, "parser_version": "4.2.3"},
             "result_url": "http://stub/dl"}]}

    def fake_req(url, **kw):
        if url.endswith("/dl"):
            return blob
        return b""

    monkeypatch.setattr(mineru, "_json", fake_json)
    monkeypatch.setattr(mineru, "_req", fake_req)
    monkeypatch.setattr(mineru, "_poll", lambda: 0.0)

    got = mineru.parse_pdf(b"%PDF", "x.pdf")
    assert got["markdown"] == "## 标题\n正文"
    assert got["pages"][0]["page_no"] == 1
    assert got["duration_ms"] == 1234
    assert got["tier"] == "basic"
