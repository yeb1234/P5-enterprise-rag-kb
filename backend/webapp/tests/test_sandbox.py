"""沙盒客户端的契约测试。

这里**不测**隔离效果——那是 `docker inspect` 与真实容器的事，已在本机逐条实测。
这里只锁三件容易回归的事：

1. 开关是 off 时**必须拒绝**，不能悄悄本地执行；
2. 服务不可达时抛 `SandboxUnavailable`，不能当成「代码跑失败了」；
3. 成功响应能正确映射成 `SandboxResult`，字段名两边不能漂。
"""
from __future__ import annotations

import json

import pytest

from webapp import sandbox_client


def _cfg(**kw) -> dict:
    base = {"sandbox_enabled": "on", "sandbox_url": "http://127.0.0.1:1", "sandbox_timeout_s": "5"}
    base.update(kw)
    return base


def test_disabled_by_default_raises():
    with pytest.raises(sandbox_client.SandboxUnavailable):
        sandbox_client.run_python("print(1)", cfg=_cfg(sandbox_enabled="off"))


def test_missing_url_raises():
    with pytest.raises(sandbox_client.SandboxUnavailable):
        sandbox_client.run_python("print(1)", cfg=_cfg(sandbox_url=""))


def test_unreachable_service_raises_not_ok_false():
    """连不上 ≠ 代码出错。混成一个 False 会让调用方以为「代码有 bug」。"""
    with pytest.raises(sandbox_client.SandboxUnavailable):
        sandbox_client.run_python("print(1)", cfg=_cfg(), timeout_s=1)


def test_success_mapping(monkeypatch):
    payload = {
        "ok": True, "exit_code": 0, "stdout": "45\n", "stderr": "",
        "duration_ms": 320, "timed_out": False, "oom_killed": False,
        "error": None, "meta": {"timeout_s": 5},
    }

    class _Resp:
        def read(self) -> bytes:
            return json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(sandbox_client.urllib.request, "urlopen", lambda *a, **k: _Resp())
    r = sandbox_client.run_python("print(45)", cfg=_cfg())
    assert r.ok is True
    assert r.exit_code == 0
    assert r.stdout == "45\n"
    assert r.timed_out is False


def test_timeout_and_oom_flags_survive(monkeypatch):
    """超时 / OOM 是两种不同的失败，不能压成同一个 ok=False 就完事。"""
    payload = {
        "ok": False, "exit_code": 137, "stdout": "", "stderr": "",
        "duration_ms": 2900, "timed_out": True, "oom_killed": False,
        "error": "执行超时，容器已强杀", "meta": {},
    }

    class _Resp:
        def read(self) -> bytes:
            return json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(sandbox_client.urllib.request, "urlopen", lambda *a, **k: _Resp())
    r = sandbox_client.run_python("while True: pass", cfg=_cfg(), timeout_s=3)
    assert r.ok is False
    assert r.timed_out is True
    assert r.exit_code == 137
    assert "超时" in (r.error or "")


def test_bad_json_raises_unavailable(monkeypatch):
    class _Resp:
        def read(self) -> bytes:
            return b"<html>502</html>"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(sandbox_client.urllib.request, "urlopen", lambda *a, **k: _Resp())
    with pytest.raises(sandbox_client.SandboxUnavailable):
        sandbox_client.run_python("print(1)", cfg=_cfg())
