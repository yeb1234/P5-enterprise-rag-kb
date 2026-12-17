"""运行时配置：LLM / Embedding / Rerank 提供者选择与本地端点。

设计取舍：
- 生产对应配置中心 / 环境注入；本项目落 PostgreSQL 的 `app_settings`，**切换即时生效、无需重启**。
- .env 只作为「首次默认值」来源；之后以库表为准，可在「模型设置」页改。
- 只允许白名单键与枚举值，避免任意键污染；未知键直接拒绝。
"""
from __future__ import annotations

import os
import time

from webapp import db
from webapp.envfile import load_env

load_env()

DEEPSEEK_FLASH_MODEL = "deepseek-flash"

#: 本地 LLM 的默认模型：LM Studio 里加载的 Qwen4-35B-A3B（MoE，激活参数约 3B）。
#: 它不是"小模型"——总参 35B、单次激活 3B，本机实测 ~8 tok/s，所以参数要单独收敛（见 RETRIEVAL_PROFILES）。
LOCAL_LLM_DEFAULT_MODEL = os.environ.get("LOCAL_LLM_MODEL", "unsloth/qwen4-35b-a3b")

DEFAULTS: dict[str, str] = {
    # LLM：deepseek（官方 API）| local（内网 LM Studio）| offline（离线占位，无密钥时的兜底）
    # 只保留这两条真实渠道 + 一个降级档：代理类网关（sensenova / discovery）已下线。
    "llm_provider": os.environ.get("WEBAPP_LLM_PROVIDER", "deepseek"),
    "deepseek_base_url": os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    "deepseek_model": DEEPSEEK_FLASH_MODEL,
    "local_llm_base_url": os.environ.get("LOCAL_LLM_BASE_URL", "http://127.0.0.1:1234/v1"),
    "local_llm_model": LOCAL_LLM_DEFAULT_MODEL,
    # 强制指定检索策略档案；auto = 按当前 LLM 自动选（云端 Flash / 本地 A3B / 其它本地 / 离线）
    "retrieval_profile": os.environ.get("WEBAPP_RETRIEVAL_PROFILE", "auto"),
    # 推理强度：DeepSeek 官方 chat 档不吐 reasoning；换成会吐的模型时可开低思考。
    "llm_thinking": os.environ.get("WEBAPP_LLM_THINKING", "disabled"),
    # Embedding：offline（词法）| local（LM Studio Bge M3）| external（硅基流动 BAAI/bge-m3 等 OpenAI 兼容）
    "embedding_provider": os.environ.get("WEBAPP_EMBEDDING_PROVIDER", "local"),
    "local_embedding_base_url": os.environ.get("LOCAL_EMBED_BASE_URL", "http://127.0.0.1:1234/v1"),
    "local_embedding_model": os.environ.get("LOCAL_EMBED_MODEL", "text-embedding-bge-m3"),
    "external_embedding_base_url": os.environ.get("EXTERNAL_EMBED_BASE_URL", "https://api.siliconflow.cn/v1"),
    "external_embedding_model": os.environ.get("EXTERNAL_EMBED_MODEL", "BAAI/bge-m3"),
    # Rerank：off | llm（用当前 LLM 打分重排）| external（Cohere 风格 /rerank，如硅基流动/TEI）
    # 注：LM Studio 不暴露 /v1/rerank，故没有 "local" 这一档。
    "rerank_provider": os.environ.get("WEBAPP_RERANK_PROVIDER", "off"),
    "external_rerank_base_url": os.environ.get("EXTERNAL_RERANK_BASE_URL",
                                               "https://api.siliconflow.cn/v1"),
    "external_rerank_model": os.environ.get("EXTERNAL_RERANK_MODEL",
                                            "BAAI/bge-reranker-v2-m3"),
    # ---- 检索路由开关：同一个问题三路取证，每一路一个开关，按需组合 ----
    #   vector 向量检索：从原文里找证据（合同、手册的原始段落）
    #   graph  图谱检索：沿关系找线索，尤其是跨分块的多跳关系；依赖 Neo4j
    #   wiki   LLM Wiki：读整理好的业务知识（概念 / 流程 / 规则）；另有过门禁
    # 默认只开向量，与引入三路之前的行为逐字一致；另两路的依赖不会自己就绪，所以默认关。
    "rag_route_vector": os.environ.get("WEBAPP_RAG_ROUTE_VECTOR", "on"),
    "rag_route_graph": os.environ.get("WEBAPP_RAG_ROUTE_GRAPH", "off"),
    "rag_route_wiki": os.environ.get("WEBAPP_RAG_ROUTE_WIKI", "off"),
    # 图谱：多跳上限（跳数 = 从命中实体走到分块经过的边数）。
    "rag_graph_hops": os.environ.get("WEBAPP_RAG_GRAPH_HOPS", "2"),
    # 图谱查询怎么来：template 手写 Cypher 模板（确定、零模型调用）| llm 自己写的 Text2Cypher
    "rag_graph_cypher": os.environ.get("WEBAPP_RAG_GRAPH_CYPHER", "template"),
    # 建图时怎么抽实体：offline 词法共现（术语 + 共现边）| llm 带类型的语义关系（每批一次模型调用）
    "rag_graph_extractor": os.environ.get("WEBAPP_RAG_GRAPH_EXTRACTOR", "offline"),
    # 建图时交给模型的分块上限：0 = 不限（全量），默认 80 控制演示成本。
    "rag_graph_cap": os.environ.get("WEBAPP_RAG_GRAPH_CAP", "80"),
    # LLM Wiki 的门禁参数。业务场景为空 = 场景未确定 = Wiki 不启动。
    "wiki_scenario": os.environ.get("WEBAPP_WIKI_SCENARIO", ""),
    "wiki_stale_ratio_max": os.environ.get("WEBAPP_WIKI_STALE_RATIO_MAX", "0.1"),
    # 代码执行沙盒。默认关：不默认给 Agent 任意代码执行能力，
    # 要开得显式把 sandbox_enabled 设成 on，并把 sandbox_url 指向隔离服务。
    "sandbox_enabled": os.environ.get("WEBAPP_SANDBOX_ENABLED", "off"),
    "sandbox_url": os.environ.get("WEBAPP_SANDBOX_URL", "http://kb-sandbox:8899"),
    "sandbox_timeout_s": os.environ.get("WEBAPP_SANDBOX_TIMEOUT_S", "10"),
}

