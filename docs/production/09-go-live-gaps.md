# 09 · 上线差距清单：每一项具体怎么搞

编制：2026-11-30 ｜ 代码基线：`feat/manufacturing-fde`，`v1.7.3`
定位：**操作单**，不是路线图。`07-remaining-work.md` 回答「哪些没做、为什么不做」，
本文回答「**要做的话，具体改哪个文件、跑什么命令、拿什么数字验收**」。

> 口径：三态照旧 —— **已落地**（代码在跑且有实测）/ **半成品**（能跑但只在演示条件成立）/ **未做**（一行没有）。
> 凡写「估算」的是工时，不是承诺；凡写「待测」的是**现在没有数字**，别在评审里当结论说。

---

## 0. 先划线：这些已经不该再算差距

每次讲缺口前先排掉已完成的，否则会被一句「这不是做了吗」打断。

| 能力 | 代码/证据 | 结论 |
|---|---|---|
| pgvector 主链路召回 | `backend/webapp/rag.py:439` 一条 SQL 做候选筛选（`d.status='ready'`）+ HNSW 余弦排序；143 候选 69.45ms → 2.18ms | 已落地（Milvus 退为对照）。**注意这条 SQL 不含权限过滤，权限是 G12** |
| 解析队列 Celery + Redis | `backend/webapp/queue.py`：`celery` 为主、Redis 不通时显式降级 `inline`，`get_busy_state()` 带 `backend` | **已落地（v1.7.0）**，07 / 01 的「只设计」已同步修正 |
| 多副本限流 | `backend/webapp/ratelimit_dist.py`：单次 `EVAL` 的 zset 滑动窗口；真 Redis 实测 2 副本放大 2.0× → 1.0× | 已落地 |
| MCP 业务工具层 | `backend/webapp/routers_mcp.py` + `backend/webapp/toolregistry.py`，8 个工具、能力位、副作用分级、审批闸 | 已落地 |
| 工具调用埋点 | `toolregistry.execute()` 统一 `tool.{name}` span，已有 6 个工具实跑样本 | 已落地（2 个工具无样本） |
| PII 三出口 + 输出流式闸 | `agent/harness/guardrails/`；运行时实测见 `docs/content-safety/03-runtime-verification.md` | 已落地（规则级） |
| 提示词版本化 | 13 段提示词入库、发布/回滚/渲染 | 已落地 |
| Langfuse 自托管 v4 | `docker-compose.langfuse.yml`；v4 迁移与埋点覆盖见 `docs/reports/observability/langfuse-health-and-coverage-2026-11-30.md` | 已落地 |
| CI | `.github/workflows/ci.yml`，push/PR 跑 `webapp` + `guardrails` | 已落地 |
| 数据库最小权限 | `scripts/pg_app_role.sql`，`kb_app` 角色 | 已落地（需确认生产用它） |

---

## 1. 差距总表

| # | 差距 | 现状 | 上线为什么阻断 | 验收数字 | 估算 |
|---|---|---|---|---|---|
| G1 | 并发闸 / 指标 / 台账仍是进程内状态 | 半成品 | 多副本后并发上限 ×N、指标各算各的、配额算不准 | 2 副本合计计数误差 0 | 2–3 天 |
| G2 | Prometheus / 告警没真接 | 未做 | 出事只能等用户投诉 | 停库 1 分钟内收到告警 | 1–2 天 |
| G3 | 备份与恢复演练 | 未做 | 没演练过的备份等于没有 | 删库到恢复 ≤ 30 分钟且数据一致 | 1 天 |
| G4 | 入口层：网关与 TLS | 半成品 | 现在只有 HTTP，且网关指向另一套栈 | HTTPS 可达、SSE 不退化 | 1–2 天 |
| G5 | 密钥与宿主权限 | 半成品 | `.env` 明文 + 沙盒挂 `docker.sock` | 仓库无明文、沙盒无 socket | 1–2 天 |
| G6 | 上传与资源边界 | 位置错了：有全局 10MB 请求体闸，缺单文档上限与类型白名单 | 20MB 正常 PDF 被误杀，chunked 上传又能无限写 | 超限 413、类型不符 415、20MB 正常通过 | 0.5–1 天 |
| G7 | 容量标定与阈值 | 未做 | 不知道单机能扛多少、阈值全是拍的 | P95 曲线 + 拐点 + 三档阈值 | 2 天 |
| G8 | 数据保留与磁盘治理 | 未做 | 日志/事件表/原文无限涨 | 100 天前数据清理后为 0 | 1 天 |
| G9 | Celery 可靠性参数 | 参数已配齐，缺 DLQ / 幂等键 / kill 演练 | 重启/杀 worker 会丢任务或重复解析 | kill -9 后任务不丢不重 | 1 天 |
| G10 | 健康检查与优雅停机 | 未做 | 滚动发布必然掉请求 | 停库 ready=503、live=200 | 0.5 天 |
| G11 | SSO / OIDC | 未做 | 对外多用户只能发本地账号 | IdP 登录可回跳 | 2–3 天 |
| G12 | 权限：文档级与段落级 | 只设计（实际连文档级都没有：检索只筛 `status='ready'`） | 只要客户要求「同一文档内分级」就挡死；多部门共用实例时升级为 P1 | 两个部门账号返回的 chunk 集合不相交 | 3 天（文档级 1 天 + 段落级 2 天） |
| G13 | 标注集与质量数值 | 未做 | 表格 F1 / 校准曲线只有定义没有数 | 有真值与置信区间 | 3–5 天 |
| G14 | 无障碍走查 | 未做 | 政企采购常见硬指标 | 读屏走查记录 | 0.5 天 |
| G15 | Milvus 接入与命名口径 | 预留位（`vectorstore.py` 空壳 + 6 步清单已写好）；旧 ORM 只在 `backend/` | 不阻断：8765 链路走 pgvector，`milvus` 只是可选后端 | 接入后 pg 与 milvus top-10 一致率 ≥ 99% | 2 天 |
| G16 | 按 token 的 TPM 限流 | 半成品（Lua 与接口已支持 `cost`，`:214` 调用点没传） | 长文用户能把配额吃光 | 连发长文第 N 条收到 429，`usage_events` 有真实 token | 1–2 天 |

