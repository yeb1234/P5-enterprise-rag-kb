# evals/ · 离线与在线评测体系

| 目录 | 定位 | 是否由服务读取 |
|---|---|---|
| `eval/` | 离线评测契约（冻结区：对象、口径、结果不可比标记） | `/api/eval/objects` 读取 `eval/config/` |
| `eval/benchmarks/` | 公开基准与自建集：FailureSensorIQ 抽样、工业指令语料、多模态分层检索 | 评测脚本使用 |
| `evalbench/` | 真实 API 评估工作台：多提示词 / 多参数 / 多模型逐轮收敛；`datasets/` 被 `/api/evaltest/run` 读取 | 是（仅 `datasets/`） |
| `evalfmt/` | 评测结果格式化与对照；`industrial/` 为工业语料评测脚本 | 否 |
| `bom/` | BOM 领域识别用例与结果 | 否 |

## 数据与产物规范

- 冻结契约与自建小样本入库；**新增公开原始大数据集不要直接提交**：用下载脚本 + sha256 校验或 Git LFS 管理。
- `eval/results/`、`evalbench/cache/`、`evalfmt/.cache/`、运行输出不入库；`evalbench/runs/` 中历史逐轮记录体积较大，后续新跑结果建议输出到 `evals/evalbench/out/`（已被忽略）或单独归档。
- 运行结果必须能落到 `docs/reports/evaluation/` 的带日期报告，报告中写清数据集、参数、命令与不可比标记。

## 运行

```powershell
# 离线契约与单测
pytest evals/eval/tests evals/evalfmt/tests evals/evalbench/tests -q

# 评测报告索引
# docs/reports/README.md → 三、评测
```

目录与脚本用法以各子目录 README 为准：`eval/README.md`、`evalbench/README.md`、`evalfmt/README.md`、`evalfmt/industrial/README.md`。