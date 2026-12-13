"""提示词模板的读写接口：列表、单个、历史、发布新版本、回滚。

## 为什么 key 走 `{key:path}`

模板 key 形如 `qa.answer.system`，带点号。普通路径参数在部分反向代理与静态资源
中间件上会被当成文件名处理（`main.py` 里有静态挂载），显式声明 `:path` 转换器
可以避免这一层不确定性。

## 权限

全部 admin。提示词正文直接影响模型行为，属于平台运营的配置面，不是业务用户能改的东西。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from webapp import prompts
from webapp.deps import require_admin

router = APIRouter(prefix="/api/prompts", tags=["prompts"])


class PromptPublish(BaseModel):
    body: str
    note: str = ""


@router.get("")
def list_prompts(_: dict = Depends(require_admin)):
    """每个 key 一行：是否已落库、版本总数、最新版本、当前是否有 active。"""
    items = prompts.list_all()
    return {"count": len(items), "items": items}


@router.get("/{key:path}/history")
def prompt_history(key: str, _: dict = Depends(require_admin)):
    if key not in prompts.DEFAULT_PROMPTS:
        raise HTTPException(status_code=404, detail=f"未知提示词 key: {key}")
    return {"key": key, "versions": prompts.history(key)}


@router.post("/{key:path}/rollback/{version}")
def rollback_prompt(key: str, version: int, user: dict = Depends(require_admin)):
    """把指定历史版本重新设为 active。

    **必须注册在 `POST /{key:path}` 之前**：那个路径参数是 `:path`（贪婪），
    注册顺序一反过来，`/xx/rollback/1` 会被整个当成 key 吃掉。
    """
    try:
        return prompts.rollback(key, version, by=user["username"])
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/{key:path}")
def get_prompt(key: str, _: dict = Depends(require_admin)):
    """当前生效的正文（库优先，库缺失回落代码常量）。"""
    if key not in prompts.DEFAULT_PROMPTS:
        raise HTTPException(status_code=404, detail=f"未知提示词 key: {key}")
    return {
        "key": key,
        "note": prompts.NOTES.get(key, ""),
        "body": prompts.text(key, fresh=True),
        "default_body": prompts.DEFAULT_PROMPTS[key],
    }


@router.post("/{key:path}")
def publish_prompt(key: str, payload: PromptPublish, user: dict = Depends(require_admin)):
    """发布新版本：自动 version+1 并置为 active，旧版本保留可回滚。"""
    try:
        return prompts.publish(key, payload.body, note=payload.note, by=user["username"])
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
