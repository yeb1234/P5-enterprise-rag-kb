# 文档结构化：把「图片/PDF 怎么变成结构化数据」摊开给人看

> 一句话：新增 `/api/docai/analyze` 与前端「文档结构化」页，把业界 Document
> Intelligence 的四段流水线（版面 → 识别 → 结构 → 语义）逐段可视化，
> 每段的**中间产物**都能点开看，而不是只给一句「已解析」。
> PDF 走本地 MinerU，图片走多模态模型，语义层走当前配置的 LLM 且失败必降级标注。

## 一、这一页解决什么问题

已有的「解析实验室」（`/api/parse/*`）回答的是**工程调参**问题：哪一级策略生效、
预算闸门有没有拦住、每页 trace 多少毫秒。它对非工程角色是黑箱——点完只看到一堆表。

但客户和面试官真正会问的是另一种问题：

> 一张扫描图纸进去，凭什么说它「被结构化了」？中间到底发生了什么？

所以这一页的目标不是「再做一个解析入口」，而是**把过程做成可讲解的产物**：

| 问题 | 解析实验室的回答 | 文档结构化的回答 |
|---|---|---|
| 这页有哪些区块 | 不回答 | 15 个块，正文 ×14 / 表格 ×1，各占多少字 |
| 字是谁认的 | 只说策略级别 | `mineru` / `vision:模型名` / `pypdf` 写死在同一字段 |
| 表格哪来的 | traces 里一行 | 27 行 × 4 列、108 个单元格、行列索引、是否列数不齐 |
| 抽成了什么字段 | 不回答 | 固定 schema 的 JSON，含文档类型、标题、章节、参数 |

## 二、四段拆法与业界对照

四段不是自创，Azure Document Intelligence、AWS Textract、Google Document AI、
Unstructured、LlamaParse 拆的是同一套骨架，只是各段的实现档次不同。

| # | 段 | 回答什么 | 业界做法 | 本项目做法 |
|---|---|---|---|---|
| ① | 版面分析 Layout | 一页有哪些区块、什么类型、什么顺序 | Azure DI Layout 模型、Textract BLOCK/LINE/WORD 树、MinerU 的 DocLayout-YOLO bbox | 按 Markdown 结构线索切块（标题层级、表格边界、代码围栏），**不跑版面模型** |
| ② | 文字识别 Recognition | 区块里的字是什么、谁认的、可不可信 | 有文本层直抽（pypdf/pdfplumber）、扫描件走 OCR（PaddleOCR/Tesseract）、复杂版面走端到端模型 | PDF 先本地 MinerU（自带 OCR），不可达降级 pypdf；图片直接交多模态模型 |
| ③ | 结构还原 Structure | 二维关系还原成表格的行列、合并单元格、阅读顺序 | Textract 给单元格 CELL 与 row/col 索引；Azure DI 的 table 带 rowSpan/colSpan | 管道表解析到 cell 级（row/col/value），用 `ragged_rows` 标「列数不齐」的可疑表 |
| ④ | 语义结构化 Semantic | 抽成字段，让下游按 key 取值 | Azure DI 自定义抽取模型、AWS Comprehend、LLM 直抽（LlamaParse / Unstructured 的 hi_res + schema） | LLM 按固定 schema 抽 JSON，失败退化为规则抽取并标 `mode=rule` |

这张对照表由 `GET /api/docai/methods` 下发，不写死在 JS 里——讲法要能跟着
实现改，而不是散落在模板字符串里。

## 三、边界：哪些是模型做的，哪些是规则做的

这是这一页最容易吹过头的部分，所以代码注释和页面文案里都写明：

| 段 | 实现性质 | 能力上限 |
|---|---|---|
| ① 版面分析 | **规则级** | 认的是「已有结构线索」。无边框扫描表、多栏版面、页眉页脚分离都做不了——那是 DocLayout-YOLO 那类模型的活 |
| ② 文字识别 | **模型级** | PDF 依赖 MinerU 常驻服务；服务不可达时降级 pypdf，扫描件会直接抽不出字 |
| ③ 结构还原 | **规则级** | 只认 Markdown 管道表。跨页合并单元格、不规则表头做不到，只能标出 `ragged` 提示人工看 |
| ④ 语义结构化 | **模型级 + 规则兜底** | 输入截到 3500 字，超时 45s 即降级规则抽取；抽不到就返回空数组，不编造 |