ALLOWED = set(DEFAULTS)
ENUMS: dict[str, set[str]] = {
    "llm_provider": {"offline", "deepseek", "local"},
    "retrieval_profile": {"auto", "cloud-flash", "local-a3b", "local-a3b-strata",
                          "local-generic", "offline"},
    "embedding_provider": {"offline", "local", "external"},
    "rerank_provider": {"off", "llm", "external"},
    "llm_thinking": {"disabled", "enabled"},
    "rag_route_vector": {"off", "on"},
    "rag_route_graph": {"off", "on"},
    "rag_route_wiki": {"off", "on"},
    "rag_graph_hops": {"1", "2", "3"},
    "rag_graph_cypher": {"template", "llm"},
    "rag_graph_extractor": {"offline", "llm"},
    "sandbox_enabled": {"off", "on"},
}
# 数值型配置的合法区间：(下界, 上界)，闭区间。
RANGES: dict[str, tuple[float, float]] = {
    "wiki_stale_ratio_max": (0.0, 1.0),
    "rag_graph_cap": (0, 1000),
    "sandbox_timeout_s": (1, 30),
}
# 自由文本配置的最大长度：这些值会进提示词、进页面，不能无限长。
TEXT_MAX: dict[str, int] = {
    "wiki_scenario": 60,
}

# 三路顺序固定：向量 → 图谱 → Wiki。开关键只在这里映射一次。
ROUTE_KEYS: dict[str, str] = {
    "vector": "rag_route_vector", "graph": "rag_route_graph", "wiki": "rag_route_wiki",
}

