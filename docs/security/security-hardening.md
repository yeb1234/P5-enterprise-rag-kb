# 安全加固：从「能跑」到「跑飞了也不出事」

> 一句话：把四类风险各自关进一个可验证的闸里——代码执行进沙盒、容器吃资源有上限、Agent 跑飞有步数闸、数据库不用 superuser。

这份文档只写**已经落地并实测过的**东西。没做的单列在最后一节，不混进来充数。

## 一、隔离执行：Agent 写的代码不碰宿主

**一句话**：webapp 不挂 docker socket，代码执行交给一个独立服务，由它起一次性受限容器。

信任边界两级，缺一不可：

```
webapp  --HTTP POST /run-->  kb-sandbox  --docker run-->  一次性容器
（无 socket）                （唯一挂 socket）            （无网/只读/nobody/限资源）
```

为什么不给 webapp 直接挂 socket：那等于把宿主 root 交给应用进程，一次模板注入就能逃逸到整台机器。拆成独立进程后，webapp 能做的只有「递一段代码」，改不了镜像、改不了资源上限、改不了命令行。

| 维度 | 手段 | 挡住什么 | 实测结果 |
|---|---|---|---|
| 网络 | `network_mode=none` | 数据外传、打内网、拉 payload | `URLError: Temporary failure in name resolution` |
| 文件系统 | `read_only` + tmpfs `/tmp`（noexec,nosuid） | 篡改镜像、写宿主 | 写 `/etc/passwd` → `PermissionError` |
| 权限 | `user=65534:65534` + `cap_drop=ALL` | root 提权、改系统文件 | 同上 |
| 提权 | `security_opt=no-new-privileges` | setuid 逃逸 | — |
| 进程 | `pids_limit=64` | fork bomb | 起 200 个进程 → 第 65 个起 `BlockingIOError` |
| 内存 | `mem_limit=memswap_limit=256m` | OOM 拖垮宿主 | 申请 400MB → `OOMKilled=true, exit=137` |
| CPU | `nano_cpus=0.5e9` | 单任务吃满整机 | — |
| 时间 | 外层硬超时 + `container.kill()` | 死循环 | 3s 超时 → `timed_out=true, exit=137` |

三条额外的设计取舍：

1. **不挂任何宿主目录**。代码通过 argv 传给容器内 `python -c`，不落盘、无挂载点。最初用「临时目录 + 只读挂载」，但沙盒服务自己也在容器里，它 `mkdtemp()` 的路径拿去 `docker run -v` 会被宿主当宿主路径，容器里就是一个空目录（实测报 `can't open file '/work/main.py'`）。`-c` 反而更干净，20KB 上限远低于 ARG_MAX。
2. **不用 `--rm`**。容器一退出就被删，后面取不到 `ExitCode` 和 `OOMKilled`；改成 finally 里手动 `docker rm -f`。
3. **不降级**。沙盒不可用时 `SandboxUnavailable` 直接拒绝调用，**绝不回落到本地 `exec`**——那等于把隔离整个绕过去。

工具层接入：`python_interpreter`，`side_effect=destructive`、`requires_approval=true`、`required_capability={code:exec}`。能力位只给 admin，user 拿不到（实测 `capabilities_for({'role':'user'})` 不含）。

## 二、资源闸：单点跑飞不拖垮整机

**一句话**：每个容器都有内存、CPU、进程数上限，超了死的是那个容器，不是整台机器。

| 服务 | 内存 | CPU | 进程数 | 为什么是这个值 |
|---|---|---|---|---|
| `webapp` | 2g | 2.0 | 512 | HTTP + 检索，峰值在向量查询 |
| `worker` | 3g | 2.0 | 1024 | `-c 4` 四个子进程同时解析大文件，要留够 |
| `kb-sandbox` | 256m | 0.5 | 128 | 它只做 HTTP 转发 + docker API 调用，不在自己进程里跑用户代码 |
| 沙盒执行容器 | 256m | 0.5 | 64 | 见上一节 |

这些是**经验上限**，不是压测结论——没有做阶梯压测去找拐点，写在这里免得被当成精确值。`mem_limit` 与 `memswap_limit` 取同值，否则超限时会去吃 swap，机器变慢但没人死，更难排查。

worker 超限的好处是隔离失效面：内核 kill 掉的是 worker，webapp 还能正常应答，任务可重投。

## 三、跑飞闸：步数与循环

**一句话**：两道闸，都在烧完钱之前拦——`recursion_limit` 数总步数，节点重复检测认出原地打转。

```python
MAX_STEPS_DEFAULT = 12   # 正常 7 步，加一次改写 9 步，留 3 步余量
LOOP_REPEAT_MAX = 3      # 同一节点出现超过 3 次判为循环
```

**为什么两道都要**：`recursion_limit` 只数总步数，挡不住「A→B→A→B」这种短循环一路走到上限才停；重复检测能更早认出打转。

实现上：
- `Runner._cfg()` 把 `recursion_limit` 写进每次 `invoke`，`GraphRecursionError` 被捕获并转成 `status="failed"` 的结构化结果，**不往上抛**——抛异常会让每个调用方各自 try/except，总有一处忘了接就成 500。
- `Runner._to_result()` 里再复核一遍 `steps`：步数超限、或某节点重复超阈值，把状态改写成 `failed` 并记 `error`。异常路径（节点自己吞了异常继续往下走）可能绕过 `recursion_limit` 却仍留下超量 steps，这道后置检查兜住它。
- 上限可用 `AGENTFLOW_MAX_STEPS` 覆盖，配错退回默认值而不是起不来。