一句话：**①②③④ 里只有 ② 和 ④ 真的碰了模型，①③ 是把 MinerU 已经吐出来的
结构线索重新组织**。这不丢人，反而让每一步都可解释、可复现、可单测。

## 四、接口契约

### `POST /api/docai/analyze`

multipart 上传，字段名 `file`，上限 20 MiB，只接受 PDF 与常见图片（png/jpg/jpeg/webp/bmp/gif/tiff）。

返回体固定四段，每段都带 `status` / `ms` / `detail`：

```json
{
  "file": {"name": "...", "bytes": 3481, "kind": "pdf", "mime": "application/pdf"},
  "engine": "mineru",
  "total_ms": 21800,
  "stages": [
    {"id": "layout",    "step": 1, "label": "版面分析",   "status": "ok",
     "ms": 0,     "detail": {"block_count": 15, "by_type": {"paragraph": 14, "table": 1},
                             "share_pct": {"table": 74.6, "paragraph": 25.4}, "heading_depth": 0},
                  "blocks": [{"type": "paragraph", "order": 1, "chars": 33, "preview": "..."}]},
    {"id": "recognize", "step": 2, "label": "文字识别",   "status": "ok",
     "ms": 1042,  "detail": {"engine": "mineru", "chars": 1853, "pages": 2, "degraded": false},
                  "output": "…markdown 前 6000 字…"},
    {"id": "structure", "step": 3, "label": "结构还原",   "status": "ok",
     "ms": 0,     "detail": {"table_count": 1, "cells_total": 108, "ragged": 0, "reading_order": "..."},
                  "tables": [{"order": 1, "rows": 27, "cols": 4, "cells": [{"row": 1, "col": 1, "value": "C1"}]}]},
    {"id": "semantic",  "step": 4, "label": "语义结构化", "status": "ok",
     "ms": 22873, "detail": {"mode": "llm", "note": "model=deepseek-v4.1-flash-1017"},
                  "json": {"document_type": "技术手册", "title": "PAN1323ETU - DESIGN GUIDE",
                           "sections": [], "tables": [], "metrics": []}}
  ],
  "markdown": "…前 12000 字…"
}
```

`status` 取值与前端徽章对应：

| status | 含义 | 前端显示 |
|---|---|---|
| `ok` | 该段正常产出 | 绿色「完成」 |
| `degraded` | 模型/服务不可达，已降级（原因在 `detail.reason`） | 琥珀「降级」 |
| `fallback` | 语义层走了规则抽取 | 琥珀「回退」 |
| `empty` | 版面分析没切出块 | 蓝色「无内容」 |
| `no_table` | 文档里没有可还原的表格（图片常见） | 蓝色「无表格」 |
| `failed` | 该段彻底失败 | 红色「失败」 |

### `GET /api/docai/methods`

返回四段对照表 + 六家厂商的业界做法 + 一句 warning，供「业界方案速览」折叠区渲染。

## 五、实测数据（2026-11-30，本机 `deepseek-v4.1-flash-1017`）

### PDF（3.5 KB 技术手册单页，含 27×4 表格）

| 段 | 耗时 | 产物 |
|---|---|---|
| ① 版面分析 | 0 ms | 15 块（正文 ×14 / 表格 ×1）；表格占 74.6% 1362 字；标题层级 H0 |
| ② 文字识别 | 1.0 s | mineru，1853 字，2 页 |
| ③ 结构还原 | 0 ms | 1 表 27×4，108 cells，`ragged=0`「结构稳定」 |
| ④ 语义结构化 | 22.9 s | `document_type=技术手册`、`title=PAN1323ETU - DESIGN GUIDE` |
| **合计** | **21.8 s** | 首版 38 s，压缩输入 6000→3500 字后稳定在 20 s 上下 |

