# LLM 渠道：DeepSeek 官方 Flash 固定档

> 一句话：项目问答、后端骨架、解析视觉三条链路统一走 **DeepSeek 官方 API**，
> 模型固定为 `deepseek-flash`（V4.1-Flash，最便宜档），并强制 `thinking=disabled`。
> 不存在切 Pro、切其它模型或自动换模型的运行路径。

## 一、固定口径

| 项 | 固定值 |
|---|---|
| 端点 | `https://api.deepseek.com` |
| 模型 | `deepseek-flash`（用户口语的 DeepSeek V4.1 Flash） |
| 思考 | `thinking={"type": "disabled"}` |
| 禁止 | `deepseek-v4-pro`、任何第三方网关模型、任何模型级 fallback |

`deepseek-flash` 是官方当前最便宜的 Flash 档，支持图像理解；`deepseek-v4-pro` 是更贵的
纯文本强推理档，本项目不需要，也不允许切过去。

## 二、代码层的硬约束

`backend/webapp/providers.get_llm()` 的 deepseek 分支不再读取可变的模型/档位配置：

- 端点固定 `DEEPSEEK_OFFICIAL_BASE_URL`；
- 模型固定 `DEEPSEEK_FLASH_MODEL = "deepseek-flash"`；
- `thinking_disabled=True`，请求体只带 `{"thinking": {"type": "disabled"}}`；
- 即使数据库或环境变量里出现 `deepseek-v4-pro`，也会被强制改回 `deepseek-flash` 并打 warning。

`backend/webapp/settings.set_many()` 对 `deepseek_model` 做白名单校验：非 `deepseek-flash` 直接
`ValueError`，避免把 Pro 写进 `app_settings`。

`backend/app/integrations/llm.py` 同样固定官方端点、`deepseek-flash` 和
`thinking=disabled`；`LLM_FALLBACK_TO_EXTRACTIVE=false`，无 key 时直接报错，不静默换模型。

解析视觉（`backend/parsing/config.py`、`backend/parsing/images.py`）默认模型也从网关 ID
`deepseek-v4.1-flash-1017` 改为官方 `deepseek-flash`；`PARSING_VISION_*` 三项在 `.env` 中
同时指向官方端点与同一个 key，低思考开关为 `1`。

## 三、思考模式

官方 V4 系列 **默认开启 thinking，且 `reasoning_effort` 默认为 `high`**。关闭写法：

```json
{"thinking": {"type": "disabled"}}
```

三条路径都显式下发：

- 流式问答 `_stream_raw()`；
- 非流式 `complete()`；
- 设置页“测试连接”`test_llm()`（早期这里曾传 `send_thinking=False`，实测会冒出
  `reasoning_tokens=30`，已修正为 `send_thinking=True`）。

本项目不使用 `reasoning_effort` 字段，也不依赖 `reasoning` 布尔参数（实测无效）。
非流式 `complete()` 只返回 `content`，不会把 `reasoning_content` 当答案回给用户。

## 四、配置位置

`.env`（不入库、不下发前端）：

```dotenv
WEBAPP_LLM_PROVIDER=deepseek
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=<your-key>
DEEPSEEK_MODEL=deepseek-flash
WEBAPP_LLM_THINKING=disabled
DEEPSEEK_THINKING=disabled
LLM_FALLBACK_TO_EXTRACTIVE=false
```

`DISCOVERY_*` 是旧脚本兼容变量名，现已全部指向同一个官方端点/模型，不再是第三方网关：

```dotenv
DISCOVERY_BASE_URL=https://api.deepseek.com
DISCOVERY_API_KEY=<same-key>
DISCOVERY_MODEL=deepseek-flash
```

视觉：

```dotenv
PARSING_VISION_BASE_URL=https://api.deepseek.com
PARSING_VISION_API_KEY=<same-key>
PARSING_VISION_MODEL=deepseek-flash
PARSING_VISION_LOW_THINKING=1
```

运行时 `app_settings` 也显式落库：

```sql
llm_provider      = deepseek
deepseek_base_url = https://api.deepseek.com
deepseek_model    = deepseek-flash
llm_thinking      = disabled
```

## 五、验证记录（2026-12-01）

| 项 | 结果 |
|---|---|
| 官方非流式直连 | `200`，`content=你好`，`usage.total_tokens=10`，无 reasoning 字段 |
| 官方流式直连 | `200`，`content_chars=2`，`reasoning_chars=0`，`reasoning_tokens=None` |
| webapp 连接测试 | `ok=true`，`thinking_field_sent=thinking=disabled`，`reasoning_tokens=null`，`content=你好` |
| 运行时标签 | `deepseek:deepseek-flash`，`thinking=低思考 · 快速` |
| 实答流式 | `meta.model=deepseek:deepseek-flash`，`degraded=false`，正文 390 字符，非空 |
| 模型白名单 | `deepseek_model=deepseek-v4-pro` 被 `settings.set_many()` 拒绝 |

说明：无 key 或模型服务异常时，webapp 仍保留“基于检索片段的诚实兜底”（离线拼接），
这是文本兜底，不会调用 Pro 或任何其它模型；backend 在无 key 时直接报错。当前 key 已配置，
正常问答路径不会触发离线兜底。