**排序原则**：G1–G6 是「不做就不能对外」，G7–G11 是「上线前应该有」，G12–G16 是「可以带着债上线」。

---

## 2. P0：不做不能对外

### G1 多副本下的状态一致性

**现状（半成品）**

- 并发闸：`backend/webapp/main.py:73` `MAX_INFLIGHT`，`:317` 用 `asyncio.Semaphore` —— **只在当前进程有效**，N 副本 = 上限 ×N。
- 指标：`backend/webapp/main.py:122` `_METRICS_LOCK` + 模块级 dict，`--workers N` 时每个 worker 各算各的，Prometheus 抓到谁算谁。
- 台账：`backend/webapp/observability.py:331` 写 `rate_hits`，多副本各写各库，汇总口径没定。

**为什么阻断**：限流器已经用 Redis 修成共享窗口了，并发闸没修 —— 这是同一类 bug 修了一半。对外承诺「每用户 N 并发」时，实际是 N×副本数。

**怎么做**

1. **并发闸改 Redis 计数器**（不是滑动窗口：并发是「同时持有」，不是「单位时间次数」）。
   新建 `backend/webapp/inflight_dist.py`：

   ```python
   # 伪代码，重在语义
   def acquire(key: str, limit: int, ttl_s: int = 60) -> bool:
       n = redis.incr(key)
       if n == 1:
           redis.expire(key, ttl_s)      # 兜底：进程崩了不永久占坑
       if n > limit:
           redis.decr(key)               # 超限必须立刻还回去
           return False
       return True

   def release(key: str) -> None:
       redis.decr(key)                   # finally 里调用
   ```

   在 `backend/webapp/main.py` 的 `gateway_guard` 里替换 `_inflight_semaphore()`：
   `try/finally` 保证异常与客户端断线都释放；Redis 不可用时**回落到进程内 Semaphore**（与限流的降级策略一致，不要直接 503）。

2. **指标改 multiprocess**。
   - `requirements.txt` 加 `prometheus_client`；
   - 把 `_METRIC_REQUESTS` / `_METRIC_DURATION` 换成 `Counter` / `Histogram`（保留现有指标名，告警规则不用改）；
   - 启动前 `export PROMETHEUS_MULTIPROC_DIR=/tmp/prom`，`/metrics` 改用
     `MultiProcessCollector(REGISTRY)` + `generate_latest()`；
   - 单副本时保留现在的文本渲染路径做回滚开关（`WEBAPP_METRICS_MODE=multiproc|inproc`）。

3. **`rate_hits` 台账**：加 `replica_id` 列（`ALTER TABLE rate_hits ADD COLUMN replica_id text`），
   写入时带 `HOSTNAME`；查询按 `(window_start, dimension, key)` 去重求和。
   更省事的做法：只让 leader 副本写（Redis 选主），其余只读 —— 但会丢「非 leader 上的命中」，不推荐。

**验收**

- 2 副本 × 各 100 请求：`sum(rate(kb_http_requests_total[1m]))` 与实际请求数误差 0；
- `MAX_INFLIGHT=8`，压 32 并发：放行峰值 ≤ 8，其余 429；
- 同一用户 2 副本各打 10 次、limit=10：总放行 = 10，不是 20。

---

### G2 把监控真正接上

**现状（未做）**：`/metrics` 是合规的 Prometheus 文本格式（`backend/webapp/main.py:186` 起，含 HELP/TYPE 与零值预置），
`docs/production/monitoring/alerts.yml` 有 8 条规则，但**没有 Prometheus、没有 Alertmanager、没有 Grafana**，
所有告警从未触发过。

**为什么阻断**：指标只被「写出来」不算可观测；没有抓取与路由，故障仍然靠人发现。