### 图片（116 KB 产品照片，三个贴片电阻）

| 段 | 耗时 | 产物 |
|---|---|---|
| ① 版面分析 | 0 ms | 1 块（paragraph），129 字 |
| ② 文字识别 | 38.1 s | `vision:deepseek-v4.1-flash-1017`，输出 `TYPE/LAYOUT/CONTENT/KEYS` 四段 |
| ③ 结构还原 | 0 ms | `no_table`（图里没有表，靠视觉模型自己吐管道表，无 cell 级保证） |
| ④ 语义结构化 | 25.8 s | `document_type=产品照片`，3 条 key_points |
| **合计** | **58.2 s** | 瓶颈是视觉模型首 token 延迟，非本服务可控 |

**耗时说明**：语义阶段在 11 s ~ 56 s 之间飘，是网关排队导致的，`thinking={"type":
"disabled"}` 已生效（实测 reasoning_tokens 归零）。所以给语义层加了 45 s 硬超时
（`WEBAPP_DOCAI_SEM_TIMEOUT`），超时即降级规则抽取并把原因写进 `detail.note`——
宁可给一个标了 `mode=rule` 的骨架，也不要让页面挂在加载动画上。
实测踩到过一次 30 s 超时降级（页面显示「回退 / llm 不可用（TimeoutError），规则抽取」），
说明兜底路径确实会走到，不是写了不用。

## 六、踩坑记录

| 现象 | 根因 | 修法 |
|---|---|---|
| 整站 JS 崩、`switchView` 不可用 | `app.js` 的 `LOADERS` 里写 `docai: loadDocaiMethods`，在顶层立即求值，而函数定义在 docai.js（后加载）→ TDZ `ReferenceError` | 改成 `docai: () => loadDocaiMethods()` 延迟解析。**跨文件注册表一律用箭头函数** |
| 语义抽取只返回半截 JSON | `providers.complete()` 默认 `max_tokens=256` | 显式传 900 |
| 表格单元格显示 `C6&lt;br>R180` | MinerU 输出的已是转义实体，前端又 esc 一次 | 后端 `_clean_cell()`：循环 `html.unescape()`（实测转义深度有 1 层和 2 层两种）+ `<br>` 折空格 + 压空白 |
| 修了单元格，页面还是 `C6&lt;br>R180` | 前端表格渲染用的是 `tables[i].markdown`，而后端拼这个字段时用的是**原始行** `raw`，绕过了 `_clean_cell()` | 后端改用清洗后的行重建 markdown。**同一个值有两条出口时，清洗必须在唯一的源头做** |
| 图片上传后模型回「不支持多模态输入」 | multipart 上传时 `content_type` 是 `application/octet-stream`，data URL 拼成 `data:application/octet-stream;base64,…`，网关不报错、模型当没收到图 | `MIME_BY_EXT` 按扩展名推 MIME，`_vision_mime()` 兜底 `image/png` |
| 容器起不来，`NameError: name 'os' is not defined` | 新增 `SEM_TIMEOUT` 用了 `os.getenv` 但文件没 import os | 补 `import os`（本地语法检查用 `ast.parse` 查不出来，必须真启动） |

## 七、已知不足

| 不足 | 影响 | 打算 |
|---|---|---|
| ①③ 是规则级，不是版面模型 | 无边框扫描表、多栏排版、跨页合并单元格都还原不出 | 接 MinerU 的 bbox 输出做真版面树；短期在页面文案里明确标注边界，不吹 |
| 图片路径的表格无 cell 级保证 | 图里是表格时，结构全靠模型自己吐管道表，行列错了没人知道 | 图片分支也过一次 `extract_tables()`，若模型吐了管道表就能做 cell 级校验 |
| 图片路径 58 s | 视觉模型首 token 延迟，演示观感差 | 换更快的视觉模型，或先出识别结果再异步补语义 |
| 语义 schema 固定 | 不同文档类型（报价单/图纸）需要不同字段 | 按 `document_type` 分派 schema，或允许上传时选模板 |
