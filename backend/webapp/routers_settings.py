"""模型设置路由（admin）：LLM / Embedding / Rerank 提供者切换与连接测试。

设计要点：
- 配置落 SQLite（app_settings），切换即时生效、无需重启；
- 仅白名单键与枚举值；未知键 400；
- 连接测试返回 {ok, message, detail}，失败也返回 200，便于前端展示原因而不报错。
"""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from webapp import db, providers, settings
from webapp.deps import require_admin

router = APIRouter(prefix="/api", tags=["settings"])


class SettingsUpdate(BaseModel):
    patch: dict


class ProviderTest(BaseModel):
    target: str  # llm | embedding | rerank


def _effective(cfg: dict) -> dict:
    prof = settings.effective_profile(cfg)
    return {
        "llm_provider": cfg["llm_provider"],
        "llm": providers.get_model_label(cfg),
        "thinking": providers.get_thinking_mode(cfg),
        "embedding": settings.effective_embedding(cfg)["name"],
        "rerank": ("off" if prof["rerank_provider"] == "off"
                   else "LLM-as-reranker" if prof["rerank_provider"] == "llm"
                   else cfg["external_rerank_model"]),
        # 档案快照：设置页要把「这套模型用哪套参数」摊开给老板看
        "profile": prof,
    }


@router.get("/settings/schema")
def get_settings_schema(_: dict = Depends(require_admin)):
    """配置项清单：键、默认值、分组、类型、枚举/区间/长度上限、一句话说明。

    与 `GET /settings` 分开：那条返回的是**当前生效值**（还要探本地模型与网关），
    慢且依赖外部；这条是纯静态元数据，管理页开屏就能拿，不碰任何探活。
    """
    items = settings.schema()
    return {"count": len(items), "items": items}


@router.get("/settings/profiles")
def get_profiles(_: dict = Depends(require_admin)):
    """检索策略档案全表 + 当前生效项。

    单独一条接口而不是塞进 /settings：档案是静态常量（四个档位、各自参数与版本），
    设置页与文档页都要读，不该因为探活 LM Studio 慢而拿不到。
    """
    cfg = settings.get_all()
    cur = settings.profile_key(cfg)
    items = []
    for key, p in settings.RETRIEVAL_PROFILES.items():
        items.append({
            "key": key,
            "label": p["label"],
            "params_version": p["params_version"],
            "top_k": p["top_k"],
            "rerank_depth": p["rerank_depth"],
            "ctx_total_chars": p["ctx_total_chars"],
            "ctx_item_chars": p["ctx_item_chars"],
            "max_tokens": p["max_tokens"],
            "temperature": p.get("temperature", 0.3),
            "rewrite": p["rewrite"],
            "graph_hops": p["graph_hops"],
            "prompt_key": p["prompt_key"],
            "prompt_version": settings._prompt_version(p["prompt_key"]),
            "why": p["why"],
            "active": key == cur,
        })
    return {
        "params_version": settings.PARAMS_VERSION,
        "forced": cfg.get("retrieval_profile", "auto"),
        "active": cur,
        "effective": settings.effective_profile(cfg),
        "items": items,
        "rerank_rule": "rerank_provider=llm 且当前为本地模型时，强制回落 external（硅基流动）",
    }


@router.get("/settings")
def get_settings(_: dict = Depends(require_admin)):
    cfg = settings.get_all()
    local_models: list[str] = []
    local_ok = False
    try:
        local_models = providers.probe_models(cfg["local_llm_base_url"])
        local_ok = True
    except Exception:
        pass
    # DeepSeek 官方：只回「是否配了密钥」+ 当前端点与模型，不下发密钥本身。
    return {
        "config": cfg,
        "effective": _effective(cfg),
        "local": {"reachable": local_ok, "models": local_models},
        "deepseek": {
            "configured": bool(os.environ.get("DEEPSEEK_API_KEY")),
            "base_url": cfg["deepseek_base_url"],
            "model": cfg["deepseek_model"],
        },
        # 外部嵌入与重排共用硅基流动同一把 key；这里只回「是否已配置」，不下发密钥。
        # 注意不能看 effective_embedding：切到本地 bge 后它的 api_key 恒为空，
        # 会把「硅基流动密钥已配」误报成未配置。
        "external_embedding": {
            "configured": bool(os.environ.get("WEBAPP_EMBEDDING_API_KEY")
                               or os.environ.get("RERANK_API_KEY")),
            "base_url": cfg["external_embedding_base_url"],
            "model": cfg["external_embedding_model"],
        },
    }