# 配置项的分组与一句话说明：`GET /api/settings/schema` 与管理页据此渲染。
# 只放展示用的元数据，**不参与校验**——校验仍由 ENUMS / RANGES / TEXT_MAX 负责，
# 避免同一件事有两个事实源。
META: dict[str, dict] = {
    # ---- 模型 ----
    "llm_provider": {"group": "模型", "type": "enum",
                     "desc": "LLM 渠道：deepseek 官方 API / local 内网 LM Studio / offline 离线占位（无密钥时自动降级到这里）"},
    "deepseek_base_url": {"group": "模型", "type": "text",
                          "desc": "DeepSeek 官方端点（OpenAI 兼容），默认 https://api.deepseek.com。密钥走环境变量 DEEPSEEK_API_KEY，不落库"},
    "deepseek_model": {"group": "模型", "type": "text",
                       "desc": "固定 deepseek-flash（V4.1-Flash，最便宜档）；禁止切 Pro / 其它模型"},
    "local_llm_base_url": {"group": "模型", "type": "text",
                           "desc": "内网 LLM 端点（LM Studio 的 OpenAI 兼容接口）。容器内写 127.0.0.1 会自动改走 host.docker.internal"},
    "local_llm_model": {"group": "模型", "type": "text",
                        "desc": "内网 LLM 模型名，默认 unsloth/qwen4-35b-a3b（与 LM Studio 的 Loaded Models 一致）"},
    "retrieval_profile": {"group": "模型", "type": "enum",
                          "desc": "检索策略档案：auto 按当前 LLM 自动选（推荐）；也可强制 cloud-flash / local-a3b / local-a3b-strata / local-generic / offline"},
    "llm_thinking": {"group": "模型", "type": "enum",
                     "desc": "推理强度：disabled 关闭思考（默认，检索问答要低延迟）/ enabled 打开"},
    # ---- 嵌入 ----
    "embedding_provider": {"group": "嵌入", "type": "enum",
                           "desc": "向量化提供者：offline 词法 / local 本地 / external 硅基流动等 OpenAI 兼容"},
    "local_embedding_base_url": {"group": "嵌入", "type": "text", "desc": "本地嵌入端点"},
    "local_embedding_model": {"group": "嵌入", "type": "text", "desc": "本地嵌入模型名"},
    "external_embedding_base_url": {"group": "嵌入", "type": "text", "desc": "外部嵌入端点"},
    "external_embedding_model": {"group": "嵌入", "type": "text", "desc": "外部嵌入模型名（如 BAAI/bge-m3）"},
    # ---- 重排 ----
    "rerank_provider": {"group": "重排", "type": "enum",
                        "desc": "重排提供者：off 关 / llm 用当前模型打分 / external Cohere 风格 /rerank"},
    "external_rerank_base_url": {"group": "重排", "type": "text", "desc": "外部重排端点"},
    "external_rerank_model": {"group": "重排", "type": "text", "desc": "外部重排模型名"},
    # ---- 检索路由 ----
    "rag_route_vector": {"group": "检索路由", "type": "enum", "desc": "向量检索开关：从原文找证据"},
    "rag_route_graph": {"group": "检索路由", "type": "enum", "desc": "图谱检索开关：沿关系多跳，依赖 Neo4j"},
    "rag_route_wiki": {"group": "检索路由", "type": "enum", "desc": "LLM Wiki 开关：读整理好的业务知识，另有过门禁"},
    # ---- 图谱 ----
    "rag_graph_hops": {"group": "图谱", "type": "enum", "desc": "多跳上限：从命中实体走到分块经过的边数（1/2/3）"},
    "rag_graph_cypher": {"group": "图谱", "type": "enum",
                         "desc": "查询怎么来：template 手写模板（确定、零模型调用）/ llm 模型写 Text2Cypher"},
    "rag_graph_extractor": {"group": "图谱", "type": "enum",
                            "desc": "建图怎么抽实体：offline 词法共现（零成本）/ llm 带类型语义关系（每批一次模型调用）"},
    "rag_graph_cap": {"group": "图谱", "type": "int",
                      "desc": "建图时交给模型的分块上限：默认 80 控成本，0 = 不限（全量）"},
    # ---- LLM Wiki ----
    "wiki_scenario": {"group": "Wiki", "type": "text",
                      "desc": "业务场景。**同时是硬过滤条件**：换语料必须同时换场景，否则会建出正确但无关的页面。空 = 未确定 = Wiki 不启动"},
    "wiki_stale_ratio_max": {"group": "Wiki", "type": "float",
                             "desc": "门禁阈值：过期分块占比超过这个值就拦下 Wiki 检索"},
    # ---- 沙盒 ----
    "sandbox_enabled": {"group": "沙盒", "type": "enum",
                        "desc": "代码执行沙盒开关：off 默认关闭 / on 启用 python_interpreter（需 sandbox 服务在线）"},
    "sandbox_url": {"group": "沙盒", "type": "text",
                    "desc": "沙盒服务地址。该服务是唯一挂 docker socket 的组件，webapp 只通过 HTTP 调它"},
    "sandbox_timeout_s": {"group": "沙盒", "type": "int",
                          "desc": "单次代码执行硬超时（秒），超时由宿主侧强杀容器。范围 1–30"},
}


