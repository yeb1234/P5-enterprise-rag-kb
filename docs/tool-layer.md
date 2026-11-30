# 业务工具层（Agent Tools）

> 一句话：把「4 个检索出口」扩成「7 个带权限、超时、副作用声明与审计的工具」，新增工具不用改路由。

## 一、改之前是什么样

`webapp/routers_mcp.py` 原来是一个 147 行的 JSON-RPC 端点，硬编码 4 个工具：

| 工具 | 语义 | 有的声明 |
|---|---|---|
| `vector_search` | 查 | 只有 `inputSchema` |
| `graph_search` | 查 | 只有 `inputSchema` |
| `wiki_search` | 查 | 只有 `inputSchema` |
| `fusion_search` | 查 | 只有 `inputSchema` |

缺的是「做」：没有一个工具能改数据。也没有权限边界、超时、副作用标记、调用审计。
这是「检索出口」，还不是「业务工具层」。

## 二、四个声明字段

新增 `webapp/toolregistry.py`，`ToolSpec` 把四件事变成**必填**：

| 字段 | 作用 | 缺了会怎样 |
|---|---|---|
| `input_schema` | 入参 JSON Schema（required / type / enum / 范围） | Agent 只能猜参数，错在运行时才炸 |
| `required_role` | `user` / `admin` | 写操作对普通账号敞开 |
| `timeout_s` | 单次执行上限 | 一个卡住的工具拖死整个 Agent 循环 |
| `side_effect` | `True` 表示会改数据 | 自动重试会把「建工单」执行两遍 |

执行顺序是**先判权限、再校验参数**：参数错误信息会暴露「这个工具要什么」，
对无权调用者不该给这层信息。

## 三、七个工具

| 工具 | 类型 | side_effect | timeout | 角色 | 落在哪 |
|---|---|---|---|---|---|
| `vector_search` | 查 | false | 20s | user | `rag.retrieve` |
| `graph_search` | 查 | false | 20s | user | `rag.retrieve` |
| `wiki_search` | 查 | false | 20s | user | `rag.retrieve` |
| `fusion_search` | 查 | false | 20s | user | `rag.retrieve` |
| `create_ticket` | 写 | true | 5s | user | `agent_tickets` |
| `get_ticket_status` | 读 | false | 3s | user | `agent_tickets` |
| `trigger_reparse` | 写（异步） | true | 5s | admin | `reparse_requests` |

三个业务工具不是为了覆盖业务，而是覆盖**三种工具语义**：
写（重试危险）、读（幂等）、异步写（返回 `queued` 而不是 `done`）。

检索工具排在列表前四位，是为了不让老客户端按位置取工具时错位；
业务工具在 `_register_search_tools()` 之后 import 注册，顺序由代码结构固定。

## 四、审计与指标

每次调用写一行 `tool_calls`，**只存参数摘要（sha256 前 16 位）与字节数，不存原文**——
表结构里就没有能装原文的列（`test_tool_calls_has_no_raw_argument_column` 守这条）。

两个出口各管一件事：

| 表 | 回答什么问题 | 写入点 |
|---|---|---|
| `tool_calls` | 成功率 / P95 / 失败原因分布 | `toolregistry._audit`（旁路） |
| `audit_logs`（既有） | 谁在什么权限下做了什么 | 写工具调 `db.log_action` |

审计是旁路：写失败不影响工具结果，但 `ToolResult.audit_ok=False` 会如实返回，不静默。

## 五、接口

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/mcp` | JSON-RPC：`initialize` / `ping` / `tools/list` / `tools/call` |
| GET | `/api/mcp/tools` | 工具声明视图（含 legend），登录即可看 |
| GET | `/api/mcp/stats?days=7&tool=` | 成功率 / P95 / 失败分布，**仅 admin** |

工具失败类型到 JSON-RPC 错误码的映射：

| error_type | code | 含义 |
|---|---|---|
| `invalid_arguments` | -32602 | 参数缺失 / 类型错 / 越界 / 枚举外 |
| `unknown_tool` | -32602 | 工具名不存在 |
| `permission_denied` | -32003 | 角色不足 |
| `not_found` | -32004 | 目标对象不存在 |
| `timeout` | -32001 | 超过 `timeout_s` |
| `internal_error` | -32000 | 程序缺陷（如实归类，不伪装成参数问题） |

## 六、边界（没做的）

- **超时杀不掉线程**：`ThreadPoolExecutor` 只能让调用方不再等，handler 仍在跑。
  对写工具意味着「判失败但副作用可能已发生」，所以写工具必须幂等或被人工核对。
- **无自动重试**：读工具的重试留给调用方（Agent 侧），注册表不自动重试，
  避免把「读超时」和「写超时」混成一套语义。
- **无单工具限流**：靠接入层既有的 `ratelimit_dist`，没有按工具维度限 QPS。
- **线程池是共享的 4 个 worker**：一个慢工具会占住池子，真实环境应按工具类型隔离池。
- **没有真正接 MES / ERP**：三个业务工具写本库两张表，是对端系统缺失时的可演示落点，
  不冒充已经连上客户系统。
- **不是完整 MCP**：没有 stdio / SSE 传输、能力协商、会话管理、resources / prompts。

## 七、怎么验

```bash
# 单元 + HTTP（隔离库由 conftest 提供）
pytest webapp/tests/test_toolregistry.py -q     # 18 passed
pytest webapp/tests/test_mcp.py -q              # 旧的检索契约未被破坏

# 全量（含 agentflow，CI 同口径）
pytest webapp/tests guardrails/tests agentflow/tests -q
```

```bash
# 手工看工具声明
curl -s localhost:8765/api/mcp -H "Authorization: Bearer $T" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | jq '.result.tools[].name'

# 手工看指标
curl -s "localhost:8765/api/mcp/stats?days=7" -H "Authorization: Bearer $T" | jq
```

## 八、这次改了什么文件

| 文件 | 变更 |
|---|---|
| `webapp/toolregistry.py` | **新增**：ToolSpec / 注册表 / 参数校验 / 超时 / 审计 / 统计 |
| `webapp/tools_business.py` | **新增**：建工单 / 查状态 / 触发重解析 + 注册 |
| `webapp/routers_mcp.py` | 改写：4 个检索工具迁入注册表，`tools/list` & `tools/call` 走注册表，新增两个 GET |
| `scripts/pg_init.sql` | 追加 `tool_calls` / `agent_tickets` / `reparse_requests` 三张表 |
| `webapp/tests/test_toolregistry.py` | **新增**：18 个用例 |
| `webapp/tests/test_mcp.py` | 工具数与 schema 断言更新（检索契约不变，只加了范围约束） |
| `.github/workflows/ci.yml` | 补跑 `agentflow/tests`（之前 25 个用例 CI 里没跑） |
