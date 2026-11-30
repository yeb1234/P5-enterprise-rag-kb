# 多模态 × 难度 分层检索基准 v1

在 Panasonic 工业文档语料（7,495 页 / 23,617 块）上，把 Industrial-Instruction 的 1,000 道测试题
按 **gold 页的承载形态** 分层，分别量化「文字 / 表格 / 图片 / 高难度」四条路径的检索准确率与端到端答题准确率。

## 分层规则

| 层 | 含义 | 判据（优先级从高到低） | n |
|---|---|---|---|
| H | 高难度 | gold 页 ≥2（多文档）或 gold 页 > 5,000 字符（长页） | 408 |
| P | 表格 / PDF 结构 | gold 页含 `<table>` | 547 |
| I | 图片 | gold 页含图片占位 `![图](asset:…)` | 35 |
| T | 纯文字 | 其余（单文档、短页、无图表） | 10 |

判据来自页级 Markdown（`corpus_pages_clean.jsonl`）与图片锚定版（`corpus_pages_imganchored.jsonl`），
不是人工标注，可完全复现。

## 脚本

```bash
# 1. 建分层样本集（1000 题 → strata_v1.jsonl）
python eval/benchmarks/multimodal_retrieval/build_strata.py

# 2. 分层检索准确率（向量 vs 向量+重排）
python eval/benchmarks/multimodal_retrieval/eval_retrieval.py

# 3. 端到端答题（deepseek-v4.1-flash 外部网关 + 检索证据）
python eval/benchmarks/multimodal_retrieval/run_gen.py --per-stratum 40 --tag v41-top5 --top-k 5
python eval/benchmarks/multimodal_retrieval/run_gen.py --per-stratum 40 --tag v41-top10 --top-k 10
python eval/benchmarks/multimodal_retrieval/run_gen.py --only-stratum P --per-stratum 40 --tag p-ev600 --evidence-chars 600
```

## 复用前提

- `.data/industrial-instruction/` 下的语料、块、向量、重排顺序已由 `evalfmt/industrial/*` 生成
- `chunk_vectors.npy` 是裸 memmap（无 .npy 头），必须按 `embed_progress.json` 的 shape 读
- 网关调用默认 `thinking={"type":"disabled"}`，否则 `reasoning_content` 会吃光 `max_tokens`
- 429 需要退避重试；并发 6–8 稳定，12 会触发限流

## 口径

- 检索：Hit@k = top-k 内至少命中一个 gold 页；MRR = 首个 gold 页的倒数排名
- 答题：多选题集合完全一致（exact），不看 F1（对多选会被「多选几个」刷高）
- 证据命中：top-k 证据含 gold 页；`exact|hit` = 只统计命中的题，衡量读证据与整合