def schema() -> list[dict]:
    """所有配置项的结构化清单，按分组排序；供管理页与 `/api/settings/schema` 使用。"""
    order = ["模型", "嵌入", "重排", "检索路由", "图谱", "Wiki", "其他"]
    out: list[dict] = []
    for key, default in DEFAULTS.items():
        m = META.get(key, {})
        group = m.get("group", "其他")
        item = {
            "key": key,
            "default": default,
            "group": group,
            "type": m.get("type", "text"),
            "desc": m.get("desc", ""),
        }
        if key in ENUMS:
            item["enum"] = sorted(ENUMS[key])
        if key in RANGES:
            item["range"] = list(RANGES[key])
        if key in TEXT_MAX:
            item["text_max"] = TEXT_MAX[key]
        out.append(item)
    out.sort(key=lambda x: (order.index(x["group"]) if x["group"] in order else 99, x["key"]))
    return out


def routes_on(cfg: dict | None = None) -> list[str]:
    """当前开了哪几路（按固定顺序）。检索主链路与状态接口都从这里取，不各读各的。"""
    cfg = cfg or get_all()
    return [route for route, key in ROUTE_KEYS.items() if cfg.get(key, "off") == "on"]


def thinking_disabled(cfg: dict | None = None) -> bool:
    """「低思考 / 快速档」的唯一事实源：是否要在请求体注入关闭思考的字段。

    放在配置层而不是 provider 里，是为了让流式、非流式、连接测试三条路径
    共用同一个判定，避免某条链路忘了关闭思考而拖慢演示。
    """
    cfg = cfg or get_all()
    return cfg.get("llm_thinking", "disabled") == "disabled"


# --------------------------------------------------------------------------
# 检索策略档案：同一个知识库，不同 LLM 不能共用一套检索参数
# --------------------------------------------------------------------------
# 为什么必须分档：
#   DeepSeek V4.1-Flash 便宜且快，可以给满上下文、允许问句改写、重排 20 条候选；
#   Qwen4-35B-A3B 是 MoE（总参 35B / 激活 3B），本机实测生成约 8 tok/s，
#   且默认会先吐 reasoning——同一套参数会让它把 30 秒花在思考上。
#   所以本地档要：候选更少、上下文更短、不跑改写、强制 reasoning_effort=none。
#
# 版本号是硬约束：**改任何一个数字都要同时改 params_version**，
# 问答 meta、设置页、评测报告都引用它，方便事后对齐「那次回答到底用的哪套参数」。
PARAMS_VERSION = "rp-2026.12.13"

