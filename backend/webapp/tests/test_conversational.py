"""多轮上下文：指代判定的纯函数 + 改写降级行为。

这一层的价值全在「什么时候该改写」这个判断上——判断错了，
要么白花一次模型调用把好问题改坏，要么放过一句「那个鼠标」直接答非所问。
所以重点测 needs_context 的边界，而不是去 mock 一个 LLM。
"""
from __future__ import annotations

import pytest

from webapp import conversational as cv


HIST = [
    {"role": "user", "content": "PRO WIRELESS 的 DPI 指示灯怎么看？"},
    {"role": "assistant", "content": "DPI 指示灯在鼠标底部，三颗 LED 对应不同档位。"},
]


@pytest.mark.parametrize("q", [
    "对，就是那个鼠标。",
    "它支持多大范围？",
    "这个的电池怎么换",
    "上面说的第三点是什么意思",
    "那配对呢",
    "继续",
    "还有呢",
])
def test_needs_context_for_followups(q):
    assert cv.needs_context(q, HIST) is True


@pytest.mark.parametrize("q", [
    "PRO WIRELESS 鼠标支持多远的无线范围？",
    "如何给设备配网",
    "PAN1323ETU 的封装尺寸是多少",
    "请把 DPI 配置文件的三个 LED 指示灯含义列出来",
])
def test_selfcontained_questions_not_rewritten(q):
    assert cv.needs_context(q, HIST) is False


def test_no_history_never_rewrites():
    assert cv.needs_context("对，就是那个鼠标。", []) is False
    assert cv.needs_context("对，就是那个鼠标。", None) is False


def test_empty_question():
    assert cv.needs_context("", HIST) is False
    assert cv.needs_context("   ", HIST) is False


def test_condense_skips_without_history():
    q, mode, note = cv.condense("对，就是那个鼠标。", [])
    assert (q, mode) == ("对，就是那个鼠标。", "skip")
    assert "首轮" in note


def test_condense_skips_selfcontained():
    q, mode, note = cv.condense("如何给设备配网", HIST)
    assert mode == "skip"
    assert q == "如何给设备配网"


def test_format_history_truncates_long_answer():
    long_hist = [{"role": "assistant", "content": "很长的回答" * 200}]
    out = cv.format_history(long_hist)
    assert out.startswith("助手：")
    assert out.endswith("…")
    assert len(out) < 400


def test_clean_rejects_none_and_self_answer():
    assert cv._clean("NONE") == ""
    assert cv._clean("无") == ""
    assert cv._clean("") == ""
    # 自问自答（两句话以上）不可信，放弃改写
    assert cv._clean("那个鼠标是 PRO WIRELESS。它支持 10 米。") == ""
    assert cv._clean("“PRO WIRELESS 鼠标的配对方式”") == "PRO WIRELESS 鼠标的配对方式"


def test_condense_handles_offline_provider(monkeypatch):
    """offline provider 没 base_url，必须退成 failed 而不是抛异常。"""
    class _Off:
        model_label = "offline-stub"
        base_url = ""
        api_key = ""

    monkeypatch.setattr("webapp.providers.get_llm", lambda: _Off())
    q, mode, note = cv.condense("对，就是那个鼠标。", HIST)
    assert q == "对，就是那个鼠标。"
    assert mode in ("failed", "unresolved")
