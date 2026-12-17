# agent/ · Agent 编排、检索与安全层

| 路径 | 职责 |
|---|---|
| `graphs/agentflow/` | 基于 LangGraph 的状态化 Agent 编排：检索、改写重试、人工审批中断/恢复、PG checkpointer；通过 `/api/agentflow/*` 可选挂载 |
| `retriever/kgraph/` | 图谱检索：术语共现建图、多跳查询、Text2Cypher 白名单与只读防护 |
| `retriever/llmwiki/` | LLM Wiki：场景/信源/新鲜度三道门禁、页面与 claims 证据链 |
| `retriever/knowledge/` | 知识治理：新鲜度、事实冲突检测与裁决 |
| `harness/guardrails/` | 内容安全：PII 规则、校验位与入库/上下文/输出/审计四出口脱敏 |

## 边界约定

- 编排层只做状态流转与调用编排；权限、工具审计与数据真值仍在 `backend/`，不在此直接连业务库。
- 依赖方向：`graphs/agentflow` 可调用 `retriever/*` 与 `harness/guardrails`；反向 import 禁止。
- `langgraph` / `langgraph-checkpoint-postgres` 依赖在根 `requirements-base.txt`，缺失时路由自动跳过（但测试环境必须安装）。

## 测试

```powershell
pytest agent/graphs/agentflow/tests agent/harness/guardrails/tests agent/retriever -q
```

入口文档：`docs/architecture/agent-extension.md`、`docs/architecture/tool-layer.md`、`docs/retrieval/`。