RETRIEVAL_PROFILES: dict[str, dict] = {
    "cloud-flash": {
        "id": "cloud-flash",
        "label": "DeepSeek V4.1-Flash · 云端",
        "params_version": "rp-cloud-flash@2026.12.13",
        "top_k": 5, "rerank_depth": 20,
        "ctx_total_chars": 3000, "ctx_item_chars": 1200,
        "max_tokens": 1200, "temperature": 0.3, "rewrite": "on", "graph_hops": 2,
        "prompt_key": "qa.answer.system",
        "reasoning_effort": None,
        "why": "云端强模型：上下文给满 3k 字符、允许问句改写、重排看 20 条候选",
    },
    "local-a3b": {
        "id": "local-a3b",
        "label": "Qwen4-35B-A3B · 本地 LM Studio",
        "params_version": "rp-local-a3b@2026.12.13c",
        "top_k": 3, "rerank_depth": 12,
        # 1800/800：分块文本 700–780 字符（激光 6mm 参数在 600 之后），
        # 600 会截掉答案，2026-12-13 评测里 q09 就是这么错的。
        "ctx_total_chars": 1800, "ctx_item_chars": 800,
        "max_tokens": 300, "temperature": 0.0, "rewrite": "off", "graph_hops": 1,
        "prompt_key": "qa.answer.system.compact",
        # LM Studio / llama.cpp 认这个字段：none = 不产生 reasoning。
        # 实测 thinking.type=disabled、chat_template_kwargs.enable_thinking=false、
        # 以及提示词里写 /no_think 对 Qwen4-A3B 全部无效，只有它管用。
        "reasoning_effort": "none",
        "why": "激活 3B、实测 6–9 tok/s：候选 3 条、上下文 1.8k 字符（单项 800，覆盖 700+ 字的分块）、回答封顶 300 token；温度 0 求稳",
    },
    "local-a3b-strata": {
        # 同一个模型，换 Strata 桌面端引擎（OpenAI 兼容 /v1，q4_lite + int8 KV）。
        # 2026-12-15 实测：解码 15–30 tok/s（LM Studio 约 8.6），但 prefill 慢，
        # 首字时间几乎完全由「送进去多少字符」决定；所以数值与 local-a3b 一致，
        # 只把版本号绑到引擎上，让问答 meta 能区分「这套数是在哪个引擎上验过的」。
        "id": "local-a3b-strata",
        "label": "Qwen4-35B-A3B · Strata 桌面端",
        "params_version": "rp-local-a3b-strata@2026.12.15",
        "top_k": 3, "rerank_depth": 12,
        "ctx_total_chars": 1800, "ctx_item_chars": 800,
        "max_tokens": 300, "temperature": 0.0, "rewrite": "off", "graph_hops": 1,
        "prompt_key": "qa.answer.system.compact",
        # Strata 同样认 reasoning_effort=none（实测 reasoning_tokens=0）；
        # 不传的话思考会把 300 的预算吃光、正文为空。
        "reasoning_effort": "none",
        "why": "Strata 引擎解码快、prefill 慢：维持 3 条候选 / 1800·800 字符 / 300 token；"
               "2026-12-15 网格与 2026-12-17 RX 7800 XT 六档复测均无一提质："
               "1200·600 丢激光参数题（q09），top_k=4 质量不变但首字约 +26%、prompt +35%，"
               "400 token 无收益（completion 峰值 150）",
    },
    "local-generic": {
        "id": "local-generic",
        "label": "其它本地模型",
        "params_version": "rp-local-generic@2026.12.13",
        "top_k": 5, "rerank_depth": 12,
        "ctx_total_chars": 2000, "ctx_item_chars": 900,
        "max_tokens": 900, "temperature": 0.1, "rewrite": "off", "graph_hops": 1,
        "prompt_key": "qa.answer.system.compact",
        # 只有 A3B 实测必须用 reasoning_effort；其它本地模型仍走 thinking 字段，
        # 避免给不认识该字段的 OpenAI 兼容服务发未知参数。
        "reasoning_effort": None,
        "why": "未识别的本地模型：取两档之间的保守参数，先保证不超时",
    },
    "offline": {
        "id": "offline",
        "label": "离线占位",
        "params_version": "rp-offline@2026.12.13",
        "top_k": 3, "rerank_depth": 3,
        "ctx_total_chars": 1200, "ctx_item_chars": 600,
        "max_tokens": 400, "temperature": 0.0, "rewrite": "off", "graph_hops": 1,
        "prompt_key": "qa.answer.system.compact",
        "reasoning_effort": None,
        "why": "无模型可用：只取前 3 条做拼接，不调任何外部服务",
    },
}