@router.put("/settings")
def update_settings(body: SettingsUpdate, user: dict = Depends(require_admin)):
    try:
        cfg = settings.set_many(body.patch)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.log_action(user["username"], user["role"], "settings", "update",
                  ", ".join(f"{k}={v}" for k, v in body.patch.items()))
    return {"config": cfg, "effective": _effective(cfg)}


@router.post("/settings/test")
def test_provider(body: ProviderTest, _: dict = Depends(require_admin)):
    cfg = settings.get_all()
    t = body.target
    low = settings.thinking_disabled(cfg)
    try:
        if t == "llm":
            if cfg["llm_provider"] == "local":
                prof = settings.effective_profile(cfg)
                r = providers.test_llm(cfg["local_llm_base_url"], cfg["local_llm_model"],
                                       thinking_disabled=low,
                                       reasoning_effort=prof.get("reasoning_effort"))
                # 本地模型常只吐 thinking：把「正文是否为空」透出来，避免测试通过但问答空白
                note = "（只出了推理过程，正文为空）" if r.get("reasoning_only") else ""
                return {"ok": True,
                        "message": (f"本地 LLM 可用（{r['latency_ms']} ms，"
                                    f"reasoning_effort={prof.get('reasoning_effort') or '未设置'}）{note}"),
                        "detail": r}
            if cfg["llm_provider"] == "deepseek":
                key = os.environ.get("DEEPSEEK_API_KEY", "")
                if not key:
                    return {"ok": False,
                            "message": "DeepSeek 官方渠道已选中，但 .env 里 DEEPSEEK_API_KEY 为空（当前请求会降级为离线占位）",
                            "detail": {"api_key_configured": False}}
                r = providers.test_llm(
                    providers.DEEPSEEK_OFFICIAL_BASE_URL,
                    providers.DEEPSEEK_FLASH_MODEL,
                    key,
                    thinking_disabled=True,
                    send_thinking=True,
                )
                note = "（该模型只返回推理过程，正文为空）" if r.get("reasoning_only") else ""
                return {"ok": True,
                        "message": (f"DeepSeek 官方可用（{r['latency_ms']} ms，模型 {providers.DEEPSEEK_FLASH_MODEL}"
                                    f"，{r.get('low_thinking_evidence', '')}）{note}"),
                        "detail": r}
            return {"ok": True, "message": "当前为离线占位，无需连接"}
        if t == "embedding":
            eff = settings.effective_embedding(cfg)
            if eff["kind"] == "offline":
                return {"ok": True, "message": "当前为离线词法检索，无需连接"}
            r = providers.test_embedding(eff["base_url"], eff["model"], eff["api_key"])
            label = "硅基流动 BAAI/bge-m3 嵌入" if eff["kind"] == "external" else "本地嵌入"
            return {"ok": True,
                    "message": f"{label}可用，维度 {r['dim']}，{r['latency_ms']} ms",
                    "detail": r}
        if t == "rerank":
            rp = cfg["rerank_provider"]
            docs = ["长按复位键进入配网模式", "账号绑定流程"]
            if rp == "llm":
                scores = providers.rerank_with_llm("配网", docs, providers.get_llm(cfg))
                if scores is None:
                    return {"ok": False,
                            "message": "LLM 重排不可用（当前 LLM 为离线占位，或输出无法解析）"}
                return {"ok": True, "message": "LLM-as-reranker 可用", "detail": {"scores": scores}}
            if rp == "external":
                scores = providers.rerank(
                    cfg["external_rerank_base_url"], cfg["external_rerank_model"],
                    "配网", docs, os.environ.get("RERANK_API_KEY", ""),
                )
                if scores is None:
                    return {"ok": False,
                            "message": "外部 rerank 不可用：检查 Base URL / 模型名 / RERANK_API_KEY"}
                return {"ok": True, "message": "外部 rerank 可用", "detail": {"scores": scores}}
            return {"ok": True, "message": "rerank 已关闭"}
        raise HTTPException(status_code=400, detail=f"未知测试目标: {t}")
    except HTTPException:
        raise
    except Exception as e:
        return {"ok": False, "message": f"连接失败：{type(e).__name__}: {str(e)[:160]}"}
