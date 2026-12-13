# 向量后端：一个接口，三个实现，Milvus 预留位

一句话：**检索层不再认识任何具体向量库**。`rag.py` 只调 `VectorStore.search() / upsert()`，
换库是换实现类，不是改检索链路。

现状（2026-11-30）：pgvector 在跑，python 是回滚基线，Milvus 是**预留位**——
接口、工厂、状态、降级全部就位，实现体是空壳，`available()` 恒 `False`。

## 一、为什么现在就留，而不是等要接的时候再抽

「抽象」这个动作本身没有价值，有价值的是**抽的时机**。

现在的成本：新建一个 `vectorstore.py`（约 300 行），把 `rag.py` 里两处 `INSERT ... ON CONFLICT`
和一条 `ORDER BY embedding <=> ?::vector` 搬进去。检索逻辑一行没改，测试全绿。

如果等真接 Milvus 再抽：那三处 SQL 已经和召回、权限过滤、评测对拍、降级路径缠在一起，
抽的时候要动的是**生产主链路**，回归面覆盖 `test_rag_pgvector.py` 的全部用例
（双路排序一致、分数口径、降级留痕）。同一个动作，一个是「加一个空壳」，一个是「重构召回」。

这条判断和第十三节（ReAct 现在不切）是同一个标准：**接缝要在代价小的时候画，不是在需要的时候画**。

## 二、三个后端

| 后端 | 状态 | 存储 | 排序在哪 | 什么时候用 |
|---|---|---|---|---|
| `pgvector` | 生产默认 | `chunk_embeddings.embedding`（binary） | PG，一条 SQL | 常态 |
| `python` | 保留 | 同一张表 | Python 逐条 `_cosine` | 回滚、对拍基线 |
| `milvus` | **预留位** | 未定（集合 schema 见第四节） | 引擎（`search` 的 `expr`） | 未接入 |

切换是部署期环境变量，改完重启：

```bash
WEBAPP_VECTOR_BACKEND=pgvector   # 默认
WEBAPP_VECTOR_BACKEND=python     # 回滚
WEBAPP_VECTOR_BACKEND=milvus     # 现在会降级，见第五节
```

不放进 `settings.py` 的 UI 白名单：这是部署形态，不是业务参数，和 `WEBAPP_DATABASE_URL` 一类。

## 三、接口约定

`backend/webapp/vectorstore.py` 的 `VectorStore` 只有五个方法：

| 方法 | 契约 |
|---|---|
| `available()` | 现在能不能用。`False` 时调用方应降级而不是崩 |
| `status()` | 运维视图：后端名、可用性、**原因**、非敏感配置 |
| `search(query_vec, chunk_ids, model, limit)` | 在给定 chunk 范围内按余弦排序，返回 `chunk_id → score` |
| `upsert(rows, model, now)` | 写/更新向量，`rows` 是 `[(chunk_id, vec)]` |
| `delete(chunk_ids=..., doc_id=...)` | 删向量，二选一 |

两个刻意的设计：

**一、`search()` 限定 chunk 范围，不做全库 top-k。**
候选集已经被词法门禁和权限缩过一次，在这批里做精确排序，召回与旧实现逐条一致——
这是能拿 pgvector 和 python 双路对拍的前提。全库 top-k 会把「过滤」和「排序」的先后顺序打乱，
权限过滤就得跟着进向量库，那是错的。

**二、过滤（权限 / 门禁 / 新鲜度）留在调用方。**
向量库不该知道「谁能看哪份文档」。混进来会让换库变成换权限模型——
接 Milvus 那天要重新实现一遍 ACL，接 Qdrant 再一遍。

## 四、Milvus 接入清单

基础设施**已经有了一半**，缺的是代码与镜像依赖：

- `docker-compose.infra.yml` 有 `milvus` profile（`--profile milvus up -d`）
- `.env` 有 `MILVUS_URI=http://127.0.0.1:19530`，但**没透传给 `kb-webapp` 容器**
- 宿主 venv 装了 `pymilvus`；**镜像里没装**——所以容器内 `reason` 是「pymilvus 未安装」
- 容器 `p5fe-milvus-1` 当前 `Exited`（11 天前）——没在跑，符合「预留」状态

实测容器内（`docker exec -e WEBAPP_VECTOR_BACKEND=milvus -e MILVUS_URI=...`）：

```text
active backend = milvus
milvus status  = False | pymilvus 未安装：ModuleNotFoundError
search raises  = MilvusUnavailable | Milvus 后端为预留位，尚未接入（pymilvus 未安装）
```

三层都符合预期：开关认了、原因说清了、调用抛的是明确异常而不是 `ImportError`。

所以本节写的是**六步，每步都能单独验证**：