def profile_key(cfg: dict | None = None) -> str:
    """当前该用哪套检索档案。auto 时按 LLM 渠道 + 模型名推断。"""
    cfg = cfg or get_all()
    forced = (cfg.get("retrieval_profile") or "auto").strip()
    if forced in RETRIEVAL_PROFILES and forced != "auto":
        return forced
    kind = cfg.get("llm_provider", "offline")
    if kind == "deepseek":
        return "cloud-flash"
    if kind == "local":
        model = (cfg.get("local_llm_model") or "").lower()
        # Strata 桌面端加载的是 compact 权重：同一模型、另一套引擎，
        # 用独立档案把「这套参数在哪个引擎上验过」记进版本号。
        if "compact" in model or "strata" in model:
            return "local-a3b-strata"
        # A3B 是本项目唯一为「本地」调过参的模型；其它本地模型走保守档，不硬套。
        return "local-a3b" if ("qwen4" in model or "a3b" in model) else "local-generic"
    return "offline"


def _prompt_version(key: str) -> int | None:
    """提示词 key 当前生效的版本号；库还没建时返回 None，不阻断问答。"""
    try:
        from webapp import prompts
        return prompts.active_version(key)
    except Exception:
        return None


def effective_profile(cfg: dict | None = None) -> dict:
    """当前生效档案的完整快照：参数 + 版本 + 提示词版本 + 重排归属。

    这是问答链路里「这次到底用了哪套参数」的唯一出口：rag.retrieve 取 top_k / rerank_depth，
    provider 取上下文预算与 max_tokens，SSE meta 与设置页原样带出去。
    """
    cfg = cfg or get_all()
    key = profile_key(cfg)
    p = dict(RETRIEVAL_PROFILES[key])
    p["key"] = key  # 常量表里叫 id，对外统一用 key，省得调用方两套名字
    p["llm_provider"] = cfg.get("llm_provider", "offline")
    p["llm_model"] = (
        cfg.get("deepseek_model") if cfg.get("llm_provider") == "deepseek"
        else cfg.get("local_llm_model", "")
    )
    p["prompt_version"] = _prompt_version(p["prompt_key"])
    p["global_params_version"] = PARAMS_VERSION
    # 重排归属：本地模型不做 LLM-as-reranker（8 tok/s 会被重排吃光），一律回落到硅基流动。
    rerank = cfg.get("rerank_provider", "off")
    p["rerank_forced"] = False
    if cfg.get("llm_provider") == "local" and rerank == "llm":
        rerank = "external"
        p["rerank_forced"] = True
    p["rerank_provider"] = rerank
    p["rerank_model"] = (cfg.get("external_rerank_model", "")
                         if rerank == "external" else ("LLM-as-reranker" if rerank == "llm" else "off"))
    return p