**怎么做**

1. 新建 `deploy/monitoring/docker-compose.monitoring.yml`：`prometheus` + `alertmanager` + `grafana`，全部只绑 `127.0.0.1`。
2. `deploy/monitoring/prometheus.yml`：

   ```yaml
   scrape_configs:
     - job_name: kb-webapp
       metrics_path: /metrics
       static_configs:
         - targets: ["webapp:8765"]        # 多副本时每个副本一个 target
     - job_name: langfuse
       static_configs:
         - targets: ["langfuse-web:3000"]  # 若开了 /api/public/metrics
   ```

3. 把现有 `docs/production/monitoring/alerts.yml` 挂进 `rule_files`；`alertmanager.yml` 配一条 webhook
   （飞书机器人 / 邮件二选一，先通一条链路即可）。
4. Grafana 只做三块面板：QPS、P95（`kb_http_request_duration_seconds_bucket`）、5xx 率；
   加一块「队列积压 + 预算消耗」。
5. 关键坑：多副本时**每个副本单独 target**，否则 `up` 只反映一个进程；等 G1 的 multiprocess 做完再合成一个 target。

**验收**

- `docker stop p5-kb-infra-postgres-1` → 1 分钟内 `PgDown`/`TargetDown` 告警进入 firing，恢复后自动 resolved；
- 人造 10 个 500 → 5xx 率面板在 1 个抓取周期内跳起；
- 告警能到人（webhook 有回执截图），不是只停在 Prometheus 页面。

---

### G3 备份与恢复演练（唯一「不做就是欠账」的一项）

**现状（未做）**：`docs/production/05-backup-dr.md` 是教程与方案，`scripts/` 下**没有备份脚本**；
`07` 里写的「有脚本没跑」不准确 —— 是**连脚本都还没有**。RTO / RPO 没有任何数字。

**为什么阻断**：备份的价值只在恢复成功那一刻成立；没演练过的备份，故障时大概率是坏的。

**怎么做**

1. `scripts/backup/pg_backup.sh`：

   ```bash
   set -euo pipefail
   TS=$(date +%Y%m%d-%H%M)
   OUT=/backup/pg/kb-$TS.dump
   pg_dump -Fc -d "$WEBAPP_DATABASE_URL" -f "$OUT"
   pg_restore --list "$OUT" >/dev/null          # 立刻自检，坏文件当场发现
   find /backup/pg -name 'kb-*.dump' -mtime +7 -delete
   ```

   Langfuse 的元数据库单独一份（`-d langfuse`），不要和业务库混在一个 dump 里。
2. 对象与事件：`mc mirror --overwrite local/langfuse /backup/minio/langfuse`；
   ClickHouse 用 `BACKUP DATABASE default TO Disk('backups','ch-<ts>.zip')`（需在 `config.d` 里先声明 disk），
   或直接用 `clickhouse-backup` 镜像。
3. `scripts/backup/restore_drill.sh`：起一个临时 PG 容器 → `pg_restore` → 把 `verify_infra.py --pg-dsn` 指向它 →
   记录「从有备份到 `INFRA_READY`」的墙钟时间，写进 `docs/production/05` 的演练表。
4. 调度：`systemd timer` 或宿主机 `cron`，每日 02:00；失败要发 G2 的 webhook。
5. 分两档：**先做每日全备 + 演练**（本文要求）；WAL 归档做 PITR 是第二档，别一上来就做。

**验收**

- 真删一次库（或用临时库模拟）：从备份恢复到 `verify_infra.py` 输出 `INFRA_READY`，**RTO 有分钟数**；
- 20 张表行数一致，`created_at` 仍是 `timestamptz`；
- 备份文件能在**另一台机器**上恢复（不是同机同目录，否则等于没备）。

---

### G4 入口层：网关对齐 + TLS

**现状（半成品）**：`infra/nginx/nginx.conf` 反代的是 `api:8000` + `frontend:80`（`docker-compose.yml` 那套骨架），
而真正在跑的业务是 `docker-compose.showcase.yml` 里的 `webapp:8765` / `showcase:8767`。
也就是说：**网关配置与线上服务不是同一套**，且只监听 80、无 TLS。

**为什么阻断**：对外必须只有 443；SSE 经过错误的反代会出现「回答卡住不吐字」。

**怎么做**

1. 选一套上线栈：以 `webapp` 为业务面（8765），`showcase` 可不对外。新建 `deploy/prod/docker-compose.prod.yml`。
2. 二选一：
   - **Caddy（推荐，自动证书）**：`reverse_proxy webapp:8765`，3 行拿到 HTTPS + 自动续期；
   - **Nginx + certbot**：`listen 443 ssl http2`，`ssl_certificate`/`ssl_certificate_key`，
     `return 301 https://$host$request_uri` 放 80，`ssl_protocols TLSv1.2 TLSv1.3`。
