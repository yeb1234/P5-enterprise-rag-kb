# BOM 识别评估报告（2026-12-10）

## 结论

- 正例 BOM 检出：**7/7**。
- 负例拒绝：**1/1**（叙述式采购清单未被误判为 BOM）。
- 物料行数完全一致：**7/7**。
- 数量合计完全一致：**7/7**。
- BOM 专项检查全部通过：**7/7**。
- 连续 3 次运行行指纹一致：**8/8**。
- 正例平均置信度：**0.95**。

## 逐案例

| 案例 | 物料行（实际/期望） | 数量合计（实际/期望） | 专项检查 | 置信度 | 3 次稳定 | 判定 |
|---|---|---|---|---|---|---|
| cn_hierarchical_bom.csv | 5 / 5 | 12.0 / 12 | 7/7 | 0.95 | 是 | 通过 |
| cn_hierarchical_bom.xlsx | 5 / 5 | 12.0 / 12 | 7/7 | 0.95 | 是 | 通过 |
| jlc_style_bom.csv | 4 / 4 | 7.0 / 7 | 7/7 | 0.95 | 是 | 通过 |
| ladx_flat_bom.csv | 30 / 30 | 309.0 / 309 | 7/7 | 0.95 | 是 | 通过 |
| markdown_bom.md | 3 / 3 | 7.0 / 7 | 7/7 | 0.95 | 是 | 通过 |
| negative_narrative_bom.txt | 0 / 0 | 0 / 0 | 0/0 | 0.0 | 是 | 通过 |
| stockflow_multilevel_bom.csv | 9 / 9 | 25.52 / 25.52 | 7/7 | 0.95 | 是 | 通过 |
| whitespace_bom.txt | 4 / 4 | 5.0 / 5 | 7/7 | 0.95 | 是 | 通过 |

## 改造前后

| 口径 | 改造前 | 改造后 |
|---|---|---|
| 文本 BOM 样例进入结构化表 | 1/6 | 6/6（含 Excel 另 1 例） |
| BOM 语义识别（物料/数量/单位/层级） | 0/6 | 7/7 |

> 说明：改造前基线由旧版 `tables.extract_tables` 在同一批文本样例上运行并固化在
> `evals/bom/baseline_legacy.json`。旧版只认 Markdown 管道符和 Tab，CSV 与多空格
> 对齐 BOM 会直接落进普通段落，因此不存在 BOM 语义。

## 证据文件

- 机器可读结果：`evals\bom\results\bom_eval_20261210_133615.json`
- 本报告：`evals\bom\results\bom_eval_20261210_133615.md`
- 样例来源：`evals/bom/SOURCES.md`
- 测试：`backend/parsing/tests/test_bom.py`（10 条）

## 边界

- 规则层只处理已有行列结构（CSV / Markdown / TSV / OOXML xlsx / 多空格对齐文本）；
  无边框扫描件和图片 BOM 应走 P1 OCR / P2 多模态。
- 旧版 `.xls`（BIFF）未覆盖；当前只读 OOXML `.xlsx`。
- 外部样例只有 2 个真实公开 BOM 模板，其余为自建边界样例；这是“小样本收敛”，
  不是大规模生产分布证明。