| 步骤 | 做什么 | 怎么验 |
|---|---|---|
| 1 | `docker compose -f docker-compose.infra.yml --profile milvus up -d` | `curl 127.0.0.1:19530` 有响应；`p5fe-milvus-1` 变 healthy |
| 2 | 建集合：`id VARCHAR(64) PK` / `model VARCHAR(128)` / `dim INT` / `embedding FLOAT_VECTOR(dim)` | `collection.describe()` 字段与类型对得上 |
| 3 | 建索引：`IVF_FLAT` 或 `HNSW`，metric `COSINE` | `collection.index().params` 里 metric 是 COSINE |
| 4 | 实现 `upsert()`：`collection.upsert`，主键 `f"{model}:{chunk_id}"` | 同一 chunk 换模型后是**两条**记录，不是覆盖 |
| 5 | 实现 `search()`：`expr = 'model == "..." and id in [...]'` | 候选范围下推到引擎；返回的 score 与 pg 的 `1-(a<=>b)` 同量级 |
| 6 | 实现 `delete()` + `available()` 改成 `configured() and self._ping()` | `test_vectorstore.py` 9 条全绿 + `test_rag_pgvector.py` 双路对拍一致 |

第 4 步的主键拼法是关键：**同一 chunk 在不同 embedding 模型下必须是两条**。
用 `chunk_id` 单主键，切模型时会互相覆盖，`_ensure_embeddings` 的「按模型缓存」语义就失效了
（那正是 2026-11-18 那次余弦静默失真的根因）。

## 五、降级链：三级，每一级都留痕

`rag._semantic_rank()` 的判定顺序：

```text
backend=milvus
  └─ 成功 → mode = "milvus(模型名)"
  └─ 失败 → 试 pgvector
       └─ 成功 → mode = "milvus_unavailable_fallback_pgvector:MilvusUnavailable(模型名)"
       └─ 失败 → python
            └─ mode = "milvus_unavailable_fallback_python:MilvusUnavailable/RuntimeError(模型名)"

backend=pgvector
  └─ 成功 → mode = "pgvector(模型名)"
  └─ 失败 → mode = "pgvector_fallback_python:RuntimeError(模型名)"

backend=python
  └─ mode = "external_embedding(模型名)"（前缀随 provider 变）
```

**为什么降级目标是 pgvector 而不是 python**：python 是回滚基线，性能差两个数量级
（10 万条 25.6 秒 vs 一条 SQL）。「新库没接好」不该让线上默认落到最慢的那条路。

**为什么 `mode` 里要写这么长**：`mode` 会写进检索结果、进日志、进追踪。
配了 `milvus` 但没生效这件事，必须在**第一次检索**就能看出来，
而不是查了半天「为什么没有用上 Milvus」还要去翻代码。

## 六、怎么验

```bash
# 1) 适配层契约（9 条）：三个实现注册、状态齐全、milvus 抛明确异常、pg 真表闭环
pytest backend/webapp/tests/test_vectorstore.py -q

# 2) 检索链路没被重构弄坏（4 条）：pg 与 python 排序一致、分数口径、降级留痕
pytest backend/webapp/tests/test_rag_pgvector.py -q

# 3) 全量
pytest backend/webapp/tests agent/harness/guardrails/tests agent/graphs/agentflow/tests -q
```

实测（2026-11-30）：9 + 全量 **375 passed**。

接口侧看当前生效的后端：

```bash
GET /api/runtime/status
# → vector.active / vector.backends[3] / vector.switch
```

`vector.backends` 里每一项都是 `{backend, available, reason, config}`，
`reason` 一定是人话（可用时也一样），`config.token` 只报 `***` 或空，不回显。

## 七、这次改了什么

| 文件 | 改动 |
|---|---|
| `backend/webapp/vectorstore.py` | **新建**：`VectorStore` 抽象 + `PgVectorStore` / `PythonVectorStore` / `MilvusVectorStore` + `get_store()` / `describe_backends()` |
| `backend/webapp/rag.py` | `vector_backend()` 认 milvus；`_semantic_rank_pg` 的 SQL 与两处 upsert 改走适配层；新增 `_semantic_rank_milvus` 与 `_apply_vector_scores`；`_semantic_rank` 三级降级 |
| `backend/webapp/routers_runtime.py` | `/api/runtime/status` 增加 `vector` 段（active / backends / switch） |
| `backend/webapp/tests/test_vectorstore.py` | **新建**：9 条契约用例 |

**没有改的**：`settings.py`、`_semantic_rank_py`、召回与重排的参数、`chunk_embeddings` 表结构。
pgvector 路径的行为逐字不变——这是敢在这条链路上动刀的前提。

## 八、边界（说清楚不做什么）

- **没接 Milvus**。`available()` 恒 `False`，`search/upsert/delete` 抛 `MilvusUnavailable`。
  这是刻意的：接一半比不接更危险，会出现「读走 A、写走 B」的数据分叉。
- **没有多向量库并行**。`get_store()` 一次只返回一个后端；A/B 对拍要靠 `python` 回滚路径，
  不是同时查两个库。
- **`status()` 不主动建连**。它会被前端轮询，每次握手会把展示型请求变成健康检查。
  真连不上时 `search` 抛错，那条路更早暴露问题。
- **维度没做自动协商**。`MILVUS_DIM` 是环境变量，切 embedding 模型时要手动对齐；
  自动推导要读 `chunk_embeddings.dim`，那属于接入时的活，现在写死反而会骗人。
