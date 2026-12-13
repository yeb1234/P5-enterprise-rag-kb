# 演示物料包

冻结演示场景的唯一事实源是 `scenario.json`；完整讲解、话术与对齐说明在 `docs/demo/`。

## 快速运行

```powershell
# 一键演示：逐步打印【话术 / 操作 / 预期 / 实际 / 对齐】
.\.venv\Scripts\python.exe delivery\demo\demo_runner.py

# 只看某条用例
.\.venv\Scripts\python.exe delivery\demo\inspect_record.py C-001

# 自测：文档、话术、工具、演示侧/验证侧逐字段对齐
.\.venv\Scripts\python.exe delivery\demo\selftest.py
```

## 文件

| 文件 | 用途 |
|---|---|
| `scenario.json` | 9 步台本、用例、术语、常量与预期字面量 |
| `demo_runner.py` | 一键跑完 S1–S9，写 `out/demo_run_result.json` |
| `inspect_record.py` | 按 `case_id` 查看六链路原始记录 |
| `selftest.py` | 16 项自测，写 `out/selftest_report.json` |
| `out/` | 运行产物，已被 `.gitignore` 排除 |

完整文档：[`docs/demo/README.md`](../../docs/demo/README.md)。
