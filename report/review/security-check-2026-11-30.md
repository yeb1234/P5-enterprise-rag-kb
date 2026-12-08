# 安全体检（只读）· 2026-11-30

> 范围：`webapp`（8765 主链路）、`sandbox`（8899）、`docker-compose.showcase.yml`、`webapp/security.py`、`guardrails/`。
> 方式：读代码 + 查 compose + 本机容器状态；**未修改任何业务代码、数据库或配置**。
> 结论口径：只回答「对外演示 / 多人使用前是否必须动」，不把“有防护代码”当成“已验证安全”。

## 一、结论

演示环境可用，但**对外或多人共用前有 3 个必动项**：对象级权限、JWT 默认密钥、沙盒鉴权与端口；另有 3 个建议本周做：默认口令、CORS 白名单、上传边界。

## 二、需要动的项

| 级别 | 问题 | 证据 | 动作 | 工时 |
|---|---|---|---|---|
| 高 | 检索没有对象级权限：任何登录用户可召回全部 `ready` 文档 | `webapp/rag.py:439`、`:457`、`:505` 只筛 `d.status='ready'`；`users.department` 不参与过滤 | `documents` 加 `visibility`（private/department/public）；三处检索 SQL 加 owner/department 条件；段落级再建 `chunk_acl` | 1 天（文档级） |
| 高 | JWT 默认密钥写死，token 12 小时且无刷新/吊销 | `webapp/security.py:18-19` 默认 `dev-only-webapp-secret-change-me-in-prod`；`:22` `ACCESS_EXP_MIN=720` | 部署前必须设 `WEBAPP_JWT_SECRET`（32B 随机）；缩到 60min + refresh；换密钥使旧 token 失效 | 0.5 天 |
| 高 | 沙盒服务无鉴权，且是整栈唯一挂 `docker.sock` 的组件 | `sandbox/server.py:46` 明写“无鉴权”；`docker-compose.showcase.yml:211` 映射 `127.0.0.1:8899`；`:214` 挂 `/var/run/docker.sock` | 去掉宿主端口映射（仅容器网络）+ 共享 token；进一步用 docker-socket-proxy 限制 API | 0.5–1 天 |
| 中 | CORS 全开 | `webapp/main.py:425-427` `allow_origins=["*"]`（`allow_credentials=False`） | 加 `WEBAPP_CORS_ORIGINS` 白名单，默认只放本机 8765/8767 | 0.2 天 |
| 中 | 上传边界位置错了 | 全局 10MB 闸 `main.py:77`；上传循环 `routers_docs.py:24-33` 无单文档上限、无类型白名单，chunked 可绕过 | 单文档 200MB + 扩展名/魔数白名单 + 读循环计数；见 `09` G6 | 0.5–1 天 |
| 中 | 默认口令与明文 `.env` | `README.md:158` 写 `admin/admin123`；部署机 `.env` 明文 5308B；`kb_demo_only` 出现在 44 个文件（含示例与测试日志） | 部署脚本随机化；`.env` 不进镜像/截图；演示账号仅本机 | 0.2 天 |
| 中 | 注入防护是提示词边界，不是独立检测 | `webapp/prompts.py:63-69` 把资料原文定义为数据；工具走 schema + 审批；无注入分类器与对抗集 | 20 条直接/间接注入样本进 eval；输出侧加规则 | 1 天 |
| 低 | 审计无保留期 | `db.log_action` 已统一脱敏；`audit_logs` 无 TTL/分区 | 180 天分区 + `DROP PARTITION`；见 `09` G8 | 1 天 |

## 三、已经做对的（不要改坏）

- 口令：PBKDF2-SHA256，10 万次迭代 + 16B 随机盐（`security.py:34-42`）。
- PII：6 类规则（密钥 / 身份证 18·15 位 / 手机 / 银行卡 / 邮箱），格式 → 校验位 → 上下文 → 置信度四级判定，规则版本随命中回传（`guardrails/detectors.py`）。
- 审计脱敏：`log_action` 的 target/detail 写库前统一过脱敏（`webapp/db.py`）。
- 限流：三维配额 + 单次 Lua EVAL；IP 维度只信可信代理，伪造 XFF 无效（`ratelimit_dist.py`、`main.py:70-71`）。
- MCP：角色 / 能力位 / 写操作审批 / per-client scope（`toolregistry.py`、`routers_mcp.py`）。
- 沙盒：`network_mode=none`，mem 256m / cpus 0.5 / pids 128 / 40s 超时；webapp 本身不挂 socket。
- 观测：`LANGFUSE_PAYLOADS=0`，trace 不带原文；Langfuse 项目 key 分环境可轮换。

## 四、没有验证的

- 依赖漏洞（未跑 Trivy / pip-audit / Gitleaks）。
- 跨租户与注入的自动化对抗测试（当前只有手工核查与既有单测）。
- 生产 TLS、网关、Prometheus 告警、备份恢复（属 `09` 的 G2–G4，不在此报告范围）。

## 五、建议顺序

1. 本周：JWT 密钥 → 沙盒端口与 token → 默认口令（三项都是“一条配置就能挡掉大风险”）。
2. 多人演示前：文档级权限（`09` G12 第一步）。
3. 上线前：CORS、上传边界、注入对抗集、审计保留期。
