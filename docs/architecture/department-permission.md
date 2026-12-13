# 部门权限：谁能看见什么

> 代码：`backend/webapp/perm/`（判定表 / SQL 投影 / 表结构 / 演示数据）
> 接口：`backend/webapp/routers_perm.py`　页面：`backend/webapp/static/perm.html`
> 全量模型：`docs/architecture/permission-model.md`、`docs/security/rbac-decision.md`
>
> 页面外壳：`static/shell.js` + `static/shell.css`，与 `/kg.html` 共用；侧栏 20 项与主应用一致，顶栏带「← 返回工作台」+ 面包屑 + 主题色/明暗 + 当前账号。改外壳只改这两个文件，不要在页面里再写一份侧栏。

## 1. 一句话

知识库上线后第一个真问题不是"检索准不准"，是"**这份文件谁能看**"。这一版把它做成三件事：

1. 文档有**部门归属 + 可见范围 + 敏感度**，账号有**部门 + 角色**；
2. 判定收在**一个纯函数**里，列表、检索、画布、缓存、页面解释全走它；
3. 权限是**候选池 SQL 的 WHERE 条件**，不是"召回完再筛"。

## 2. 为什么不用 Casbin / OPA / OpenFGA

`docs/security/rbac-decision.md` 已经有结论：三个候选解决的是**策略语言与集中决策**，
本项目的策略是 11 条固定顺序的规则 + 一张授权表，用 100 行纯函数就能表达完，
引入一个需要部署、要写 Rego/Casbin model 的组件，换来的是**多一个故障点**。

真正会让人想装 OPA 的时刻是"策略多到没人能读懂"——现在恰好相反，策略少到必须能逐条讲清。
所以这里做的是**可插拔的判定入口**（`perm.policy.decide` 单一函数、`Scope` 单一对象），
要换实现只改一处，不预装依赖。

## 3. 数据模型

```
departments(code, name, parent_code, path)      -- path 物化路径 /eng/qa，两级够用
users.department_code → departments.code        -- 老字段 users.department 保留为中文名
documents.department_code, visibility, sensitivity
acl_grants(subject_type, subject_id, resource_id, action, effect, reason)
```

| 字段 | 取值 | 说明 |
|---|---|---|
| `visibility` | `company` / `dept` / `private` | 全公司 / 部门内 / 仅上传人 |
| `sensitivity` | 0 public、1 internal、2 dept、3 confidential | 只比数值 |
| `acl_grants.subject_type` | `user` / `department` / `role` | `subject_id` 必须是**用户 id**，不是登录名 |
| `acl_grants.effect` | `allow` / `deny` | deny 永远优先 |

> 踩过的坑：授权第一版把 `subject_id` 存成 `demo_legal` 这个登录名，判定时比的是 session 里的
> 用户 id，于是三条授权全部静默失效，页面上表现成"敏感度超限"——**授权不生效不会报错**，
> 只会让本该看得见的人看不见。演示数据里现在按 id 落库。

## 4. 判定链（`perm/policy.py::decide_trace`）

顺序不能换，每一条都有代价：

| # | 规则 | 为什么在这个位置 |
|---|---|---|
| 1 | 显式 deny | 允许之后再收回，是运维唯一的补救手段，必须压过一切 |
| 2 | admin | 管理员不该被部门/敏感度挡住，否则出事时没人能看全 |
| 3 | 写操作 × viewer | 只读角色不能上传、删除、授权 |
| 4 | 敏感度超上限 | **必须在部门之前**：先"同部门可见"再判敏感度，机密文档就漏了 |
| 5 | 敏感度 + 显式 allow | 超上限的唯一例外 |
| 6 | dept_admin 子树 | 本部门 + `path` 前缀下的子部门 |
| 7 | 显式 allow | 按人/部门/角色发的放行 |
| 8 | company | 全公司可见 |
| 9 | dept + 同部门 | 普通用户只认自己的部门 |
| 10 | private + owner | 私有文档只有上传人 |
| 11 | 其余拒绝 | `department-mismatch` |

`decide()` 是 `decide_trace()` 丢掉轨迹的薄壳——**判定逻辑只有一份**，页面上的"第 4 步命中"
与检索里真的被拦下，是同一行代码。

## 5. 判定怎么变成 SQL（`perm/scope.py::Scope.clause`）

```sql
-- 非管理员
(  visibility='company'
OR (visibility='dept'  AND department_code IN (:dept_codes))
OR (visibility='private' AND owner_id = :uid)
OR id = ANY(:allow_ids) )
AND ( sensitivity <= :ceiling OR id = ANY(:allow_ids) )
AND id NOT IN (:deny_ids)
```

三处刻意：

- **空集合不拼条件**：`= ANY('{}')` 要显式类型，拼成假条件更容易写错；空就整段不出现。
- **父号/子号**：`path` 比较用 `path + '/%'`，不能用 `LIKE path || '%'`——`/eng2` 会被 `/eng` 吞进子树。
- **与 `decide()` 等价**是硬约束：列表用 SQL、检索用 SQL、页面解释用 `decide()`，
  三者算出来的人数必须一样。验收时逐个账号对过：`/api/docs` 的条数 = 权限矩阵的 `visible` 数。