def resolve_base_url(url: str) -> str:
    """把 loopback 端点换成容器可达地址。

    同一份配置要在两种运行方式下都成立：本机直接跑 uvicorn 时 127.0.0.1 就是宿主机；
    跑在容器里时 127.0.0.1 是容器自己，LM Studio 在宿主机上，必须走 host.docker.internal。
    只在检测到容器环境时改写，本机运行完全不变。
    """
    if not url:
        return url
    try:
        in_container = os.path.exists("/.dockerenv")
    except Exception:
        in_container = False
    if in_container and ("://127.0.0.1" in url or "://localhost" in url):
        return (url.replace("://127.0.0.1", "://host.docker.internal")
                   .replace("://localhost", "://host.docker.internal"))
    return url


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def get_all() -> dict[str, str]:
    out = dict(DEFAULTS)
    conn = db.get_conn()
    try:
        for r in conn.execute("SELECT key, value FROM app_settings"):
            if r["key"] in ALLOWED:
                out[r["key"]] = r["value"]
    except Exception:
        # 表尚未初始化（独立脚本 / 首次启动前）：回落到默认值。
        # 这里刻意捕获宽泛异常而不是 sqlite3.OperationalError——换库后错误类型变了，
        # 但「读不到配置就用默认值」的意图不变；真正的连接错误会在别处先炸。
        pass
    finally:
        conn.close()
    return out


def get(key: str) -> str:
    return get_all().get(key, DEFAULTS.get(key, ""))


def effective_embedding(cfg: dict | None = None) -> dict:
    """当前生效的 embedding 配置，作为「端点 / 模型 / 缓存命名空间」的唯一事实源。

    为什么要有这个函数：向量按 (chunk_id, model) 缓存在 chunk_embeddings 表，
    如果切换模型后仍沿用同一个 model 字符串，就会复用旧模型的向量——维度不一致时
    _cosine 会静默返回 0，检索看似正常实则全错。因此 cache_key 必须带上
    provider + 模型名，让「本地 Bge M3」与「硅基流动 BAAI/bge-m3」的缓存天然隔离。
    """
    cfg = cfg or get_all()
    kind = cfg.get("embedding_provider", "offline")
    if kind == "external":
        base = cfg.get("external_embedding_base_url", "")
        model = cfg.get("external_embedding_model", "")
        # 硅基流动的嵌入与重排是同一账号同一把 key；允许用 WEBAPP_EMBEDDING_API_KEY 单独指定。
        # 注意：不能叫 EMBEDDING_API_KEY —— 那是 backend/ 骨架的同名配置，命名空间要隔离。
        api_key = (os.environ.get("WEBAPP_EMBEDDING_API_KEY")
                   or os.environ.get("RERANK_API_KEY", ""))
        return {
            "kind": "external", "base_url": base, "model": model, "api_key": api_key,
            "name": f"external:{model}", "cache_key": f"external:{model}",
        }
    if kind == "local":
        base = cfg.get("local_embedding_base_url", "")
        model = cfg.get("local_embedding_model", "")
        return {
            "kind": "local", "base_url": base, "model": model, "api_key": "",
            "name": f"local:{model}", "cache_key": f"local:{model}",
        }
    return {
        "kind": "offline", "base_url": "", "model": "", "api_key": "",
        "name": "offline-lexical", "cache_key": "offline-lexical",
    }


def set_many(patch: dict) -> dict[str, str]:
    now = _now()
    conn = db.get_conn()
    try:
        for k, v in patch.items():
            if k not in ALLOWED:
                raise ValueError(f"未知配置项: {k}")
            sv = str(v)
            if k == "deepseek_model" and sv.strip() != DEEPSEEK_FLASH_MODEL:
                raise ValueError(f"deepseek_model 固定为 {DEEPSEEK_FLASH_MODEL}，禁止切 Pro / 其它模型")
            if k in ENUMS and sv not in ENUMS[k]:
                raise ValueError(f"{k} 取值非法: {sv}")
            if k in RANGES:
                try:
                    num = float(sv)
                except ValueError:
                    raise ValueError(f"{k} 必须是数字: {sv!r}") from None
                lo, hi = RANGES[k]
                if not lo <= num <= hi:
                    raise ValueError(f"{k} 超出范围 [{lo}, {hi}]: {sv}")
            if k in TEXT_MAX:
                if len(sv) > TEXT_MAX[k]:
                    raise ValueError(f"{k} 超过最大长度 {TEXT_MAX[k]}")
                sv = sv.strip()
            conn.execute(
                "INSERT INTO app_settings(key, value, updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (k, sv, now),
            )
        conn.commit()
    finally:
        conn.close()
    return get_all()
