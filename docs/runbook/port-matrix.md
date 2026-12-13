# P5 端口矩阵（1XX05）

当前项目：`P5F 企业级知识库项目`。宿主端口统一为五位 `1XX05`，容器内部端口保持原值，数据卷不迁移。

| 用途 | 宿主端口 | 容器内端口 | 入口 / 说明 |
|---|---:|---:|---|
| 主站 / 前端 | `12305` | `8765` | `http://127.0.0.1:12305/`；登录、文档、问答、评测、管理后台 |
| 解析工作台 | `12405` | `12405` | `http://127.0.0.1:12405/`；showcase 左侧解析、右侧入库 JSON |
| PostgreSQL | `12505` | `5432` | `postgresql://kb_app:***@127.0.0.1:12505/kb`；卷 `kb-infra_pgdata_v2` |
| Redis | `12605` | `6379` | `redis://127.0.0.1:12605/0`；卷 `kb-infra_redisdata` |
| Neo4j（可选） | `17405` / `17605` | `7474` / `7687` | `http://127.0.0.1:17405/`；图检索，Bolt `17605` |
| API 直连 | `12705` | `8765` | `http://127.0.0.1:12705/api-docs`；与主站同一 webapp 容器 |
| 解析 API（可选 profile） | `12805` | `8766` | `http://127.0.0.1:12805/health/live`；独立 `backend/parsing/server.py`，未启动时不占端口 |
| Langfuse | `12795` | `3000` | `http://127.0.0.1:12795/`；自托管观测台 |
| Langfuse 依赖 | `18123` / `19005` / `19015` | `8123` / `9000` / `9001` | ClickHouse / MinIO API / MinIO Console；仅本机 |

## 约定

- `123` = 前端 / 主站，`124` = 辅助工作台，`125` = PostgreSQL，`126` = Redis，`127` = API，`128` = 辅助 API；最后两位是项目号 `05`。
- 相邻 P4F 已占用 `1XX04`（`12304/12704/12504/12604`）；同一宿主上 P5F 必须用 `05`，两组不能共用同一端口。
- `12795` 是观测台专用槽位（`1279 + 项目号`），不参与 `1XX05` 主表。
- 容器内部端口不随宿主改：PostgreSQL 仍是 `5432`，Redis 仍是 `6379`，webapp 仍是 `8765`，showcase 已统一为 `12405`。
- 所有端口只绑 `127.0.0.1`；沙盒不再映射宿主端口，只允许同一 Docker 网络内的 webapp 访问 `kb-sandbox:8899`。
- 可选 Neo4j / Milvus 也按同一规则收口：Neo4j `17405`（HTTP）/`17605`（Bolt），Milvus `19505`（gRPC）/`19095`（metrics）；不启动 profile 时不占端口。

## 启停

```bash
# 基础设施（保留卷，只重建端口映射）
docker compose -f docker-compose.infra.yml up -d postgres redis

# 演示单元（主站 + API 直连 + 解析工作台 + worker + sandbox）
docker compose -f docker-compose.showcase.yml up -d --build

# 观测台
docker compose --env-file .env.langfuse -f docker-compose.langfuse.yml up -d

# 可选：独立解析 API（profile parsing，宿主 12805）
docker compose -f docker-compose.yml --profile parsing up -d parser
```

## 冒烟

```bash
curl -fsS http://127.0.0.1:12305/ | head
curl -fsS http://127.0.0.1:12705/api-docs > /dev/null
curl -fsS http://127.0.0.1:12405/api/health
docker exec p5-kb-infra-postgres-1 pg_isready -U kb -d kb
docker exec p5-kb-infra-redis-1 redis-cli ping
curl -fsS http://127.0.0.1:12795/api/public/health
```
