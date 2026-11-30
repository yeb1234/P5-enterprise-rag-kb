# 提示词缓存：为什么命中率是 0，怎么改到 99%

> 结论先说：DeepSeek 的上下文缓存**只认 messages 第一段里的固定前缀**。
> 原设计把每次变化的问题放在 user 消息开头，从第一个字符起就分叉，命中率恒为 0。
> 改成「厚 system + 参考在前 + 问题在末」之后，同问题重复 99.3%，新问题 60–65%。

## 一、机制

DeepSeek 的 Context Caching 是自动的，不需要显式创建，但有几个硬约束：

| 约束 | 含义 |
|---|---|
| **前缀匹配** | 从第 0 个 token 开始必须**逐字相同**，中间差一个字，后面全部作废 |
| **64 token 对齐** | 缓存以 64 token 为一个存储单元，不足一块的尾巴不命中 |
| **只缓存写入过的前缀** | 某段内容从没被完整请求过，不会命中 |
| **不保证命中** | 缓存会按时间淘汰，命中是优化不是承诺 |

价格上，命中部分通常是未命中的 1/10。所以命中率直接决定单次问答的成本。

## 二、实测：命中到底发生在哪

用官方 DeepSeek（`deepseek-flash`）做对照实验，每次间隔 12 秒以上：

| 场景 | prompt tokens | 命中 tokens | 命中率 |
|---|---|---|---|
| 短 system（约 40 token），问题在 user 开头 | 368 | 0 → 128 | 0% → 34.8% |
| 长 system（约 769 token，固定） | 769 | 635 | **82.6%** |
| 长 system + 换问题 | 766 | 512 | **66.8%** |
| 去掉 system，全放 user | 341 | 0 | **0%** |

三个反直觉的结论：

1. **user 里的长上下文基本不参与缓存**。把 12 段参考资料放 user，第二次请求也只命中 128 token——命中的是 system，不是资料。
2. **system 越长，命中越多**。40 token 的 system 只能吃到 128（两个块），769 token 的能吃到 635。
3. **完全相同的请求也不会 100% 命中**。361 token 的请求重复发，只命中 128，因为只有 system 那部分进了缓存块。

## 三、改造

### 3.1 prompt 结构

改造前：

```python
system = "你是企业知识库的问答助手。只能依据下面提供的【参考】内容回答……"   # 约 40 token
user = f"用户问题：{question}\n\n【参考内容】\n" + ctx      # 问题在最前，第一个字符就分叉
```

改造后：

```python
# system 做厚：回答原则 + 格式要求 + 边界，全部是不随问题变化的内容
SYSTEM_PROMPT = (
    "你是企业知识库的问答助手，服务于内部员工与业务同事。\n"
    "【回答原则】1. 只依据【参考内容】回答…… 2. 先给结论，再给依据……"
    "【格式要求】…… 【边界】……"
)  # 约 256 token

# 参考在前、问题在末：至少不会让变化的问题把这之前的 token 全废掉
user = "【参考内容】\n" + ctx + "\n\n【用户问题】\n" + question
```

注意：**加厚 system 不是为了凑缓存**。写进去的都是真实约束——引用格式、数字必须与原文一致、
冲突要列出出处、审批类问题要点明责任角色。这些原本就该有，只是以前散在 user 里或者没写。

### 3.2 采集命中率

两步，缺一不可：

**流式请求必须开 `include_usage`**，否则响应里根本不返回 usage：

```python
payload = {..., "stream_options": {"include_usage": True}}
```

**网关的纯 usage 块不能丢**。discovery 会在结尾发一个 `choices: []` 的块，原代码里
`if not choices: continue` 把它直接扔了——而它是命中率的唯一来源。

```python
choices = obj.get("choices") or []
if not choices:
    u = obj.get("usage")
    if u and usage_sink is not None:
        usage_sink.update(parse_usage(u))
    continue
```

**两种字段名都要解析**：

| 供应商 | 字段 |
|---|---|
| 官方 DeepSeek | `usage.prompt_cache_hit_tokens` / `prompt_cache_miss_tokens` |
| OpenAI 兼容网关（discovery 等） | `usage.prompt_tokens_details.cached_tokens` / `created_cache_tokens` |

只认一个的话，换供应商时命中率会静默变成 0，看起来像「缓存完全没生效」。

### 3.3 落库

`usage_events` 增加 `cached_tokens` 列（`cached_tokens ⊆ prompt_tokens`，不是额外相加）。
拿到真实 usage 时 `estimated=false`，拿不到才按字符估算并标 `estimated=true`——
**估算命中率等于编数，不做**。

## 四、改造后的真实数据

同一套知识库，`deepseek-v4.1-flash-1017`：

| 场景 | prompt | 命中 | 命中率 |
|---|---|---|---|
| 同一问题重复第 2 次起 | 1482 | 1472 | **99.3%** |
| 新问题（短 prompt） | 392 | 256 | 65.3% |
| 新问题（短 prompt） | 423 | 256 | 60.5% |
| 新问题（长 prompt，检索到 3535 token） | 3535 | 256 | 7.2% |

延迟也同步下降：同问题重复从 678ms 降到 26ms（TestClient 口径）。

**怎么读这组数**：

- 固定的 256 token（system）是**每次必命中**的地板；
- 同问题重复能到 99%，因为检索片段和问题也完全一致；
- 新问题的命中率 = 256 / prompt，prompt 越长越稀释。

## 五、还能怎么优化

按收益排序：

1. **控制检索片段长度**。上表最后一行 prompt 突然到 3535，命中率被稀释到 7.2%。
   片段质量不升反降时，砍 top_k 或压 chunk 尺寸，比优化缓存更值。
2. **高频问题的答案缓存**。同一问题反复问，可以在应用层做答案级缓存，连模型都不调。
3. **不要把可变内容塞进 system**。时间戳、请求 ID、用户名、会话 ID 一旦进 system，
   前缀立刻失效，命中率归零。要放就放 user 末尾。

## 六、怎么复现这组数据

```bash
# 连续问同一个问题，看 done 事件里的 usage
# 或用脚本直接读台账
psql -U kb -d kb -c "
  SELECT prompt_tokens, cached_tokens,
         round(cached_tokens::numeric / NULLIF(prompt_tokens,0), 4) AS hit_rate
  FROM usage_events ORDER BY ts DESC LIMIT 10"
```

注意：**间隔太短（<数秒）或太长（>数小时）都会影响命中**。缓存写入是异步的，
淘汰也不通知。测的时候留 10 秒左右间隔比较稳。
