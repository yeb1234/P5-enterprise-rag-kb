# 贡献指南

## 本地开发

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env      # 仅本机使用，不要提交真实密钥
pytest -q
```

- Python 3.11（与镜像一致）；前端 Node 22，见 `frontend/README.md`。
- 五个 compose 文件可用样例 env 做语法校验：

```powershell
docker compose --env-file .env.example -f docker-compose.showcase.yml config -q
docker compose --env-file .env.example -f docker-compose.dual.yml config -q
docker compose --env-file .env.example -f docker-compose.infra.yml config -q
docker compose --env-file .env.example -f docker-compose.yml config -q
docker compose --env-file .env.langfuse.example -f docker-compose.langfuse.yml config -q
```

## 修改约定

1. 不要破坏已收敛的默认参数、接口契约与数据口径；需要变更时同时更新对应文档与评测。
2. 新依赖先加到根 `requirements-base.txt`（测试依赖加到 `requirements.txt`）；前端锁文件随 `package.json` 一起提。
3. 评测结果、性能/安全/结构审计等落 `docs/reports/<topic>/`，并在 `docs/reports/README.md` 建索引；文档目录同步核对 `docs/README.md`。
4. 运行期数据只写 `.data/` 或 `runtime/`；演示种子只写 `data/kg_demo/`；不要提交本地截图、临时报告与大体积原始评测集。
5. 提交信息使用 `feat/fix/perf/docs/test/refactor/chore(scope): 中文摘要`；一个提交只做一类事。
6. 提交前至少运行：受影响模块的 `pytest`、`npm run build`（改前端时）、`python scripts/check_docs.py`（改文档时）。

## 文档与任务

- 文档入口：`docs/README.md`；报告入口：`docs/reports/README.md`。
- 架构与目录边界：`docs/reports/review/docs-and-repo-structure-audit-2026-12-17.md`（现状与后续计划）。
- 新增目录请补本目录 README；暂无 `LICENSE`，对外许可方式由项目所有者确认后再添加。