**和成本配额的关系**：这两道闸管「一次运行烧多少步」，`budgets` 表管「一段时间烧多少钱」，`rate_rules` 管「单位时间打多少次」——三层各管一个维度，不是同一个东西。

## 四、密钥与最小权限

**一句话**：密钥只走环境变量，数据库应用账号不是 superuser，工具按能力位授权。

### 4.1 密钥

- `.env` 在 `.gitignore:1`，从不入库；
- 容器不把 key 写进镜像，由 compose 从 `.env` 做变量替换注入；
- **踩到过一处反模式并修掉**：`docker-compose.showcase.yml` 第 66/136 行原本硬编码 `postgresql://kb:kb_demo_only@...`，`.env` 里改的值被这行覆盖——这本身就是「密码进代码库」的实例。已改成 `${WEBAPP_DATABASE_URL_INTERNAL:-...}`。

### 4.2 数据库最小权限

改造前是标准反模式：应用连库直接用 `kb`，实测 `rolsuper=t, createrole=t, createdb=t`。

改造后 `kb_app`：`rolsuper=false, rolcreatedb=false, rolcreaterole=false, rolcanlogin=true`。脚本是 `scripts/pg_app_role.sql`（幂等，可重跑）。

踩了三个坑，都写进脚本注释了：

1. **`DO $$` 块里 psql 变量 `:'app_password'` 不展开** → 改用 `SELECT 'CREATE ROLE ...' WHERE NOT EXISTS ... \gexec`。
2. **只给 DML 会让 `init_db()` 崩**：`CREATE INDEX IF NOT EXISTS` 在索引已存在时虽然不重建，PG 仍要求执行者是表 owner，报 `must be owner of table documents`。处置是把 31 张 public 表 + 序列的 owner 转给 `kb_app`。
3. **测试要建临时 schema**，只给 `CONNECT` 不够，还要 `GRANT CREATE ON DATABASE kb`。这比 `CREATEDB` 弱（建不了库），但确实允许建 schema。

**已知取舍**：转 owner 后 `kb_app` 具备 `ALTER/DROP` 能力，严格说不算「只能读写数据」。相比 superuser 已收掉建库、建角色、跨库、改 `pg_catalog`。要彻底得把 DDL 从 `init_db()` 拆到独立迁移、由 `kb` 执行、应用连 CREATE 都不给——**这一步没做**，见第六节。

### 4.3 工具按能力位授权

- `toolregistry.py` 用 capability 而非 role 判权，`side_effect` 四级（none/read/write/destructive），write 与 destructive 强制审批；
- 新增 `CAP_CODE_EXEC = "code:exec"` 进 `ALL_CAPABILITIES`，admin 通过 ALL 获得，user 不获得；
- per-client scope（P2 的 MCP 多客户端）保持独立，不因为加了新能力位而放宽。

## 五、验收记录

本机实测，全部在容器化之后跑（不是本机 venv 跑的那种「看起来对」）：

| 项 | 命令/方式 | 结果 |
|---|---|---|
| 沙盒服务健康 | `docker ps` | `kb-sandbox Up (healthy) 8899/tcp`（无宿主端口映射） |
| 服务发现 | webapp 容器内请求 `http://kb-sandbox:8899/health` | `{'ok': True, 'docker': '29.9.3'}` |
| 六类隔离 | 逐条 POST `/run` | 见第一节表格，全部符合预期 |
| 无残留容器 | `docker ps -a --filter name=kbsbx` | 空 |
| 端到端 | 容器内调 `_python_interpreter` | `{"ok": true, "stdout": "4950\n"}` |
| 资源限制生效 | `docker inspect` | webapp 2G/2cpu/512pids，worker 3G/2cpu/1024pids，sandbox 256M/0.5cpu/128pids |
| 能力位 | 容器内 `capabilities_for` | admin 含 `code:exec`，user 不含 |
| 步数闸 | `pytest agent/graphs/agentflow/tests/test_step_guard.py` | 8 passed |
| 回归 | 三个目录全量 | **408 passed in 27.85s** |

## 六、边界与未做

诚实列出来，免得被当成「已经彻底安全」：

- **共享内核**：这是容器不是 microVM，内核 0day 能穿透。要更强隔离得换 gVisor / Firecracker。用户已明确选「自建 Docker，不接 E2B」，这是接受的残余风险。
- **socket 即信任**：`kb-sandbox` 挂着 docker.sock，它自己有漏洞就等于宿主沦陷。所以它的镜像只装 3 个依赖（fastapi/uvicorn/docker）、不装编译器、不装 curl。
- **沙盒服务无鉴权**：只绑 `127.0.0.1` 与容器网络。跨机使用必须先加 token，**没加**。
- **argv 可见**：代码以参数形式存在于容器进程 argv 里，同机 root 可见。本场景不传密钥，可接受。
- **DDL 没拆**：`kb_app` 仍是表 owner，能 ALTER/DROP。彻底方案是迁移独立化，**没做**。
- **Langfuse 库还在用 superuser**：`LANGFUSE_DATABASE_URL` 仍指向 `kb`，要不要单独建 `langfuse_app` 未定。
- **没有阶梯压测**：资源上限是经验值，没跑压力测试找拐点。
