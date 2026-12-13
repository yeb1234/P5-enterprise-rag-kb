# BOM 表识别增强与稳定性验收（2026-12-10）

## 结论

这一轮把 BOM 从「普通表格里的一堆字符串」提升为**有物料语义的结构化对象**，并用 8 个案例做了 3 次重复运行的收敛验证：

- 正例 BOM 检出：**7/7**。
- 负例拒绝：**1/1**（CropSentry 的叙述式采购清单没有被误判成 BOM）。
- 物料行数与数量合计：**7/7 完全一致**。
- BOM 专项检查全部通过：**7/7**。
- 连续 3 次运行行指纹一致：**8/8**。
- 正例平均置信度：**0.95**；没有把规则解析伪装成满分。
- 项目全量测试：**680 passed / 0 failed**（新增 10 条 BOM 专项测试）。

这里的“稳定成功”不是只跑一次看起来对，而是同一输入用全新路由器连续跑 3 次，物料行指纹完全一致，且行数、数量合计与人工 gold 对齐。

## 改了什么

### 1. 新增 BOM 领域层 `backend/parsing/bom.py`

- 中英文表头同义词归一：`物料编码 / 料号 / Part Number / MPN / Component_SKU`、`物料名称 / Description / Comment`、`数量 / Qty / Quantity_Per`、`单位 / UOM`、`层级 / Level`、`位号 / RefDes`、`供应商 / Supplier`、`备注 / Notes` 等。
- 表头行自动定位：允许标题/说明行在表头上方，跳过重复表头和合计/小计/总计行。
- 物料标识回退：料号为空时用描述作为标识；LADX 公开模板 30 行料号全空仍能识别。
- 数量与单位拆分：支持 `1,000`、`2.5 m`、`0.4 kg`、`4 pcs`；无 UOM 的电子 BOM 对整数用量补 `pcs`，并标 `unit_inferred=true`，不把补全值伪装成表内原值。
- 层级空白继承上一行，检测跨级跳变。
- 重复物料检测：同一标识多行时，带不同位号可解释，否则在检查项中暴露。
- 7 项专项检查：表头可映射、物料行数、物料标识完整、数量可解析、单位可追溯、层级结构、重复物料可解释。
- 输出 `items / columns / checks / confidence / stats`，挂到 `Block.facts`，不改 `Block` 契约。

### 2. CSV 入口修复 `backend/parsing/tables.py`

改造前 `extract_tables()` 的候选行只判断 `|` 和 `\t`，CSV 会整段落进普通文本，后面的表解析永远看不到。现在增加逗号候选，并加两道防误判：至少两行、每行至少 2 个字段、最大列数至少 3，避免把带逗号的说明句当成表。

### 3. Excel 入口 `backend/parsing/xlsx.py` + `router.py`

- 用标准库 `zipfile + xml.etree.ElementTree` 读取 OOXML，不新增 `openpyxl` 运行时依赖。
- 支持共享字符串、inlineStr、合并单元格 `mergeCell` 的 `rowspan/colspan`。
- `split_pages()` 不再把 `.xlsx` 当 UTF-8 文本解码，而是按 xlsx 容器走本地解析。
- 边界：只读单元格值，不计算公式、不还原样式；旧版 `.xls`（BIFF）未覆盖。

### 4. 解析链路接入

- `backend/parsing/strategies/local.py`：先摘出多空格对齐的 BOM 块，再跑通用表格；BOM 摘要写入 `Block.facts`，`Block.text` 用 `bom_to_context()` 线性化。
- BOM 表的 `table_complete` 改用 7 项专项检查，不再被通用“空格率/列类型一致性”误杀（平铺 BOM 允许料号为空、列类型混合）。
- `QualitySignals.notes` 写入“识别 BOM 表 N 张、物料行 M 条、最低置信度 X”。
- `backend/webapp/routers_docai.py`：DocAI 的 Markdown 表抽取也补 BOM 标注，`kind=bom` 并返回 `bom` 摘要。
- `backend/webapp/static/app.js` + `index.html`：解析实验室增加 BOM 物料行/置信度/列映射/前 5 行预览；上传控件接受 `.xlsx/.csv/.tsv/.md/.txt`。

## 证据

### 逐案例结果

