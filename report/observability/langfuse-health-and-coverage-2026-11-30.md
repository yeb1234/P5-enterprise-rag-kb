# Langfuse 健康与全链路埋点体检（2026-11-30）

> 触发问题：「LangFuse 是不是又不动了，所有链路这回都覆盖全面了没。」
> 环境：本机 Docker，`p5-langfuse` 栈（web / worker / clickhouse / minio）+ `kb-webapp` / `kb-worker`。
> 性质：**只读体检 + 一条无模型探针**。未重启任何容器、未改代码、未改配置。

---

## 一、结论

| 判定 | 结论 | 依据 |
|---|---|---|
| 服务是否停更 | **没有停，实时入库正常** | 手动探针 span 在 12 秒内落库，且能用 v4 API 读回 |
| 之前为什么像停了 | **口径错 + 确实没有业务流量** | v4 页面读 `events_core`，旧 `traces/observations` 是 v3 遗留；最后一次真实问答在本地 18:23，之后是关掉埋点的批量评测 |
| 全链路是否覆盖全面 | **核心链路覆盖并验证，内部粒度未覆盖** | 见第五节矩阵与第六节缺口 |

一句话：**链路是通的，但"全覆盖"这句话现在还不能说。**

---

## 二、差点误判的地方：v4 换了表

Langfuse 4.x 的 `traces` / `observations` 是 v3 遗留表。v4 写入的是
`events_core` / `events_full`，页面按**同一 trace_id 的一组 observation** 还原树，
trace 的抬头就是 root observation 的 name。

本次体检时两张表的最后写入时间：

| 表 | 最后写入（UTC） | 本地时间 | 说明 |
|---|---|---|---|
| `traces`（v3 遗留） | 2026-11-30 05:23:05 | 13:23:05 | 看着像"三小时前就停了" |
| `events_core`（v4 实际） | 2026-11-30 14:28:49 | 22:28:49 | 探针实时写入 |

另外 `/api/public/traces` 在 v4 `events_only` 模式下直接 404，用它做健康判断必然误判。

---

## 三、实测证据

| 检查项 | 时间（本地） | 结果 |
|---|---|---|
| 四个容器状态 | 22:10 | web / worker / clickhouse / minio 全部 running，web healthy |
| `/api/public/health` | 22:10 | `200`，`{"status":"OK","version":"4.88.0"}` |
| Python SDK 版本 | 22:24 | `5.2.0`（≥ 4.7 要求） |
| `get_client().auth_check()` | 22:24 | `True`（key 能过鉴权） |
| 启动日志 | 18:22 | `[tracer] langfuse ready host=http://p5-langfuse-langfuse-web-1:3000` |
| 实时探针 | 22:28:49 | `probe.coverage_check` 落进 `events_core`，trace `02660ffc11490dfe7e9d8a039daeb0bb` |
| v4 API 读回 | 22:29 | `GET /api/public/v2/observations?traceId=02660f…` 返回 1 条，`root=True`，`traceName=probe.coverage_check` |

探针是一段不带 LLM 的空 span，只验证「SDK → OTLP → ClickHouse → 查询 API」这条路：

```powershell
@'
from webapp import tracer
with tracer.span("probe.coverage_check", "chain", trace_name="probe.coverage_check") as o:
    o.update(output={"ok": True})
tracer.flush()
'@ | docker exec -i kb-webapp python -
```

> 这也解释了一个反直觉点：**`auth_check()` 为 True 只证明 key 有效，不证明数据落库**；
> `flush()` 返回成功也只证明"交给 SDK 了"。必须去 `events_core` 或 v2 API 看到那一行才算数。

---

## 四、这台实例上有四个项目，容易看错

同一个 Langfuse 实例挂了四个 project，API key 各自独立：

| project name | project id | 最近一条事件（本地） |
|---|---|---|
| `p5f-kb` | `747b83d2-…` | 22:28:49（本轮探针） |
| `p2-media` | `cmx3bwihj…` | 22:18:03 |
| `p12-forge` | `e0c54267-…` | 22:12:36 |
| `p1-slimtrack` | `cmx3bczz7…` | 22:01:40 |

页面左上角的 project 切换器决定了你看到哪一套数据。**P5F 的体检只看 `p5f-kb`**，
其它项目的活跃流量不能拿来当"本项目还在上报"的证据。

---

## 五、链路覆盖矩阵（只认实测样本）

统计口径：`project_id = 747b83d2-…`，`events_core` 全量计数。

