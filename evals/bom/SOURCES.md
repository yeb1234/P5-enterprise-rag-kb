# BOM 评估样例来源

## 外部公开样例

1. **LADX — Bill of Materials template**
   - 页面：https://ladx.ai/documents/bom-bill-of-materials
   - 文件：`cases/ladx_flat_bom.csv`
   - 用途：平铺 BOM、`Part Number` 大量为空，验证“描述 + 数量”回退。
   - 下载日期：2026-12-10。

2. **StockFlow — Bill of Materials template**
   - 页面：https://www.stockflowsystems.com/templates/bill-of-materials-template
   - CSV：https://www.stockflowsystems.com/templates/bill-of-materials-template.csv
   - 文件：`cases/stockflow_multilevel_bom.csv`
   - 用途：父子件、Level 1/2、Quantity_Per、UOM，验证层级与多层级 BOM。
   - 下载日期：2026-12-10。

3. **CropSentry Hardware — BOM（叙述式）**
   - 仓库：https://github.com/CropSentry/Hardware
   - 文件：`cases/negative_narrative_bom.txt`
   - 用途：负例。它叫 BOM，但实际是叙述式采购清单，不应被识别成结构化 BOM 表。
   - 下载日期：2026-12-10。

## 自建补充样例

这些样例用于覆盖外部样例没有覆盖的边界，不作为“外部真实案例”计数：

- `cn_hierarchical_bom.csv` / `.xlsx`：中文表头、层级空值继承、合计行、页脚备注、Excel 载体。
- `jlc_style_bom.csv`：PCB 贴片 BOM 的 `Comment/Designator/LCSC Part #/Quantity` 列，无 UOM。
- `markdown_bom.md`：Markdown 管道表。
- `whitespace_bom.txt`：多空格对齐、没有分隔符的纯文本 BOM。

## 未覆盖 / 已知边界

- 未取得 JLC 官方 `Sample-BOM_JLCSMT.xlsx`（S3 SSL reset，wiki 镜像超时），因此没有把 JLC 官方 Excel 作为外部样例；Excel 覆盖由自建 `cn_hierarchical_bom.xlsx` 承担。
- 无边框扫描件、图片 BOM 不在本规则层范围内；这类输入应走 P1 OCR / P2 多模态。
- 旧版 `.xls`（BIFF 二进制）未覆盖，当前只读 OOXML `.xlsx`。
- 合并不是通过版面坐标推断，而是读 OOXML `mergeCell`；如果上游把合并单元格转成纯文本且丢失层级，仍需依赖“空层级继承上一行”的启发式。
