# 全量复核（2026-12-15）：Strata 换引擎后的测试、构建与服务状态

> 一句话：
>
> **682 项后端测试全绿、前端构建通过、5 套 compose 可解析、6 个入口全 200**
>
> ；
> 质量 18/18、并发压测 34/34 成功；Langfuse v4 自托管栈已复起并有真实事件入库。
> 唯一没恢复的是文档解析链路（MinerU 
>
> `:12800`
>
>  未启动）。



***

## 一、结论速览



| 检查项           | 结果                                 | 证据                                                                                                                                       |
| ------------- | ---------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| 后端全量测试        | **682 passed / 0 failed / 45.59s** | 官方入口 `scripts/run_all_tests.ps1`，exit 0                                                                                                  |
| 前端类型检查 + 构建   | **通过**，12.13s                      | `npm run build`（tsc --noEmit && vite build）                                                                                              |
| 五套 compose 解析 | **5/5 OK**                         | `docker compose config --quiet`                                                                                                          |
| 服务入口探活        | **6/6 = 200**                      | 12105 / 12305 / 12405 / 12705 / 12905 / 12795                                                                                            |
| 文档相对链接        | **193 条 0 断链**                     | 本轮改动的 7 份文档（`docs/README.md`、`reports/README.md`、两份新报告、`observability-langfuse.md`、`delivery/career/README.md`、`06-observability-qa.md`） |
| 质量评测（18 题）    | **18/18**                          | 见 [strata-local-model-2026-12-15.md](../evaluation/strata-local-model-2026-12-15.md)                                                     |
| 并发压测          | **34/34 成功、0 降级、事实 31/31**         | 同上                                                                                                                                       |
| 可观测           | Langfuse v4 在线，40 分钟 132 条事件       | `12795` → 项目 `p5f-kb`                                                                                                                    |



***

## 二、后端全量测试



```
pwsh -NoProfile -File scripts\run_all_tests.ps1
# 682 passed in 45.59s
```

口径说明：



* 入口脚本会把 `PYTHONPATH` 扩到 `backend / agent/graphs / agent/retriever / agent/harness / evals / delivery`，

  并强制 `LANGFUSE_TRACING=0`、`PARSING_OFFLINE=1`—— 测试不打观测、不连 MinerU，避免外网与调度干扰。

* `pytest.ini` 的 testpaths 覆盖 `backend/webapp/tests`、`agent/harness/guardrails/tests`、

  `agent/graphs/agentflow/tests`、`backend/tests` 四处。

* 与 2026-12-14 基线（681 passed / 48.5s）相比：**+1 项**（本轮新增的 SSE chunked 回归用例），

  耗时略降，无用例被跳过。

本轮新增的回归用例：`backend/webapp/tests/test_sse_chunked.py`—— 起真 HTTP 服务，故意把一条 `data:` 帧

劈进两个 chunk，断言增量逐字不丢。它锁的是这次真实产品缺陷（`providers.py::_stream_raw` 裸读 `resp.fp`

绕过 chunked 解码，导致答案丢字）。



***

## 三、前端构建



```
cd frontend; npm run build
# ✓ built in 12.13s
```



* 类型检查（`tsc --noEmit`）通过，无 TS 错误。

* 产物：`index` 38.05 kB、`vendor` 338.77 kB、`charts` 350.85 kB、`antd` 876.44 kB（gzip 后 275.96 kB）。

* **遗留告警**：`antd` / `charts` 两个 chunk 超过 500 kB 阈值。当前是内部工作台、走内网，

  暂不影响使用；如果要优化，下一步是 `manualChunks` 把 antd 的 icon/locale 拆出去，或按路由懒加载。



***

## 四、编排与服务状态

### 4.1 compose 解析



| 文件                                               | 结果 |
| ------------------------------------------------ | -- |
| `docker-compose.yml`                             | OK |
| `docker-compose.infra.yml`                       | OK |
| `docker-compose.showcase.yml`                    | OK |
| `docker-compose.dual.yml`                        | OK |
| `docker-compose.langfuse.yml`（带 `.env.langfuse`） | OK |

### 4.2 入口探活



| 端口    | 服务                        | 状态码 |
| ----- | ------------------------- | --- |
| 12105 | kb-api（dual 拓扑）           | 200 |
| 12305 | kb-webapp 主入口             | 200 |
| 12405 | kb-showcase               | 200 |
| 12705 | kb-webapp API 直连          | 200 |
| 12905 | kb-fe                     | 200 |
| 12795 | Langfuse Web / Public API | 200 |

> 本轮开头修掉一个真实故障：重建容器后 
>
> **12305/12705 的宿主机映射挂到了 kb-worker 上**
>
> ，
> 表现为「容器 healthy、端口在监听、请求返回 000」。根因是 Compose v5.7 + Docker Desktop 的
> 端口归属错乱（
>
> `docker compose config`
>
>  里 worker 并没有 ports）。修法：删掉两个容器，
> **先起 webapp 再起 worker**
>
> ，顺序反了会复现。