3. 必须保留的四条（现有 `nginx.conf` 已有，别在重写时丢）：SSE 关缓冲 `proxy_buffering off`、
   `proxy_read_timeout 3600s`、`client_max_body_size`、安全响应头。
4. 只暴露 443：容器端口继续绑 `127.0.0.1`，公网只进网关。
5. 健康检查上游用 `/health/ready`（见 G10），不要用 `/`。

**验收**

- `curl -I http://<域名>` → 301 到 https；TLS 评级 A（`testssl.sh` 或 SSL Labs）；
- 流式问答首字延迟与直连 8765 相差 < 100ms；
- 上传 100MB 文件按预期被接受或被 413 拒绝，不是超时挂死。

---

### G5 密钥与宿主权限

**现状（半成品）**

- `.env` 在部署机明文（5308 字节），但**没有入库**：`.gitignore` 第 1 行已覆盖，
  `git log --all -- .env` 为空，`git ls-files` 也不含它。所以风险不是「泄进 git」，而是
  **磁盘明文 + 口令强度 + 轮换**；演示默认值 `kb_demo_only` 在 44 个文件里出现（含 compose 默认值与 README），
  属于「不改就上生产」的口令债。
- Langfuse 的 `SALT` / `ENCRYPTION_KEY` 在 `docker-compose.langfuse.yml` 环境里以变量注入。
- 沙盒容器 `docker-compose.showcase.yml` 把 `/var/run/docker.sock` 挂进去 —— **这是宿主 root 等价权限**，
  一旦沙盒服务被 SSRF 或代码执行打穿，等于整台机器失守。

**为什么阻断**：前者是「口令泄露即全库泄露」，后者是「演示用的便利，上生产就是后门」。

**怎么做**

1. 口令托管，三选一（按成本从低到高）：
   - **Docker secrets**（最小可行）：`secrets:` 挂文件，代码读 `*_FILE` 环境变量；
   - **SOPS + age**：加密后的 `.env.enc` 进仓库，部署时解密；
   - **Vault / 云 KMS**：有现成基础设施才选。
2. 生产连库用 `kb_app`（`scripts/pg_app_role.sql` 已建），不要用超级用户 `kb`；
   `REVOKE` 掉 `CREATE` 权限，只留 `SELECT/INSERT/UPDATE/DELETE` 与序列。
3. Langfuse 项目 key 分环境（dev/prod 两个 project），轮换周期 90 天；`LANGFUSE_PAYLOADS=0` 保持关闭。
4. 沙盒去掉 `docker.sock`，三条路：
   - **A（推荐）**：沙盒执行迁移到独立节点，宿主不挂 socket，只暴露 HTTP；
   - **B**：改用 `docker-socket-proxy`，只放行 `POST /containers/create|start|kill|delete`，其余 403；
   - **C**：换 gVisor（`runsc`）或 Firecracker，隔离等级更高但改造量大。
   无论哪条，容器侧参数（`mem_limit 256m`、`cpus 0.5`、`pids_limit 128`、无网络）保持不变。
5. 顺手两条 CI 检查（现在都没有）：
   - `git ls-files --error-unmatch .env` 必须失败（防止哪天误提交）；
   - `git grep -nE 'sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|BEGIN (RSA|PRIVATE) KEY'` 必须 0 命中。
   注意别把 `kb_demo_only` 写成 0 命中——它是 44 个文件里的演示默认值，先按第 1 条换成真口令来源，再谈清零。

**验收**

- 仓库与 compose 里搜不到真实密钥（`.env` 本就不在 git 里，示例文件除外）；
- 生产库口令不再是 `kb_demo_only`，且 `git grep kb_demo_only -- 'docker-compose*.yml'` 只剩示例默认值或为 0；
- 改造后 `docker exec kb-sandbox ls /var/run/docker.sock` 不存在，但 `python_interpreter` 工具仍能跑通一个算式；
- 轮换一次密钥，服务无需改代码即可重启生效。

---

### G6 上传与资源边界

**现状（限制位置错了，不是没有）**

- `backend/webapp/main.py:77` 有全局闸 `MAX_BODY_BYTES`（默认 **10MB**，`WEBAPP_MAX_BODY_BYTES` 可调），
  `_apply_guards` 只读 `Content-Length`，超了返回 413。副作用是：**一份 20MB 的正常 PDF 会被误杀**。
- `backend/webapp/routers_docs.py:24 upload()` 本身**不限大小、不限类型**：按 256KB 分块直写磁盘
  （`while chunk := file.file.read(...)`），循环里累计了 `size` 但从不校验。
  所以 chunked 上传（无 `Content-Length`）能绕过 10MB 闸，一直写到磁盘满。
- nginx 的 `client_max_body_size 64m` 在另一套栈里，当前业务入口（8765 直连）用不到。
- 分片上传与 2GB 上限**实现在 `backend/`**（`backend/app/core/config.py:81` `MAX_UPLOAD_SIZE_MB=2048`、
  `backend/app/services/upload.py:52`），那是另一套 FastAPI 骨架，不在 8765 这条链路上；
  而 `README.md:36` 把「分片上传、断点续传、秒传去重」写成当前功能，属文档口径漂移（同 G9 的口径问题）。