| 链路 | 埋点位置 | 实测样本 | 判定 |
|---|---|---|---|
| 核心问答 `chat.stream → rag.retrieve → llm.stream_answer` | `webapp/routers_chat.py` + `webapp/rag.py` | 218 / 545 / 217，最近 5 棵树均为三级同 trace | ✅ 同树完整 |
| 文档上传 `docs.upload` | `webapp/routers_docs.py` | 11 | ✅ |
| 解析续接 `rag.analyze_document` | `webapp/rag.py` + `webapp/queue.py` | 8；最近 6 次与 upload 落在同一 trace | ✅ 跨进程续接生效 |
| 图谱同步 `job.graph_sync` | `webapp/kb_routes.py` | 5 | ✅ |
| Wiki 构建 `job.wiki_build` | `webapp/kb_routes.py` | 2 | ✅ |
| LangGraph 编排 | `agentflow/tracing.py` | 2 棵树，节点齐 | ✅ |
| 输出安全闸 `guardrails.output` | `guardrails/` | 2 | ✅ |
| 工具层 `tool.*` | `webapp/toolregistry.py` | 6 个工具共 144 次 | ⚠️ 8 个工具里 2 个无样本 |

工具逐项：

| 工具 | 样本 | 工具 | 样本 |
|---|---|---|---|
| `tool.vector_search` | 35 | `tool.create_ticket` | 2 |
| `tool.graph_search` | 35 | `tool.get_ticket_status` | 1 |
| `tool.wiki_search` | 35 | `tool.trigger_reparse` | **0** |
| `tool.fusion_search` | 35 | `tool.python_interpreter` | **0** |

`trigger_reparse` / `python_interpreter` 的埋点代码在统一入口 `toolregistry.execute()` 里，
未实跑只是**没有调用**，不等于失效；但也因此不能写成"已验证"。

历史遗留问题已修：早期 `docs.upload` 单独成 trace、`rag.analyze_document` 续接失败，
以及 MCP 工具零 span —— 本轮实测显示三者都已恢复（见 `docs/production/observability-langfuse.md` §12）。

---

## 六、明确没覆盖的部分

| 缺口 | 现状 | 影响 |
|---|---|---|
| `parsing/` 解析内部（PDF 提取 / 表格 / OCR） | 只有外层 `rag.analyze_document` | 慢文档无法定位卡在哪个阶段 |
| `guardrails` 的 ingest / context / audit 三出口 | 只有 output 有 GUARDRAIL span | 安全事件串不进 trace，只能查 `safety_events` 表 |
| `rag.retrieve` 内部（召回 / 重排 / 库与缓存） | 只有整段 RETRIEVER 一个 span | 分不清慢在向量、重排还是 DB |
| `kgraph` 实体/关系抽取与写库 | 只有外层 `job.graph_sync`（约 2 秒） | 收益小，暂不拆 |
| 队列等待与锁竞争 | 无 | 已有 `get_busy_state()` + Redis ZSET 可查 |

这些是**已知且有意保留**的边界，不是回归。要补的话优先级：`rag.retrieve` 内部分段 >
`guardrails` 三出口 > `parsing` 分步。

---

## 七、复跑口径

```powershell
# 1) 服务与版本
curl.exe -s http://127.0.0.1:1275/api/public/health

# 2) 进程内鉴权（不发数据）
docker exec kb-webapp python -c "from webapp import tracer; from langfuse import get_client; print(tracer.enabled(), get_client().auth_check())"

# 3) 实时探针（无模型、无成本）
@'
from webapp import tracer
with tracer.span("probe.coverage_check", "chain", trace_name="probe.coverage_check") as o:
    o.update(output={"ok": True})
tracer.flush()
'@ | docker exec -i kb-webapp python -

# 4) 按 v4 表核对（不要查 traces）
docker exec p5-langfuse-clickhouse-1 clickhouse-client --query "SELECT toString(start_time), name, type, trace_id FROM default.events_core WHERE project_id='747b83d2-e06d-4906-8ebe-463ca9bd02a9' ORDER BY start_time DESC LIMIT 20 FORMAT TSV"

# 5) P5F 各链路计数
docker exec p5-langfuse-clickhouse-1 clickhouse-client --query "SELECT name, type, count(), toString(max(start_time)) FROM default.events_core WHERE project_id='747b83d2-e06d-4906-8ebe-463ca9bd02a9' GROUP BY name, type ORDER BY 4 DESC FORMAT TSV"
```

token / 成本 / trace 抬头另有一条真实问答的验证脚本（会调模型、会产生费用）：
`scripts/probe_langfuse_cost.py`。本轮**没有**执行它，因为上一轮已有成功样本，
且当前重点是"通道是否还活着"，用无模型探针更干净。

---

## 八、三条"不算数"

1. **容器在线不算数** —— web/worker healthy 只说明进程活着。
2. **`auth_check()` 为 True 不算数** —— 只说明 key 能过鉴权，不说明数据落库。
3. **`flush()` 返回不算数** —— 只说明交给了 SDK，要看到 `events_core` 的行或 API 读回才算。

按这三条口径，本次体检的结论才成立：**通道活着、核心链路有样本、内部粒度仍缺。**
