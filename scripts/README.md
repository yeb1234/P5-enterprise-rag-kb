# scripts/ · 运维、部署与测试脚本

| 类别 | 脚本 | 说明 |
|---|---|---|
| 全量测试 | `run_all_tests.ps1` / `run_all_tests.sh` | 补 DSN 与环境变量后跑根 `pytest.ini` 全部套件 |
| 数据库 | `pg_init.sql`、`pg_app_role.sql` | 建表 DDL 唯一事实源；最小权限 `kb_app` 角色 |
| 部署/运维 | `verify_infra.py`、`verify_retrieval_routes.py`、`deploy_ui.ps1`、`push-to-github.sh` | 基础设施冒烟、检索路由验证、前端部署与推送辅助 |
| 性能/压测 | `perf_probe.py`、`loadtest.py`、`shared_infra_demo.py` | 链路探测与负载脚本 |
| 解析/模型辅助 | `e2e_mineru_upload.py`、`probe_mineru_api.py`、`probe_kg_sample.py`、`strata_llm_relay.py` | MinerU/知识图谱探针；本机 Strata 中继（开发兜底，不参与业务） |
| 数据迁移 | `migrate_vectors_to_milvus.py`、`legacy/import_legacy_sqlite.py` | 迁移与历史导入 |
| 文档/演示辅助 | `gen_pr_docs.py`、`gen_mineru_sample.py`、`probe_langfuse_cost.py`、`ui_*.py/js` | 报告生成与界面截图辅助 |
| 夹具 | `retrieval_fixtures/` | 检索路由验证语料 |

## 约定

- `scripts/` 只放运维与一次性辅助脚本，不承载主业务逻辑；不要被运行时代码 import。
- 新增脚本需在顶部写明用法与依赖；会产生文件输出的，统一写到 `scripts/out/`、`runtime/` 或其他已忽略目录。
- 当前 `backend/webapp/scripts_*.py` 仍是从切片演化出的评测/回填脚本，后续迁移计划见 `docs/reports/review/docs-and-repo-structure-audit-2026-12-17.md`；迁移前请保持原路径引用可用。