**为什么阻断**：现在的行为两头都不对 —— 正常大文件被 413 挡掉，绕过闸的上传又能把磁盘写满。
上线后这两件事都会发生，且都很难向客户解释。

**怎么做**

1. 定两个数，别混：**单文档上限** `WEBAPP_MAX_UPLOAD_MB=200`、**全局请求体上限**维持 10MB 但按路由豁免上传接口
   （或把全局抬到 210MB，二选一，只留一个真相）。改 `_apply_guards` 时把豁免路径写成常量，便于测试断言。
2. `upload()` 的读循环里加 `if size > limit: 删半文件 + return 413`；不要只在循环前看 `Content-Length`，
   因为 chunked 没有这个头。
3. 扩展名与 MIME 白名单（`pdf/docx/xlsx/png/jpg`），不在白名单 415；不只信 `Content-Type`，读文件头魔数复核。
4. 解压类文件（若后续支持 zip）限制解压后总大小与文件数，防压缩炸弹。
5. 解析超时不用在 Web 侧加：任务投递后立即返回，Celery 侧已有 1800s 硬超时 / 1500s 软超时（见 G9）。
6. 网关层 `client_max_body_size` 作为最后一道兜底（上了 G4 的网关之后才生效）。

**验收**

- 上传 250MB → 413，且 `blobs/` 下不留半文件；
- 上传 **20MB** PDF → 正常入队（当前会被 10MB 全局闸误杀，这是本条要修的核心行为）；
- 上传 `.exe` → 415；chunked 伪造上传 300MB → 413 而不是写满磁盘。

---

## 3. P1：上线前应该有

### G7 容量标定与阈值

**现状（未做）**：`scripts/loadtest.py` 存在，只做过本机连通性抽样；`MAX_INFLIGHT=32`、`rerank_depth=20`、
`top_k=5` 都是经验值，没被压测校准。

**怎么做**

1. **分层注入**，不要混压：只检索（`/api/search`）、只上传（小文件）、只问答（SSE 到首字即断）。
2. 每层跑 4 档并发（1/4/8/16），每档 3 分钟，记录 RPS、P50/P95/P99、错误率、CPU/内存。
3. 找 P99 斜率突变点（不是均值），得到「单机安全并发」；据此定 `MAX_INFLIGHT`（安全并发 × 0.7）。
4. 单独测外部依赖：嵌入与重排的 P95、网关 429 比例 —— 这两项通常先于数据库成为瓶颈。
5. 把结论写回 `docs/production/02-load-testing.md`，本文只登记数字。

**验收**：三张表 + 一句话「单机 8 并发下问答 P95 = X ms，16 并发出现拐点，故 `MAX_INFLIGHT=12`」。

### G8 数据保留与磁盘治理

**现状（未做）**：业务库没有清理任务；`usage_events` / `audit_logs` / `safety_events` / `rate_hits` 只增不减；
原文落在 `blobs/`，也没有生命周期。Langfuse 侧只有 v3 遗留表（`traces` / `observations`）带 30 天 TTL，
**v4 实际在写的 `events_core` / `events_full` 没有 TTL**（`system.tables.engine_full` 实测不含 TTL 子句），
所以「Langfuse 会自动清」这句话不成立；PG 元数据同样没有清理策略。

**怎么做**

1. 定三条保留线：审计类 180 天、事件/指标类 90 天、会话与问答 365 天（按客户合规要求可改）。
2. 用 PG 分区表（`PARTITION BY RANGE (ts)`）+ 定时 `DROP PARTITION`，比 `DELETE` 快且不膨胀。
3. 原文与缩略图按 `documents.created_at` 做对象生命周期；软删文档 30 天后物理删除。
4. Langfuse 用官方 data-retention 队列配置保留天数，不要手删 ClickHouse；若队列不可用，
   再对 `events_core` 补 `ALTER TABLE ... MODIFY TTL start_time + INTERVAL 90 DAY`（改前确认版本升级不会覆盖该 DDL）。
5. 监控磁盘水位（G2），80% 预警、90% 告警。

**验收**：造 100 天前的 `usage_events`，跑一次清理后计数为 0；磁盘周增长曲线可解释。

### G9 Celery 可靠性参数

**现状（参数已配齐，缺演练与兜底）**

- `backend/webapp/celery_app.py:68-73` 已设 `task_acks_late=True`、`task_reject_on_worker_lost=True`、
  `task_time_limit=1800`、`task_soft_time_limit=1500`、`visibility_timeout=3600`（大于硬超时，关系正确）。
- `backend/webapp/tasks.py:27-45` 有 `max_retries=3` + `default_retry_delay=30`，
  失败按 `30/60/120s` 指数退避（封顶 300s），超限写 `mark_failed` 再抛出。
