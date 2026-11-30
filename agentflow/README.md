# AgentFlow —— 制造业 FDE 方向的状态化 Agent 编排层

面向岗位需求（制造业 FDE）新建的第二条执行路径：**多步、可中断、可恢复、可审批**。
它不是要取代 `webapp` 的问答链路，而是并列存在。

## 为什么单独一个包

| | 主链路 `/api/chat` | AgentFlow `/api/agentflow/*` |
|---|---|---|
| 形态 | 一次检索 + 一次流式生成 | 多节点状态图 |
| 状态 | 请求内存活 | 落 PostgreSQL，可跨进程恢复 |
| 出错 | 降级话术 + SSE error | 图停在出错节点，状态可读可续跑 |
| 人的位置 | 无 | 显式审批节点（interrupt） |
| 依赖 | 已有栈 | + LangGraph（可选挂载） |

主链路是「回答问题」，AgentFlow 是「办一件事」。混在一起会让前者变重、
后者受限于前者的约束，所以分开。

## 图结构

```
START → plan ─┬─(空问题)→ END
              └→ retrieve → grade ─┬─(检索充分)──────────→ answer ─┐
                                   ├─(不足, 还有改写额度)→ rewrite ──┤
                                   └─(不足, 额度用完)────→ degraded ─┤
                                                                      ↓
                                                  guard → review_gate ─┬→ human_review → finalize → END
                                                                       └→ finalize → END
```

四种结局，没有第五种：**答了 / 改写后答了 / 明确说不知道 / 拦住转人工**。
没有「静默失败」路径——出错也有状态可读，这是能不能上生产的分界线。

节点职责：

| 节点 | 类型 | 说明 |
|---|---|---|
| `plan` | 确定性 | 校验问题、初始化轮次 |
| `retrieve` | 副作用 | 调 `webapp.rag.retrieve`，带 mode/rerank 留痕 |
| `grade` | 确定性 | 最高分低于阈值判为不足；**不调模型判断** |
| `rewrite` | 确定性 | 去口语、去疑问尾巴、补锚词；规则可单测 |
| `answer` | 副作用 | 调 `providers.get_llm().chat`，失败给降级话术 |
| `degraded` | 确定性 | 明确说不知道 + 给最接近文档 + 下一步建议 |
| `guard` | 副作用 | `guardrails.output()` 出口脱敏；失败则阻断输出 |
| `review_gate` | 确定性 | 是否需人工复核（降级 或 敏感域 + 受限角色） |
| `human_review` | **中断** | `interrupt()` 挂起，状态落库，等人 |
| `finalize` | 确定性 | 落终态：done / degraded / rejected |

## 快速开始

```python
from agentflow import Runner

r = Runner()
res = r.ask("这张图纸的工艺参数控制到多少", role="user")
if res.interrupted:
    # 挂起了，交给前端/审批台；进程可以退出
    print(res.review_payload)
    # 之后（可以是另一个进程）
    res = Runner().resume(res.thread_id, decision="approve", note="已核对")
print(res.status, res.answer)
```

HTTP：

```
POST /api/agentflow/ask      {"question": "...", "role": "user"}
POST /api/agentflow/resume   {"thread_id": "...", "decision": "approve|edit|reject"}
GET  /api/agentflow/state?thread_id=...
GET  /api/agentflow/traces?limit=50
GET  /api/agentflow/graph
```

## 可观测：本地留底 + 云端可插拔

默认后端是 **local**：每个节点写一行 JSONL 到 `.data/agentflow/traces/`。
这与项目「数据不出厂」的部署前提一致——云端上报必须是**显式开启**的选项。

配了 `LANGFUSE_*` 时会自动探测到 `langfuse`（自托管，数据仍在本机）；
`langsmith` 是 SaaS，只在显式指定时才用。

| `AGENTFLOW_TRACE` | 行为 |
|---|---|
| `local`（默认） | 只写本地 JSONL |
| `langfuse` | 本地留底 + LangFuse CallbackHandler（需 `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY` + `LANGFUSE_HOST`） |
| `langsmith` | 本地留底 + LangChain 自动埋点（需 `LANGSMITH_API_KEY`）。**SaaS，trace 出网** |
| `off` | 都不写（单测 / 压测） |

未显式设置时会按凭证自动探测。**探测到 key 但 SDK 不可用时，后端回落到
`local` 并在 `tags.fallback` 留痕**——不会假装上报成功。

LangSmith：

```bash
export AGENTFLOW_TRACE=langsmith
export LANGSMITH_API_KEY=lsv2_...
export LANGCHAIN_PROJECT=p5f-agentflow
```

LangFuse（已装 `langfuse==5.2.0`，走 `langfuse.langchain.CallbackHandler`）：

```bash
export AGENTFLOW_TRACE=langfuse
export LANGFUSE_PUBLIC_KEY=pk-lf-...
export LANGFUSE_SECRET_KEY=sk-lf-...
export LANGFUSE_HOST=https://cloud.langfuse.com   # 自托管换成内网地址
```

## 状态持久化

```bash
export AGENTFLOW_CHECKPOINTER=pg          # auto（默认）| pg | memory
export AGENTFLOW_PG_SCHEMA=agentflow      # 独立 schema，不混进业务表
export WEBAPP_DATABASE_URL=postgresql://...
```

`pg` 不可用时**显式降级**到内存并返回原因字符串（`Runner.checkpointer_desc`），
不会静默切换——内存态重启丢中断点，这个差异必须让人知道。

已验证：进程 A 在 `human_review` 挂起后退出，进程 B 用同一 `thread_id`
resume，从中断点续跑到 `finalize`，全程 11 个节点。

## 测试

```bash
python -m pytest agentflow/tests -q     # 25 passed
```

单测不引入 `webapp`：检索器、生成器、脱敏函数全部可注入。
如果哪天有人把数据库连接写进图里，这组测试会先挂。

## 边界（当前没做的）

- **没有并行分支**：图是线性的。多工具并行取证属于后续步骤。
- **审批只有一层**：没有多级会签，也没有超时自动升级到上级。
- **没有 token 级流式**：AgentFlow 返回整段答案；流式仍在主链路。
- **trace 未接 OTel**：本地 JSONL + LangFuse/LangSmith 回调，没走 OpenTelemetry 标准协议。
- **失败重试只覆盖检索与模型调用**：节点级重试没有做退避策略。
