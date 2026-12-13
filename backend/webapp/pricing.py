"""调用成本估算：把 token 数换成钱，供 Langfuse 直接显示。

为什么要自己算，而不是让 Langfuse 按 model 定价表算：
DeepSeek 是**峰谷分时定价**——工作日 9:00-12:00、14:00-18:00（北京时间）价格翻倍，
其余时段（含周末全天）是半价。Langfuse 的 model pricing 也支持按条件分档，
但条件只认 token 数、不认时钟，落在它那里会把峰时的调用按闲时记，
一条 trace 看着便宜、月底账单对不上。所以成本在这一层算准，用 `cost_details`
直接上报，Langfuse 只负责展示与聚合。

口径（元 / 百万 token，2026-09-10 起生效）：

|          | 空闲时段 | 高峰时段 |
| -------- | -------: | -------: |
| 输入·命中缓存 |    0.02 |    0.04 |
| 输入·未命中   |     1.0 |     2.0 |
| 输出         |     4.0 |     8.0 |

三个单价可用环境变量覆盖，换模型时不用改代码：
`WEBAPP_PRICE_INPUT_MISS` / `WEBAPP_PRICE_INPUT_HIT` / `WEBAPP_PRICE_OUTPUT`，
峰时倍数用 `WEBAPP_PRICE_PEAK_MULT`（默认 2），币种用 `WEBAPP_PRICE_CURRENCY`（默认 CNY）。

**币种是人民币，但上报给 Langfuse 的是折算后的美元**。Langfuse 的成本列把符号
写死成 `$`，如果我们把元直接塞进去，`$0.0009` 会被读成 0.0009 美元——实际是
0.0009 元，差 7 倍。所以：`cost_details` 报美元（按 `WEBAPP_PRICE_USD_RATE` 折算，
默认 7.1），`state["cost"]` / `done` 事件 / 日志仍用人民币，两边都不误导。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

# 中国没有夏令时，用固定偏移而不是 zoneinfo：Windows 上 zoneinfo 依赖 tzdata 包，
# 少一个依赖就少一个「本地能跑、换机器就崩」的点。
CST = timezone(timedelta(hours=8))

# 空闲时段单价（元 / 百万 token）
_OFF_PEAK = {"input_miss": 1.0, "input_hit": 0.02, "output": 4.0}

# 高峰时段：工作日（周一至周五）上午 9-12、下午 14-18，按请求**完成**时刻判定
PEAK_HOURS = ((9, 12), (14, 18))


def _env_float(name: str, default: float) -> float:
    try:
        raw = os.environ.get(name)
        return float(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    """`WEBAPP_PRICE_ENABLED=0` 时只报 token、不算钱（比如换了包月/自建模型）。"""
    return os.environ.get("WEBAPP_PRICE_ENABLED", "").strip().lower() not in ("0", "false", "off", "no")


def currency() -> str:
    return (os.environ.get("WEBAPP_PRICE_CURRENCY") or "CNY").strip().upper()


def usd_rate() -> float:
    """1 美元折多少人民币。只用于把成本报给 Langfuse（它的列固定是 $）。"""
    rate = _env_float("WEBAPP_PRICE_USD_RATE", 7.1)
    return rate if rate > 0 else 7.1


def unit_prices(at: datetime | None = None) -> dict[str, float]:
    """当前时段的单价（元 / 百万 token）。"""
    mult = _env_float("WEBAPP_PRICE_PEAK_MULT", 2.0) if is_peak(at) else 1.0
    return {
        "input_miss": _env_float("WEBAPP_PRICE_INPUT_MISS", _OFF_PEAK["input_miss"]) * mult,
        "input_hit": _env_float("WEBAPP_PRICE_INPUT_HIT", _OFF_PEAK["input_hit"]) * mult,
        "output": _env_float("WEBAPP_PRICE_OUTPUT", _OFF_PEAK["output"]) * mult,
    }


def is_peak(at: datetime | None = None) -> bool:
    """是否是高峰时段。

    `at` 传 UTC 或带时区的时间都行；naive 时间按北京时间理解。
    周末全天算空闲——官方口径是「含周末休息日」。
    """
    at = at or datetime.now(CST)
    if at.tzinfo is None:
        at = at.replace(tzinfo=CST)
    local = at.astimezone(CST)
    if local.weekday() >= 5:           # 5=周六 6=周日
        return False
    hour = local.hour
    return any(start <= hour < end for start, end in PEAK_HOURS)


def estimate(prompt_tokens: int = 0, cached_tokens: int = 0,
             completion_tokens: int = 0, at: datetime | None = None,
             free: bool = False) -> dict:
    """按 token 数算这一跳的钱。

    返回的 `usage` 已拆成 Langfuse 认识的键：命中的输入单列
    （`input_cached_tokens`），否则 UI 上「命中部分便宜 50 倍」这件事完全体现不出来。

    `free=True` 用于本地模型（LM Studio）：电费不进这套口径，
    按 0 计但不隐藏 token 数——页面上要能看出「本地跑，成本 0，但花了 394 token、57 秒」。
    """
    prompt = max(int(prompt_tokens or 0), 0)
    cached = min(max(int(cached_tokens or 0), 0), prompt)
    completion = max(int(completion_tokens or 0), 0)
    miss = prompt - cached

    p = unit_prices(at)
    if free:
        p = {"input_miss": 0.0, "input_hit": 0.0, "output": 0.0}
    input_cost = miss / 1_000_000 * p["input_miss"]
    cached_cost = cached / 1_000_000 * p["input_hit"]
    output_cost = completion / 1_000_000 * p["output"]

    total = input_cost + cached_cost + output_cost
    rate = usd_rate()
    return {
        "usage": {
            "input": miss,
            "input_cached_tokens": cached,
            "output": completion,
            "total": prompt + completion,
        },
        # 人民币：业务口径，给 done 事件、日志、落库用
        "cost": {
            "input": input_cost,
            "input_cached_tokens": cached_cost,
            "output": output_cost,
            "total": total,
        },
        # 美元：只用于上报 Langfuse，避免它的 `$` 符号把元当成美元
        "cost_usd": {
            "input": input_cost / rate,
            "input_cached_tokens": cached_cost / rate,
            "output": output_cost / rate,
            "total": total / rate,
        },
        "peak": is_peak(at),
        "currency": currency(),
        "unit_prices": p,
    }


def humanize(total_cost: float) -> str:
    """给日志用的一句话成本，别在日志里打一串科学计数法。"""
    if total_cost <= 0:
        return "0"
    if total_cost < 0.0001:
        return f"{total_cost * 1_000_000:.2f}e-6"
    return f"{total_cost:.6f}"
