# backend/ · 后端服务与共享底座

本目录包含两套可部署后端入口和跨服务共享的纯函数包。完整的运行单元与端口矩阵见根 `README.md` 的「运行单元」一节。

## 目录职责

| 路径 | 职责 | 部署入口 |
|---|---|---|
| `app/` | FastAPI 生产骨架：`core / db / models / schemas / api / services / integrations / tasks` | `backend/Dockerfile`，`docker-compose.yml`（api/worker/beat）、`docker-compose.dual.yml`（kb-api，宿主 `12105`） |
| `webapp/` | 单进程演示切片（也是当前主站）：登录、文档、检索问答、评测、badcase、内容安全、静态页 | `backend/webapp/Dockerfile`，`docker-compose.showcase.yml`（`12305 / 12705`） |
| `parsing/` | 文档解析：页级元数据、质量门禁、预算闸门、多模态兜底；`server.py` 可独立起解析 API（`12805`） | `docker/Dockerfile.parse` |
| `cache/` | L1/L2 缓存与恢复（13 段 key、启动自检） | 被 `webapp/` 引用 |
| `sandbox/` | `python_interpreter` 受限执行服务 | `docker/Dockerfile.sandbox` |
| `migrations/` | Alembic 迁移；建表 DDL 唯一事实源是 `scripts/pg_init.sql` | `alembic upgrade head` |
| `pgkit.py` / `shared_infra.py` | PG 连接占位符翻译与共享基础设施纯函数 | 被多个包 import |
| `tests/` | 跨包后端测试 | 根目录 `pytest` |

## 依赖方向

- `webapp/` 可以依赖 `parsing / cache / agent/harness / agent/retriever` 的纯函数，不直接反向依赖 `app/`。
- `app/` 与 `webapp/` 是两套独立服务进程，共享 `backend/`、`agent/` 下的底层模块；`PYTHONPATH` 由根 `pytest.ini`、Dockerfile 与 compose 统一注入。
- `webapp/out/` 是本地评测/自测产出目录（不入库、不进镜像）；需要保留的证据请放入 `docs/reports/` 对应报告。
- 运行依赖由根 `requirements-base.txt` 统一维护（`requirements.txt` 额外包含测试依赖），不要只改单个 Dockerfile 的 pip 清单。

## 本地测试

```powershell
pip install -r requirements.txt
pytest backend/tests backend/cache/tests backend/parsing/tests backend/webapp/tests -q
```

根 `pytest.ini` 已配置全部 `testpaths`，在仓库根直接执行 `pytest` 即可跑全量。