- **缺的三件**：死信队列（超限只是标 failed，没有可重放入口）；幂等键（同一文件重复上传会重复解析）；
  `kill -9` 实测（配置对不对，没验过）。

**怎么做**

1. 保留现有参数，加一条配置断言测试：`visibility_timeout > time_limit`、
   `acks_late is True`、`task_reject_on_worker_lost is True`（改错就红）。
2. 幂等键：`doc_id + content_hash`，worker 入口先查 `documents.status='ready'` 且 hash 未变则直接返回；
   重复上传在 API 层按 `(owner_id, sha256)` 命中已有 ready 文档时返回既有 `doc_id`。
3. 死信：`task_routes` 加 `ingest.dlq`，`mark_failed` 时同时投一条最小消息（`doc_id`、异常类名、时间）；
   提供 `scripts/requeue_dlq.py` 手工重放，别做自动无限重试。
4. 演练：解析进行中 `docker kill --signal=KILL kb-worker`，确认任务被重新消费；
   再重复上传同一文件，确认 `chunks` 不翻倍。
5. 监控：队列长度、失败率、任务时长进 G2 的面板。

**验收**：`kill -9` worker → 任务被重新消费，`documents` 不出现重复 chunk；同一文件重复上传不重复解析；DLQ 里能查到失败消息并重放成功。

### G10 健康检查与优雅停机

**现状（未做）**：`/health/live` 与 `/health/ready` 只在 `backend/app/api/v1/health.py:17/22`；
`backend/parsing/server.py:25` 有个 `/health/live`；**`webapp` 一个都没有** ——
`Dockerfile` 的 HEALTHCHECK 只能打 `/`（注释里也写着「webapp 无独立 health 路由」）。

**怎么做**

1. `backend/webapp/main.py` 加两个端点：
   - `/health/live`：进程活着就 200，不查任何依赖；
   - `/health/ready`：查 PG（`SELECT 1`）、Redis（`PING`）、磁盘余量，任一失败返回 503。
2. Dockerfile `HEALTHCHECK` 改打 `/health/live`；网关 upstream 用 `/health/ready`。
3. 启动参数加 `--timeout-graceful-shutdown 30`；SSE 连接在停机时先发 `done` 再断。

**验收**：`docker stop postgres` → `/health/ready` 503、`/health/live` 200；滚动重启期间 5xx = 0。

### G11 SSO / OIDC

**现状（未做）**：只有本地账号密码（`backend/webapp/security.py`），无 OIDC/SAML/SCIM。

**怎么做**

1. `authlib` 接 OIDC（Keycloak / 飞书 / Azure AD 任选），回调后写 `users` 表（`sub` 作为外部主键）。
2. 角色与部门映射：IdP 的 group → `role` / `department_id`，映射表放配置，不硬编码。
3. 保留本地账号作为 break-glass（禁用而非删除），并记审计。
4. 会话：短期 access token + 刷新，禁用「永不过期」的 JWT。

**验收**：IdP 登出后本地会话失效；新用户首次登录自动落 `users` 且部门正确。

---

## 4. P2：可以带着债上线

> 这一档不是「不做」，是「这一版可以不做」。每项仍写清改哪个文件、怎么验，免得真要做时又从零想。

### G12 权限：文档级没有，段落级更没有

**现状（只设计，且底子比文档里写的更薄）**：检索 SQL 只过滤 `d.status='ready'`
（`backend/webapp/rag.py:439`、`:457`），**没有 owner / department / role 条件** ——
也就是任何登录用户都能召回任何人的文档。`decide()` 只存在于 `backend/app/services/permission.py:110`
与 `showcase/llm_router.py:453`，都不在 8765 链路。`chunks` 表只有 `id / doc_id / idx / text`，没有可见性字段。

**什么时候必须做**：单客户单部门部署可以带债；一旦**多部门共用一个实例**，文档级可见性升级为 P1，
段落级仍是 P2。

**怎么做（先文档级，再段落级，别一步到位）**

1. 文档级（1 天）：`documents` 加 `visibility`（`private/department/public`，默认 `department`）；
   检索 SQL 的 `JOIN documents d` 后加 `AND (d.visibility='public' OR d.owner_id=:uid OR d.visibility='department' AND d.department=:dept)`。
   先改这一条 SQL，`rag.py` 里三处检索（`:439`、`:457`、`:505`）都要改，别漏。
2. 段落级（2 天）：建 `chunk_acl(chunk_id TEXT PRIMARY KEY, scope TEXT, subject TEXT)`，
   `scope ∈ user/department/role`；**无记录 = 继承文档级**，保持现有行为不变。
3. 写入规则：上传后管理页按 `chunks.idx` 区间标注（"第 1–20 段仅工艺部"）；
   支持 docx 标题层级 → idx 区间映射，别让用户手工数段。
4. 过滤位置：**在检索之后、组装上下文之前**，一次性 `SELECT chunk_id, scope, subject FROM chunk_acl WHERE chunk_id = ANY($1)`，
   在内存里按 `user.department/role/id` 判；不要塞进向量库（`vectorstore.py` 的接口约定明确写了「过滤在调用方」）。