## 6. 接在哪几个地方

| 入口 | 改动 | 效果 |
|---|---|---|
| `rag._load_ready_chunks` / `_gate_hit` / `_load_light_chunks` | 加 `scope` 参数拼 WHERE | 候选池从 SQL 起就是"这个人的池子" |
| `rag._multi_route` | 全池加载时带 `scope` | 图谱/Wiki 给的 chunk 不在池里就丢，不另写一套权限 |
| `/api/chat`（流式问答） | `rag.retrieve(..., scope=perm.scope_for(user))` | 检索来源、引用都受控 |
| `/api/docs` 列表 | 与检索同一个 `Scope` | 以前列表按 owner、检索按全库，两套口径能对不上 |
| `/api/docs/upload` | 落库写 `department_code / visibility / sensitivity`；`viewer` 403 | 文档归属在写入时确定 |
| `/api/mcp/rpc` | 检索工具带 `scope` | 外部客户端拿到的也是本部门结果 |
| `/api/kg/*` | 画布/详情按可见 id 收窄，越权返回 404 | 不会出现"看得见节点、点进去 403" |
| `/api/runtime/cache-demo` | key 带 `role + dept + visible_depts + grant_version` | 两个部门不会共用同一份缓存 |

> 为什么越权返回 404 而不是 403：403 等于确认"这篇存在"。文档不存在与没权限，对外应当同形。

## 7. 演示数据（`perm/seed_demo.py`，口令统一 `demo123`）

| 账号 | 部门 / 角色 | 可见 | 用来证明 |
|---|---|---|---|
| `demo_legal` | 合同法务部 / user | 10/26 | 部门内可见 + 一条 conf 级授权放行 + 一篇私有附件（本人） |
| `demo_legal2` | 合同法务部 / user | 8/26 | **同部门同角色**，只少那条授权 → 差 2 篇 |
| `demo_eng` | 工程技术部 / dept_admin | 14/26 | 本部门 5 + 子部门（质量安全）5，子树生效 |
| `demo_qa` | 质量安全部 / user | 10/26 | 同部门 5 + 检测报告（conf，靠授权） |
| `demo_qa_view` | 质量安全部 / viewer | 9/26 | 同部门、同样有部门授权，但上限 1 → 检测报告仍看不见；不能上传 |
| `demo_proc` | 采购物资部 / user | 7/26 | 自己部门 3 篇 + 1 篇被**显式拒绝**（供应商回避） |
| `demo_hq` | 行政人事部 / user | 5/26 | 制度类多为全公司可见，跨部门也读得到 |

文档侧的刻意安排：`施工总承包合同`（8,650 万）与`主体结构实体检测报告`是 conf(3)；
`附件3 工程量清单汇总表`私有给张岚；四份制度/纪要是 `company`；其余按目录落到五个部门。

重放：`POST /api/perm/seed`（admin），或页面右上"重放演示数据"。幂等。

## 8. 真实验收记录（2026-12-13）

| 断言 | 结果 |
|---|---|
| 七个账号的 `/api/docs` 条数 = 权限矩阵 `visible` | 7 / 8 / 10 / 10 / 9 / 14 / 5，逐一相等 |
| `/api/kg/canvas?scope=demo` 的节点数 | 同上；admin 26 |
| 同一问题按三个账号检索 | 池子完全不同：法务拿到合同、采购拿到验收单、质量拿到规范 |
| 越权取详情 | `404`（法务取采购部文档） |
| viewer 上传 | `403 当前角色只读，不能上传或修改` |
| 普通用户上传落库 | `department_code=proc, visibility=dept, sensitivity=1` |
| 缓存 key | `demo_proc` 与 `demo_legal` 不同 key，`permission_filter.identity.dept_code` 各自正确 |

`search_debug` 的"可检索分块数"也带 `scope`：页面说 3221 条、实际只搜 400 条，
排障会往错的方向查——这个数必须是**这个人的池子**。

## 9. 已知边界

- **逐段/逐行权限未做**：`acl_grants.scope` 预留了 `document`，`chunk` 级只在全量模型里设计过；
- **MCP 走登录用户**，没有独立的服务账号：外部客户端用谁的 token 就是谁的权限（这是刻意的）；
- **部门树两级**：够演示，生产要支持多层时把 `path` 前缀比较换成递归 CTE 或 ltree；
- **没有租户层**：单组织部署；多租户要回到 `permission-model.md` 的 `tenant_id` 方案；
- **镜像未重建**：本轮仍用 `docker commit` 固化代码（Docker 构建受本机代理影响），
  `docker compose build` 恢复后应重跑一次，确认 Dockerfile 路径能带上 `webapp/perm/`。

## 10. 面试讲法（30 秒）

> 权限我没做成"管理员全见、其他人只能看自己传的"，那是假权限。
> 现在是部门 × 角色 × 敏感度 × 显式授权四层，11 条规则固定顺序，判定只有一个纯函数，
> 检索时权限是候选池的 SQL 条件——**先过滤再召回**，不是召回完再打码。
> 页面能按任意账号回放它能看见什么、每篇卡在第几步；七个账号的数字我都对过，
> 列表条数和判定结果一致。