| 案例 | 类型 | 物料行（实际/期望） | 数量合计（实际/期望） | 专项检查 | 置信度 | 行指纹（3 次一致） |
|---|---|---|---|---:|---:|---|
| `cn_hierarchical_bom.csv` | 自建：中文层级/合计/备注 | 5 / 5 | 12 / 12 | 7/7 | 0.95 | `1dd86ef216226ba6` |
| `cn_hierarchical_bom.xlsx` | 自建：同一份的 Excel 载体 | 5 / 5 | 12 / 12 | 7/7 | 0.95 | `1dd86ef216226ba6` |
| `jlc_style_bom.csv` | 自建：PCB 贴片 BOM，无 UOM | 4 / 4 | 7 / 7 | 7/7 | 0.95 | `8ccc2ccc6f391190` |
| `ladx_flat_bom.csv` | 外部：LADX 公开平铺 BOM，料号全空 | 30 / 30 | 309 / 309 | 7/7 | 0.95 | `82e0b8c7ad4aa5d9` |
| `markdown_bom.md` | 自建：Markdown 管道表 | 3 / 3 | 7 / 7 | 7/7 | 0.95 | `ae1b12c8828c67f8` |
| `stockflow_multilevel_bom.csv` | 外部：StockFlow 多层级 BOM | 9 / 9 | 25.52 / 25.52 | 7/7 | 0.95 | `29d9437d0377208a` |
| `whitespace_bom.txt` | 自建：多空格对齐纯文本 | 4 / 4 | 5 / 5 | 7/7 | 0.95 | `2f4a2b42547c406e` |
| `negative_narrative_bom.txt` | 外部：CropSentry 叙述式清单（负例） | 0 / 0 | 0 / 0 | 不适用 | — | `no-bom` |

> `cn_hierarchical_bom.csv` 与 `.xlsx` 指纹相同，说明同一份物料从 CSV 和 Excel 两条入口进入后得到完全一致的结构化结果。

### 真实演示栈 API 冒烟

除了离线评估脚本，当前运行中的演示栈也做了真实登录 + 真实上传 + 每案 3 次重复：

- 地址：`http://127.0.0.1:12305`（`kb-webapp`，healthy）
- 登录：`admin / admin123`
- 接口：`POST /api/parse/probe`
- 结果：**8/8 案例通过，8/8 三次指纹一致**
- 证据：`evals/bom/results/api_smoke_20261210_133640.json`（固定别名 `api_smoke_latest.json`）
- 示例：上传 `cn_hierarchical_bom.xlsx` 返回 1 页、1 个 BOM block、5 个物料行、7/7 专项检查、置信度 0.95，`signals.notes` 为“识别 BOM 表 1 张、物料行 5 条、最低置信度 0.95”。

容器内已确认包含 BOM 预览代码与 `.xlsx` 上传接受类型；解析实验室页面可直接看到 BOM 物料行、置信度、列映射和前 5 行预览。

### 改造前后

| 口径 | 改造前 | 改造后 |
|---|---|---|
| 文本 BOM 样例进入结构化表 | **1/6**（只有 Markdown 被通用表识别） | **6/6** |
| BOM 语义识别（物料/数量/单位/层级） | **0/6** | **7/7 正例** |
| Excel `.xlsx` BOM | 按 UTF-8 文本 decode，乱码 | OOXML 读取，1/1 识别 |
| 负例误判 | 无 BOM 语义，无法判定 | 1/1 拒绝 |

改造前基线由旧版 `tables.extract_tables` 在同一批文本样例上运行并固化在 `evals/bom/baseline_legacy.json`；旧版只认 `|` 和 Tab，CSV 与多空格对齐 BOM 会直接落进普通段落。

## 复现

```bash
# 1) BOM 专项 + 全量测试
python -m pytest backend/parsing/tests/test_bom.py -q
python -m pytest -q

# 2) 8 个案例 × 3 次重复运行
python evals/bom/run_bom_eval.py --runs 3

# 3) 对运行中的演示栈做真实 API 冒烟（需先起 compose）
python evals/bom/smoke_api.py

# 4) 机器可读结果
cat evals/bom/results/latest.json
cat evals/bom/results/api_smoke_latest.json
```

本次运行的原始结果：

- `evals/bom/results/bom_eval_20261210_133615.json`
- `evals/bom/results/bom_eval_20261210_133615.md`
- 固定别名：`evals/bom/results/latest.json` / `latest.md`
- API 冒烟：`evals/bom/results/api_smoke_20261210_133640.json` / `api_smoke_latest.json`

测试与样例：

- `backend/parsing/tests/test_bom.py`：10 条（CSV/中文表头、料号回退、千分位、重复表头/合计、对齐文本、负例、XLSX、路由器、3 次指纹、坏数量）。
- `evals/bom/cases/`：8 个案例。
- `evals/bom/gold.json`：人工期望值。
- `evals/bom/SOURCES.md`：外部样例来源与未覆盖边界。

## 边界与诚实说明

- 外部真实样例只有 **2 个**公开 BOM 模板（LADX、StockFlow）加 **1 个**负例（CropSentry）；其余 5 个是自建边界样例。这是“小样本收敛”，不是生产分布证明。
- JLC 官方 `Sample-BOM_JLCSMT.xlsx` 下载失败（S3 SSL reset、wiki 镜像超时），因此没有把它算入外部样例；Excel 能力由自建 `cn_hierarchical_bom.xlsx` 覆盖。
- 规则层只处理已有行列结构：CSV / Markdown / TSV / OOXML `.xlsx` / 多空格对齐文本。无边框扫描件、图片 BOM 应走 P1 OCR / P2 多模态。
- 旧版 `.xls`（BIFF）未覆盖；公式单元格取缓存值，不执行计算。
- 置信度 0.95 是“7 项专项检查全通过”的规则分，不是统计校准后的概率；它的用途是给质量门禁和人工复核排序，不是对外承诺准确率。