5. 规则缓存跟着 `data_version` 失效（现成机制，别新建一套）。

**验收**：同一 query、两个部门账号 → 返回 `chunk_id` 集合不相交；被过滤段落不出现在 prompt 里
（用 Langfuse `rag.retrieve` 的 outputs 核对，不靠肉眼看页面）。

### G13 标注集与质量数值

**现状（未做）**：runner 齐了但没有真值。`evals/eval/run_eval.py`、`evals/eval/benchmarks/multimodal_retrieval/eval_table_retrieval.py`
都能跑，缺的是人工标注的 gold；所以「表格 F1」「hit@5」只有定义没有数。

**怎么做**

1. 抽 200 条 query，从 `usage_events` 按真实问法分层抽（简单 / 多跳 / 表格 / 图片各 50），**不要自己造题**——
   造出来的题会系统性偏简单。
2. 每条标三个字段：`gold_chunk_ids`（可多个）、`answerable`（是/否）、`table_expected`（是否必须给表格）。
3. 算指标：表格召回/F1 用 `eval_table_retrieval.py`；hit@5 与 MRR 用 `run_eval.py`；
   置信区间用 bootstrap 1000 次，别只报点估计。
4. 一致性：两人各标 30 条重叠，算 Cohen's kappa；低于 0.6 先改标注规范再扩量（否则扩的是噪声）。
5. 结果写 `docs/reports/evaluation/`，与既有 `evaluation-report.md` 并列，**不覆盖历史数字**。

**验收**：200 条 gold 落成 jsonl；报告里每个指标带 95% CI；同一份 gold 重跑两次指标完全一致。

### G14 无障碍走查

**现状（未做）**：`frontend/src/pages/` 8 个页面（Dashboard / Documents / Search / TaskCenter / UploadCenter /
VersionDiff / Login + 布局）与 showcase 演示页都没做过读屏与键盘走查。

**怎么做**

1. 机器先扫：Chrome Lighthouse Accessibility + axe DevTools，8 个页面各一次；先修对比度、缺 label 这类能自动查的。
2. 手工走 5 条主路径，只用键盘（Tab / Shift+Tab / Enter / Esc）：登录 → 上传 → 任务中心 → 检索 → 问答。
   记录三件事：焦点是否可见、顺序是否跟视觉一致、Esc 能否关弹层。
3. NVDA 听检索结果与引用列表：`aria-live` 播报「找到 N 条」，引用编号要能读出来源文件名。
4. 高频修法：`<div onclick>` 换 `<button>`；图标按钮补 `aria-label`；模态框加焦点 trap 与 `aria-modal="true"`。
5. 留证：走查录屏/截图存 `docs/reports/`，别只写「已优化」。

**验收**：5 个主页面 Lighthouse Accessibility ≥ 90；键盘可独立完成上传与提问；NVDA 能读出引用来源。

### G15 Milvus 接入与命名口径

**现状（是「预留位」，不是「债」）**：`backend/webapp/vectorstore.py:199` 的 `MilvusVectorStore` 是空壳，
`available()` 恒 `False`，但配置与 SDK 都就绪（`.env` 有 `MILVUS_URI`、venv 有 pymilvus），
类注释里已写好 **6 步接入清单**。真正用旧 ORM 风格（`connections` / `Collection`）的是
`backend/app/integrations/milvus_client.py`，而 `backend/` 不在 8765 链路。
命名上 `backend` 用 `tenant_id`、本项目用 `department_id`。

**什么时候必须做**：单库 chunk 超 500 万、或需要原生标量过滤（`expr` 下推）时才接 Milvus；
只统一命名可以随时做。

**怎么做（接 Milvus，照类注释 6 步）**

1. `pip install pymilvus` 并把版本钉进 requirements；`MILVUS_URI` 指到实例。
2. 建 collection：`id VARCHAR(64) PK / model VARCHAR(128) / dim INT / embedding FLOAT_VECTOR(dim)`，
   索引 `HNSW` 或 `IVF_FLAT`，metric `COSINE`。
3. `upsert()` 主键拼 `f"{model}:{chunk_id}"` —— 同一 chunk 在不同 embedding 模型下必须是两条，否则切模型互相覆盖。
4. `search()` 的 `expr` 写 `model == "..." and id in [...]`，候选范围下推到引擎，别拉回 Python 过滤。
5. `available()` 改成 `self.configured() and self._ping()`；`rag` 侧不用动，它只认这个布尔值。
6. 跑 `backend/webapp/tests/test_vectorstore.py` 契约用例 + `test_rag_pgvector.py` 双路对拍。
7. 灰度：`WEBAPP_VECTOR_BACKEND=milvus` 只对 10% 流量开，比对同一 query 的 top-10 顺序，不一致率 > 1% 回滚。

**怎么做（只统一命名）**

