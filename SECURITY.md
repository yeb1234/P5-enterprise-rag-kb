# 安全说明

## 支持的版本

当前仅维护 `main` 与发布标签上的最新小版本；发现安全问题请优先在最新代码上验证。

## 报告方式

请**不要**在公开 Issue 中贴出密钥、Token、真实客户文档或可利用细节。通过项目所有者私密渠道提交，内容至少包含：

- 影响的服务/接口与版本（commit 或 tag）；
- 复现步骤与影响范围；
- 必要的修复建议；如已获取真实密钥，请立即轮换。

## 部署侧安全基线

- `.env`、`.env.langfuse` 不入库；仓库只保留 `.env.example` / `.env.langfuse.example` 占位样例。上线前必须更换所有默认密码与密钥（含 `SECRET_KEY`、`WEBAPP_APP_PG_PASSWORD`、`NEO4J_AUTH`、LLM/Embedding API Key）。
- 默认 compose 面向本机/内网演示，PostgreSQL、Redis、Milvus 等端口只绑定 `127.0.0.1`；不要直接把演示栈暴露公网。
- 生产数据库使用最小权限角色 `kb_app`（`scripts/pg_app_role.sql`），不要用超级用户连接应用。
- 上传文件走 `backend/sandbox` 隔离执行；不要在生产关闭沙盒或放开 Text2Cypher 白名单。
- 日志与评测报告不得包含原始个人敏感信息；内容安全脱敏四出口见 `agent/harness/guardrails/`。
- 依赖漏洞与镜像扫描应纳入内部发布前检查；仓库内 CI 目前只跑单测、前端构建、compose 校验与文档检查。