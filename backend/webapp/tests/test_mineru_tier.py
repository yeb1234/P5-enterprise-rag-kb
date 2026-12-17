"""MinerU 档位协商与上传文件名还原的回归用例。

两条都是 2026-12-15 端到端演练里真实踩到的坑：

1. 服务端 `mineru-api --tier flash` 只开 flash，客户端默认请求 basic，
   拿到 400 `Tier 'basic' is not available` 后被当成「服务崩了」回退 pypdf，
   扫描件直接 no_text_layer。修法是按档位链换档重试。
2. PowerShell / curl 上传时文件名走 RFC 2047（`=?utf-8?B?...?=`），
   FastAPI 原样透传，`Path(name).suffix` 变成 `?=`，PDF 被判成不支持格式。

测试不打真服务：`_json` / `_req` 用假实现替换，只验证协商与解码逻辑。
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from webapp import mineru
from webapp.routers_docs import _clean_filename


def _zip_bytes(md: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("result.md", md)
    return buf.getvalue()


def test_tier_candidates_keeps_preferred_first():
    assert mineru._tier_candidates("basic")[0] == "basic"
    assert "flash" in mineru._tier_candidates("basic")
    # 不重复
    got = mineru._tier_candidates("flash")
    assert got.count("flash") == 1


def test_parse_pdf_falls_back_when_tier_unavailable(monkeypatch):
    """basic 被拒 → 自动换 flash 成功，返回的 tier 必须是实际生效的档位。"""
    calls: list[str] = []

    def fake_json(url, **kw):
        if url.endswith("/v1/tasks"):
            tier = json.loads(kw["data"].decode())["tier"]
            calls.append(tier)
            if tier != "flash":
                raise mineru.MinerUError(
                    "HTTP 400 %s {\"error\":{\"message\":\"Tier '%s' is not available\"}}"
                    % (url, tier))
            return {"task_id": "job_t", "files": [
                {"file_id": "f1", "upload": {"url": "http://x/up", "headers": {}}}]}
        if "/v1/tasks/job_t" in url:
            return {"status": "completed", "files": [
                {"result_url": "http://x/result.zip",
                 "parse": {"tier": "flash", "duration_ms": 12,
                           "parser_version": "4.2.3"}}]}
        raise AssertionError("unexpected url " + url)

    def fake_req(url, **kw):
        if url.endswith("result.zip"):
            return _zip_bytes("# 标题\n\n正文 500 小时")
        return b""

    monkeypatch.setenv("WEBAPP_MINERU_URL", "http://mineru.test")
    monkeypatch.setattr(mineru, "_json", fake_json)
    monkeypatch.setattr(mineru, "_req", fake_req)
    monkeypatch.setattr(mineru.time, "sleep", lambda *_: None)

    got = mineru.parse_pdf(b"%PDF-1.4 test", "a.pdf", tier_name="basic")
    assert calls[0] == "basic" and "flash" in calls
    assert got["tier"] == "flash"
    assert "500 小时" in got["markdown"]


def test_parse_pdf_raises_when_all_tiers_rejected(monkeypatch):
    def fake_json(url, **kw):
        raise mineru.MinerUError('HTTP 400 {"message":"Tier not available"}')

    monkeypatch.setenv("WEBAPP_MINERU_URL", "http://mineru.test")
    monkeypatch.setattr(mineru, "_json", fake_json)
    with pytest.raises(mineru.MinerUError):
        mineru.parse_pdf(b"%PDF-1.4", "a.pdf", tier_name="basic")


def test_clean_filename_decodes_rfc2047():
    encoded = "=?utf-8?B?56m65Y6L5py6S0EtNzXnu7TmiqTkv53lhbvmiYvlhoxf5rWL6K+V5qC35pysLnBkZg==?="
    assert _clean_filename(encoded).endswith(".pdf")


def test_clean_filename_keeps_plain_ascii():
    assert _clean_filename("ka75-manual.pdf") == "ka75-manual.pdf"
    assert _clean_filename("") == "upload.bin"