1. `backend/` 内 `tenant_id` → `department_id` 全量替换 + 一份迁移脚本（不在生产链路，风险低）。
2. `webapp` 不动，它本来就叫 `department_id`。

**验收**：接入 —— 同一批 1000 条向量，pg 与 milvus 的 top-10 顺序一致率 ≥ 99%；
命名 —— 全仓 `tenant_id` 只剩迁移脚本里的历史注释。

### G16 按 token 的 TPM 限流

**现状（半成品，不是「只设计」）**：`backend/webapp/ratelimit_dist.py` 的 Lua 脚本已支持 `cost`（`ARGV[4]`），
`MemoryLimiter` / `RedisLimiter.check(..., cost=1)` 都有这个参数；但唯一业务调用点
`:214` 用的是默认值，**实际永远按「1 次请求」计费**。

**怎么做**

1. 规则表加 `tpm` 维度（现三维是 user / endpoint / model，见 `backend/webapp/db.py:199` 注释），窗口 60s。
2. 请求进入时估 token：`ceil(len(prompt)/2) + max_tokens`，作为 `cost` 传给 `check(...)`。
   宁可估高：估低等于没限。
3. 流式结束后按 provider 的 `usage.total_tokens` 写一条 `usage_events`（表已有），
   用于校准预估系数；**不回冲限流窗口**（Lua 里 `cost` 只加不减，回冲要改脚本，不值）。
4. 超限返回 429 + `Retry-After`，文案与 `providers.classify_429` 的 `quota` 区分开（额度耗尽 vs 频率超限）。
5. 观测：`/metrics` 加 `tpm_rejected_total`，进 G2 的面板。

**验收**：同一账号连发 10 条长文（每条约 8k token），在配额处收到 429；
`usage_events` 里能看到每条的真实 token；把 `tpm` 调大一倍后同样请求全部通过。

---

## 5. 两周执行顺序

| 时间 | 动作 | 产出 |
|---|---|---|
| D1–D2 | G1 并发闸 + 指标 multiprocess | 2 副本计数误差 0 的实测 |
| D3–D4 | G2 Prometheus + 告警 + 3 块面板 | 停库告警截图 |
| D5 | G3 备份脚本 + 恢复演练 | RTO 分钟数 |
| D6–D7 | G6 上传边界 + G10 健康检查 | 413/503 的实测 |
| D8–D9 | G4 网关与 TLS | HTTPS + SSE 首字对比 |
| D10 | G5 密钥与沙盒 socket | 仓库无明文 + 沙盒无 socket |
| D11–D12 | G7 分层压测 | P95 曲线 + 阈值表 |
| D13 | G8 保留策略 + G9 Celery 死信/幂等 | 清理后为 0、kill -9 不丢不重 |
| D14 | 汇总：更新 `07` 与本文状态列 | 一份可对外讲的上线差距表 |

---

## 6. 验收总表（对外只报这一列）

| # | 一句话验收 |
|---|---|
| G1 | 2 副本合计计数误差 0；`MAX_INFLIGHT` 在多副本下仍成立 |
| G2 | 停库 1 分钟内告警到人，恢复后自动 resolved |
| G3 | 删库到 `INFRA_READY` 的 RTO 有分钟数，且异机可恢复 |
| G4 | 80 全量 301 到 443，TLS A 级，SSE 首字不退化 |
| G5 | 仓库无真实密钥、`.env` 未被跟踪；生产口令不再是 `kb_demo_only`；沙盒无 `docker.sock` 仍可执行 |
| G6 | 250MB 上传 413 且不留半文件、`.exe` 415、**20MB 正常入队**（当前会被 10MB 闸误杀） |
| G7 | 三张分层压测表 + 一个拐点数字 |
| G8 | 100 天前数据清理后为 0，磁盘增长可解释 |
| G9 | kill -9 worker 后任务不丢不重 |
| G10 | 停库 ready=503 / live=200，滚动重启 5xx=0 |
| G11 | IdP 登录可回跳，登出即失效 |

---

## 7. 明确不做

- **等保测评、ICP 备案**：行政流程，需主体实名，技术上无法加速（见 `06-compliance.md`）。
- **Kubernetes / 多区域容灾**：单机 + 每日全备已覆盖本阶段风险，上 K8s 只会增加故障面。
- **Milvus 集群**：pgvector 在 10 万级切片内够用，判据见 `08-vector-store-decision.md`。
- **自建 APM / 全链路追踪平台**：Langfuse 已覆盖 LLM 链路，Prometheus 覆盖系统指标，不重复造。

---

## 8. 与其他文档的分工

- `07-remaining-work.md`：**判定**哪些没做、为什么不做（本文不重复论证）。
- `09`（本文）：**操作**每一项怎么补、拿什么验收。
- `05-backup-dr.md`：备份的原理与方案选型；本文只给脚本与演练步骤。
- `02-load-testing.md`：压测方法论；本文只登记要跑哪三层、产出哪三张表。
- `04-monitoring.md`：指标字典与告警分级；本文只给部署与触发验收。
