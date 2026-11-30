# LLM 渠道收敛到 DeepSeek 官方

> 一句话：问答 LLM 从「两个第三方代理网关」收敛为 **DeepSeek 官方 API + 内网 LM Studio** 两条真实渠道，
> 外加一个无密钥时自动降级的离线占位；设置页下拉只剩这三项。

## 一、为什么收敛

切换前 `llm_provider` 有四档：`sensenova`（代理）、`discovery`（Intern-AI 多模型网关）、`local`（LM Studio）、`offline`。

问题不在「能不能用」，在**依赖形状**：两个代理都要维护各自的 base_url + key + 模型名三件套，
回答质量却取决于代理背后到底是哪个模型——同一句「DeepSeek」可能被路由到不同版本，排查时无法归因。
官方 API 把这一层不确定性去掉了：端点固定、模型 id 固定、计费与限流口径可查。

## 二、能力边界（最容易搞错的一条）

官方当前两个主力模型，**能力不是一个模子刻的**：

| 项目 | `deepseek-flash` | `deepseek-v4-pro` |
|---|---|---|
| 对应版本 | DeepSeek-V4.1-Flash-1017 | DeepSeek-V4-Pro-0813 |
| 上下文 / 输出 | 1M / 384K | 1M / 384K |
| JSON Output / Tool Calls | 支持 | 支持 |
| Responses API / Anthropic API | 支持 | 支持 |
| **图像理解** | **支持** | **不支持** |
| 思考模式 | 默认开启，effort=high | 同 |

**所以「官方没有视觉」是错的**——`deepseek-flash` 接受图片（JPEG/PNG/GIF/WebP，单图 ≤32MB，
支持 base64 data URL、外部 URL、Files API 三种传法，Chat Completions 与 Responses 都能用）。
只有 `deepseek-v4-pro` 是纯文本。

这条边界踩过一次：把 pro 的短板当成全家短板，顺手把 `thinking` 字段也关了——见下节。

参考：<https://api-docs.deepseek.com/zh-cn/guides/vision/>、<https://api-docs.deepseek.com/zh-cn/quick_start/pricing/>

## 三、思考模式：默认是开着的

官方文档写得很明确：**`thinking` 默认打开，且 `reasoning_effort` 默认为 `high`**。

Chat Completions 里关掉的写法就是项目原本在用的那个字段：

```json
{"thinking": {"type": "disabled"}}
```

这意味着两件事：

1. **必须显式关**。检索问答要的是低延迟 + 稳定出正文，放任 high 思考会让首字延迟翻几倍，
   推理模型还可能把 `max_tokens` 全花在 reasoning 上、`content` 返回空。
   `WEBAPP_LLM_THINKING=disabled` 不是可选项，是问答链路的默认前提。
2. **不能不发**。曾有过的错误判断是「官方不认这个字段，发了会 400」——事实相反，
   不发才是错的。`providers.thinking_fields()` 保持原样，官方渠道照发。

另有 `reasoning_effort: none/low/high/max` 可以更细地控制强度（`none` 等价于关闭），
当前系统只用到「开 / 关」两档，没有暴露 effort 粒度。

## 四、配置在哪

**代码侧**（`webapp/providers.py`）：

- `get_llm()` 的 `deepseek` 分支：读 `deepseek_base_url` + `deepseek_model`，key 只从环境变量 `DEEPSEEK_API_KEY` 取。
- 空 key → **降级 `OfflineLLMProvider`** 并打 warning，`get_model_label()` 返回
  `deepseek:deepseek-flash(未配置密钥，降级离线)`。设置页能直接看到这一行，不用翻日志。
- 为什么降级而不是报错：演示环境没有 key 是常态，让每个请求 401 会把整条问答链路打穿，
  而降级到离线占位至少还能跑通「检索 → 拼装 → 引用」的骨架。

**环境侧**（`.env`）：

```dotenv
WEBAPP_LLM_PROVIDER=deepseek
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=            # 留空则降级离线
DEEPSEEK_MODEL=deepseek-flash
```

写入规则：`KEY=VALUE`，**等号两边不要空格**。`webapp/envfile.py` 会 trim，但 Docker Compose 的
`${VAR}` 插值不会——`KEY = VALUE` 会被当成一个带空格的键名，容器里拿不到值。

**接口侧**：`GET /api/settings` 新增 `deepseek` 段（`configured` / `base_url` / `model`），
`POST /api/settings/test {"target":"llm"}` 在未配 key 时直接返回 `ok:false` 并说明原因，
不会去打一个必然 401 的请求。

## 五、旧渠道怎么留的

- `sensenova` / `discovery` 的**代码分支已删**，枚举里也不再出现，设置页看不到。
- `.env` 里两个代理的 key **注释保留**（`SENSENOVA_*` 整段注释，`DISCOVERY_*` 保留启用），
  要回切就改 `WEBAPP_LLM_PROVIDER` 并取消注释。
- `DISCOVERY_*` 之所以留着启用，是因为**视觉链路默认仍走它**：`PARSING_VISION_*` 留空时
  `backend/app/core/config.py` 会回退到 `DISCOVERY_BASE_URL` / `DISCOVERY_API_KEY`。
  官方 `deepseek-flash` 也能做视觉，要切过去必须三项一起填：

```dotenv
PARSING_VISION_BASE_URL=https://api.deepseek.com
PARSING_VISION_API_KEY=<同一个 DEEPSEEK_API_KEY>
PARSING_VISION_MODEL=deepseek-flash
```

**只填 `BASE_URL` 会造成 401**：key 会回退成网关 key，却打到官方端点。

## 六、验证记录（2026-11-30）

| 项 | 结果 |
|---|---|
| `webapp/tests + guardrails/tests + agentflow/tests` | **393 passed**（基线 392 + 新增空 key 降级 1 条） |
| 容器 env 注入 | `LLM_PROVIDER=deepseek` / `DEEPSEEK_MODEL=deepseek-flash` / `DEEPSEEK_KEY_LEN=0` / `DISCOVERY_KEY_LEN=67` |
| 设置页下拉 | 只剩 `DeepSeek 官方 API` / `内网 LM Studio` / `离线占位（降级）` |
| `GET /api/settings` → `effective.llm` | `deepseek:deepseek-flash(未配置密钥，降级离线)` |
| `POST /api/settings/test {target:llm}` | `ok:false`，提示 `.env` 里 `DEEPSEEK_API_KEY` 为空 |
| 参数清单 | 仍 23 项；模型组 6 项换成 deepseek 三键 + local 两键 + thinking |

**没验证的部分**：真实调用官方 API。`.env` 里 `DEEPSEEK_API_KEY` 为空，本机没有任何官方凭证，
所以「端点通、鉴权过、正文非空」这三条只能等密钥填进去后再跑一次
`POST /api/settings/test {"target":"llm"}`。在此之前，**问答实际走的是离线占位**，
返回内容是检索结果拼装，不是模型生成——这一点在设置页的 `effective.llm` 里是明示的。