### 4.3 Langfuse



* 版本 `v4.88.0 OSS`，`events_only` 模式；组件 web /worker/ ClickHouse 25.12 / MinIO 全部在线。

* 项目 `p5f-kb`（org `P5F`），模型标签 `local:qwen4-35b-a3b-compact`。

* 40 分钟内入库 132 条事件；根观测含 `chat.stream`（chain）与 `rag.retrieve`（retriever），

  子节点 `llm.stream_answer`（generation）带 token 与成本。

* 排障口径：v4 下 `/api/public/traces` 已下线，`traces` / `observations` 是迁移遗留表，

  新数据只在 `events_core`。查旧表会误判「一条都没有」。



***

## 五、质量与容量（摘要）



| 项                       | 结果                                                   |
| ----------------------- | ---------------------------------------------------- |
| 18 题质量                  | 18/18（可答 13 全中、拒答 3/3、陷阱 2/2）                        |
| 时延中位                    | 检索 492ms、首字 2566ms、总耗时 6976ms、解码 13.0 tok/s          |
| 并发 1 / 2 / 4 / 8 首字 p50 | 3.4s / 8.2s / 19.8s / 39.2s                          |
| 事实保真（并发下）               | 31/31 命中，0 降级、0 报错                                   |
| 重复一致性                   | 同题 3 次逐字一致（91 字符，唯一答案 1）                             |
| 资源                      | 容器 CPU 1.5–2.3%、RSS 300MiB；GPU 100%、显存 7.6–7.8G / 8G |

结论：**单人工作站级**，不是部门级服务；瓶颈在 8G 显卡，不在应用层。

详见 [strata-local-model-2026-12-15.md](../evaluation/strata-local-model-2026-12-15.md)。



***

## 六、仍然欠着的（明确记账）



| 项                      | 现状                                                       | 影响                              | 下一步                                                                   |
| ---------------------- | -------------------------------------------------------- | ------------------------------- | --------------------------------------------------------------------- |
| MinerU 解析服务            | `127.0.0.1:12800` 未监听                                    | **上传 → 解析链路不可用**（BOM / 文档识别跑不了） | 起 MinerU，或改走文本层兜底                                                     |
| kb-sandbox             | 容器 `Exited` 2 天                                          | 代码沙盒解释器不可用                      | `docker compose ... up -d sandbox`                                    |
| Milvus                 | infra 里定义但未启动（19505/19095）                               | 当前走 pgvector，不影响现网              | 需要时再起                                                                 |
| 旧 `docker-compose.yml` | 端口与现网冲突（12305→nginx:80、12705→api:8000、19005/19015→MinIO） | 和 showcase / Langfuse 同时 up 会撞号 | 标注为历史拓扑，不参与现网编排                                                       |
| Langfuse 子系统监控         | 只有业务 trace，没有自监控                                         | 观测台自身挂了不会告警                     | 按 `delivery/career/06-observability-qa.md` §7 上 Prometheus + blackbox |



***

## 七、本轮文档变更



| 文件                                                         | 变更                                                           |
| ---------------------------------------------------------- | ------------------------------------------------------------ |
| `docs/reports/evaluation/strata-local-model-2026-12-15.md` | 新增：质量 + 并发 + 稳定性 + 资源水位实测                                    |
| `docs/reports/verification/full-check-2026-12-15.md`       | 新增：本文件，全量复核记录                                                |
| `docs/reports/README.md`                                   | 索引补两行（评测、验证）                                                 |
| `docs/README.md`                                           | 顶部补 2026-12-15 复核说明与两份新报告的入口                                 |
| `docs/production/observability-langfuse.md`                | 修正过时端口（1275/8123/9002 → 12795/18123/19005），补 2026-12-15 现状核查 |
| `delivery/career/06-observability-qa.md`                   | 新增：Langfuse 接入讲法 + 系统 / 服务器监控演进路线                            |
| `delivery/career/README.md`                                | 索引扩到 00–06                                                   |



***

## 八、复现清单



```
# 后端全量
pwsh -NoProfile -File scripts\run_all_tests.ps1

# 前端
cd frontend; npm run build

# 编排
docker compose -f docker-compose.showcase.yml config --quiet
docker compose -f docker-compose.infra.yml config --quiet
docker compose -f docker-compose.dual.yml config --quiet
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml config --quiet

# 服务
curl -o NUL -w "%{http_code}" http://127.0.0.1:12305/
curl -o NUL -w "%{http_code}" http://127.0.0.1:12795/api/public/health
```

**注意执行顺序**：重建容器时先 `webapp` 后 `worker`，否则 worker 会抢走 12305/12705。