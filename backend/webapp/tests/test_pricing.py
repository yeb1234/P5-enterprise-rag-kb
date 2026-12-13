"""调用成本估算：峰谷分时、缓存折价、上报字段形状。

这一层算错不会让服务挂，只会让成本报表悄悄偏——最需要钉死边界。
"""
from __future__ import annotations

import os
from datetime import datetime

import pytest

from webapp import pricing


def _cst(y, m, d, hour, minute=0):
    return datetime(y, m, d, hour, minute, tzinfo=pricing.CST)


def test_off_peak_prices_on_weekend():
    # 2026-11-29 是周日，上午十点也是空闲价
    assert pricing.is_peak(_cst(2026, 11, 29, 10)) is False
    p = pricing.unit_prices(_cst(2026, 11, 29, 10))
    assert p == {"input_miss": 1.0, "input_hit": 0.02, "output": 4.0}


def test_peak_on_weekday_morning_and_afternoon():
    assert pricing.is_peak(_cst(2026, 11, 30, 10)) is True      # 周一 10:00
    assert pricing.is_peak(_cst(2026, 11, 30, 15)) is True      # 周一 15:00
    p = pricing.unit_prices(_cst(2026, 11, 30, 10))
    assert p["input_miss"] == 2.0 and p["output"] == 8.0


def test_peak_hour_boundaries_are_half_open():
    # 12:00 整已离开高峰，14:00 整进入高峰，18:00 整离开
    assert pricing.is_peak(_cst(2026, 11, 30, 12, 0)) is False
    assert pricing.is_peak(_cst(2026, 11, 30, 13, 59)) is False
    assert pricing.is_peak(_cst(2026, 11, 30, 14, 0)) is True
    assert pricing.is_peak(_cst(2026, 11, 30, 17, 59)) is True
    assert pricing.is_peak(_cst(2026, 11, 30, 18, 0)) is False


def test_naive_datetime_is_read_as_beijing():
    # 不带时区的时间按北京时间理解，不当成 UTC
    assert pricing.is_peak(datetime(2026, 11, 30, 10)) is True


def test_estimate_splits_cached_input():
    est = pricing.estimate(prompt_tokens=1000, cached_tokens=800,
                           completion_tokens=200, at=_cst(2026, 11, 29, 10))
    assert est["usage"] == {"input": 200, "input_cached_tokens": 800,
                            "output": 200, "total": 1200}
    # 200 * 1e-6 * 1 + 800 * 1e-6 * 0.02 + 200 * 1e-6 * 4
    assert est["cost"]["input"] == pytest.approx(0.0002)
    assert est["cost"]["input_cached_tokens"] == pytest.approx(0.000016)
    assert est["cost"]["output"] == pytest.approx(0.0008)
    assert est["cost"]["total"] == pytest.approx(0.001016)
    # 上报给 Langfuse 的是美元口径，避免它的 `$` 符号把元读成美元
    assert est["cost_usd"]["total"] == pytest.approx(0.001016 / 7.1)


def test_zero_usage_costs_nothing():
    est = pricing.estimate(0, 0, 0, at=_cst(2026, 11, 29, 10))
    assert est["cost"]["total"] == 0
    assert est["usage"]["total"] == 0


def test_cached_never_exceeds_prompt():
    # 网关偶尔报 cached > prompt（缓存跨请求命中），不能算出负数输入
    est = pricing.estimate(prompt_tokens=100, cached_tokens=300,
                           completion_tokens=10, at=_cst(2026, 11, 29, 10))
    assert est["usage"]["input"] == 0
    assert est["usage"]["input_cached_tokens"] == 100


def test_env_override(monkeypatch):
    monkeypatch.setenv("WEBAPP_PRICE_INPUT_MISS", "3")
    monkeypatch.setenv("WEBAPP_PRICE_OUTPUT", "12")
    monkeypatch.setenv("WEBAPP_PRICE_PEAK_MULT", "1")
    p = pricing.unit_prices(_cst(2026, 11, 30, 10))
    assert p["input_miss"] == 3.0
    assert p["output"] == 12.0


def test_bad_env_value_falls_back(monkeypatch):
    monkeypatch.setenv("WEBAPP_PRICE_OUTPUT", "abc")
    assert pricing.unit_prices(_cst(2026, 11, 29, 10))["output"] == 4.0


def test_disable_switch(monkeypatch):
    monkeypatch.setenv("WEBAPP_PRICE_ENABLED", "0")
    assert pricing.enabled() is False
    monkeypatch.setenv("WEBAPP_PRICE_ENABLED", "1")
    assert pricing.enabled() is True


def test_currency_default_cny(monkeypatch):
    monkeypatch.delenv("WEBAPP_PRICE_CURRENCY", raising=False)
    assert pricing.currency() == "CNY"
    assert pricing.estimate(1, 0, 1, at=_cst(2026, 11, 29, 10))["currency"] == "CNY"
