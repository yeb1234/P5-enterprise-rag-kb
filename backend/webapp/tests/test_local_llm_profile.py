"""本地 LLM 128K 上下文与两套档案隔离的回归测试（不触网）。

钉住三件事：
1. 本地模型走 local-a3b-strata 档案，云端 DeepSeek 走 cloud-flash，两套参数互不串；
2. 本地生成默认分段传（3 条候选、单项 800、总 1800 字符），而不是整篇文档；
3. 128K 上下文保险丝生效：即使异常长输入也会裁参考块，保证 system+参考+问题 < 窗口。
"""
from __future__ import annotations

from webapp import providers, settings
from webapp.upstream_rate_limit import estimate_tokens


def test_local_and_cloud_profiles_are_independent():
    local_cfg = {"llm_provider": "local", "local_llm_model": "qwen4-35b-a3b-compact",
                 "retrieval_profile": "auto", "rerank_provider": "external"}
    cloud_cfg = {"llm_provider": "deepseek", "deepseek_model": "deepseek-v4.1-flash",
                 "retrieval_profile": "auto", "rerank_provider": "external"}

    local = settings.effective_profile(local_cfg)
    cloud = settings.effective_profile(cloud_cfg)
    assert local["key"] == "local-a3b-strata"
    assert cloud["key"] == "cloud-flash"
    # 两套参数互不共用
    assert local["top_k"] == 3 and cloud["top_k"] == 5
    assert (local["ctx_total_chars"], local["ctx_item_chars"]) == (1800, 800)
    assert (cloud["ctx_total_chars"], cloud["ctx_item_chars"]) == (3000, 1200)
    assert local["max_tokens"] == 300 and cloud["max_tokens"] == 1200
    assert local["temperature"] == 0.0 and cloud["temperature"] == 0.3
    assert local["rewrite"] == "off" and cloud["rewrite"] == "on"
    assert local["prompt_key"] == "qa.answer.system.compact"
    assert cloud["prompt_key"] == "qa.answer.system"
    # 动本地档案 dict 不应污染云端档案
    before_cloud = dict(settings.RETRIEVAL_PROFILES["cloud-flash"])
    old_local_top_k = settings.RETRIEVAL_PROFILES["local-a3b-strata"]["top_k"]
    try:
        settings.RETRIEVAL_PROFILES["local-a3b-strata"]["top_k"] = 99
        cloud_after = settings.effective_profile(cloud_cfg)
        assert cloud_after["top_k"] == before_cloud["top_k"]
    finally:
        settings.RETRIEVAL_PROFILES["local-a3b-strata"]["top_k"] = old_local_top_k


def test_local_provider_gets_128k_guard_and_segmented_budget():
    cfg = settings.get_all()
    cfg = {**cfg, "llm_provider": "local", "local_llm_model": "qwen4-35b-a3b-compact"}
    llm = providers.get_llm(cfg)
    assert isinstance(llm, providers.OpenAILikeLLMProvider)
    assert llm.ctx_total_chars == 1800
    assert llm.ctx_item_chars == 800
    assert llm.max_tokens == 300
    assert llm.temperature == 0.0
    assert llm.reasoning_effort == "none"
    assert llm.context_token_limit == 131072


def test_local_messages_pass_segmented_chunks_within_budget():
    llm = providers.OpenAILikeLLMProvider(
        "http://127.0.0.1:18500/v1", "", "qwen4-35b-a3b-compact",
        ctx_total_chars=1800, ctx_item_chars=800, max_tokens=300,
        prompt_key="qa.answer.system.compact", reasoning_effort="none",
        temperature=0.0, context_token_limit=131072,
    )
    retrieved = [
        {"doc_id": f"d{i}", "doc_title": f"文档{i}", "text": ("甲" * 700 + "乙" * 300)}
        for i in range(1, 5)
    ]
    fit: dict = {}
    msgs = llm._messages("测试问题是什么？", retrieved, fit)
    user = msgs[1]["content"]
    doc_blocks = [p for p in user.split("<<<DOC ") if p.strip()][1:]
    assert len(doc_blocks) == 3  # top_k 上限由检索控制；这里预算只够放 3 条以内
    # 每个 <<<DOC ...>>> 正文不超过单项 800 字符（含裁剪标记）
    for block in doc_blocks:
        body = block.split(">>>\n", 1)[1].split("\n<<<END_DOC", 1)[0]
        assert len(body) <= 800
    assert fit["budget_chars"] == 1800
    assert fit["used_chars"] <= 1800
    total_tokens = estimate_tokens([m["content"] for m in msgs])
    # 远小于 128K 上下文窗口
    assert total_tokens < 3000
    assert total_tokens < llm.context_token_limit


def test_context_guard_truncates_reference_blocks_when_over_limit():
    llm = providers.OpenAILikeLLMProvider(
        "http://127.0.0.1:18500/v1", "", "qwen4-35b-a3b-compact",
        ctx_total_chars=100_000, ctx_item_chars=50_000, max_tokens=50,
        prompt_key="qa.answer.system.compact", temperature=0.0,
        context_token_limit=800,  # 人为压到 800 token，触发保险丝
    )
    retrieved = [
        {"doc_id": "d1", "doc_title": "长文档1", "text": "甲" * 1200},
        {"doc_id": "d2", "doc_title": "长文档2", "text": "乙" * 1200},
    ]
    fit: dict = {}
    msgs = llm._messages("请总结这些文档。", retrieved, fit)
    assert fit.get("token_trimmed") is True
    budget = fit["context_token_budget"]
    assert estimate_tokens([m["content"] for m in msgs]) <= budget
    assert "【用户问题】" in msgs[1]["content"]
    assert "请总结这些文档。" in msgs[1]["content"]