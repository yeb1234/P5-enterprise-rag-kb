# Industrial-Instruction 基准落地与检索收敛

用真实工业技术报告验证 P5F 检索链路，目标是回答一个问题：
**这套检索栈换到制造业语料上，还能不能站住；如果能，每一步值多少分。**

基准来自 [`parssky/industrial-instruction`](https://github.com/parssky/industrial-instruction)
（arXiv:2608.22817），语料是 Panasonic 公开技术文档。

## 一、基准是什么

| 组成 | 规模 | 说明 |
|---|---|---|
| 源语料 | 906 份文档 / 7,525 页 | Panasonic 公开技术文档（PDF） |
| 检索语料 | `pana_v0_0` | 页级 Markdown 抽取（Dots.OCR），含表格 |
| 测试集 | `pana_qa_v1` test：1,000 题 | 多选题，A–F 选项，42.3% 是多选 |
| 训练集 | 12,557 题 | 本项目不使用（不做微调） |
| 题目关系 | 5 类（r0–r4） | 无关检索 / 单·多文档支撑 / 单·多文档答案 |

每题字段：`question`（题干 + 选项内联）、`answer`（正确选项字母列表）、`documents`（生成时检索到的源段落）。

评测口径是 **Set-Match Accuracy / F1 / Jaccard**（多选题按集合算，不是 exact match）。

## 二、数据获取与预处理

### 三个坑，都会让后面的数字失真

**1. config 名与文档不符。** HuggingFace 页面写的是 `panasonic_qa_v1` / `corpus_panasonic_md_v0_1`，
实际只注册了两个 config：`pana_qa_v1`、`pana_qa_claude_v1`。用页面上的名字会直接报
`BuilderConfig not found`。**页面文案里宣传的 `corpus_panasonic_md_v0_1` 根本没有发布**，
可用的语料只有 `pana_v0_0`。

**2. 直连 HuggingFace 在国内不可用**（SSL 握手被拦）。走 `HF_ENDPOINT=https://hf-mirror.com` 即可。

**3. 语料里 99% 的体积是内联 base64 图片。** 原始 `pana_v0_0` 是 990MB，
其中大量页面把整张图 `![](data:image/png;base64,...)` 塞进 Markdown，
单页最大 5,090,002 字符（5MB 一页），p90 达 400KB。

不剥离直接建索引，结果是：向量化成本高两个数量级、单页噪声压倒正文、检索完全失效。
剥离后 **990MB → 13.3MB（-99%）**，页面长度分布才恢复正常：

| | 剥离前 | 剥离后 |
|---|---|---|
| 总字符 | 990.2 MB | 13.3 MB |
| 中位数 | 7,481 | 1,732 |
| p90 | 399,794 | 3,209 |
| p99 | — | 5,085 |
| 最大 | 5,090,002 | 6,792 |

清洗后保留 7,495 页（丢掉的 30 页是纯封面/图片页，正文不足 50 字符）。

### gold 对齐

`documents` 字段与语料页做精确子串匹配（规范化空白后取前 80 字符），
**1,800/1,800 全部命中**，说明 QA 就是从这份语料生成的，可以算精确的检索指标，
不需要人肉标注。

## 三、检索基线：五组对照

统一条件：7,495 页语料，`pana_qa_v1` test 1,000 题，题干喂检索（选项不参与，避免泄露），
chunk 为 800 字符 / overlap 100（共 23,617 块），指标是 Hit@k（top-k 内至少命中一个 gold 页）。

| 方案 | H@1 | H@3 | H@5 | H@10 | H@20 | 延迟/题 |
|---|---|---|---|---|---|---|
| BM25（页级） | 24.9% | 38.3% | 48.0% | 60.3% | 64.2% | 12 ms |
| BM25（chunk 级） | 31.3% | 47.8% | 54.0% | 59.9% | 65.5% | 29 ms |
| bge-m3 向量 | 40.2% | 62.5% | 71.8% | 78.9% | 82.5% | 2.8 ms |
| 混合（等权 RRF） | 41.5% | 56.0% | 63.9% | 68.8% | 75.8% | 36 ms |
| **向量 + 重排** | **47.8%** | **69.1%** | **75.8%** | **80.5%** | 82.5% | 2.8 ms + 0.42 s |

加权融合也试了（向量:词法 = 1:0 / 4:1 / 3:1 / 2:1 / 1:1 / 1:2），**没有任何权重能跑赢纯向量**：

| 权重 | H@1 | H@5 | H@10 | H@20 |
|---|---|---|---|---|
| 纯向量 | 40.2% | 71.8% | 78.9% | 82.5% |
| 4:1 | 38.9% | 67.2% | 76.3% | 82.2% |
| 2:1 | 38.2% | 65.3% | 70.7% | 77.2% |
| 等权 | 38.4% | 64.1% | 68.9% | 75.8% |
| 1:2 | 41.0% | 59.6% | 64.8% | 69.4% |

重排部分：向量 top-20 交 `BAAI/bge-reranker-v2-m3` 精排，1,000 题全部成功，
自适应跳过（margin=0.05）只触发 7.5%，说明这条规则在这个语料上没有误杀。

## 四、三个结论

**1. 瓶颈在语义，不在粒度。**
页级换 chunk 让 H@1 从 24.9% 抬到 31.3%，但 H@10 / H@20 几乎不动（60.3→59.9 / 64.2→65.5）。
粒度只改善「第一名准不准」，改善不了「gold 能不能进候选」。向量把 @20 从 65.5% 推到 82.5%，
这才是真正的缺口所在。

**2. 这条语料上，混合检索是净负收益。**
等权 RRF 让 H@10 从 78.9% 掉到 68.8%。归因清楚：BM25 本身弱（@20 仅 65.5%），
50 条候选里近一半是噪声，把向量的好结果沉下去；加权到 4:1 也只能追到 76.3%，仍不及纯向量。

需要说清边界：这**不代表混合检索没用**，而是说「906 份异质技术文档 + 自然语言题干」这个组合上，
词法没有增量。P5F 主线保留词法门禁的理由是另一件事——它承担的是「明确的人名/型号/编号精确匹配」，
那些查询向量确实弱。两类查询混在一个指标里，容易得出错误结论。

**3. P5F 的默认重排配置在工业语料上依然成立。**
`rerank_depth=20` + external reranker 让 H@1 从 40.2% 抬到 47.8%（+7.6pt），H@5 +4.0pt，
且没有失败、跳过率仅 7.5%。这是把项目现有参数直接搬过来跑的结果，没有为本基准调参。

## 五、口径与局限

**不能和论文数字直接比。** 论文的 42.0%（Qwen 数据）/ 56.4%（Claude 数据）是
**微调 Qwen3-4B-Instruct 之后**的端到端准确率，不是检索指标，也不是"base + RAG"。
本项目不做微调，只测检索层。有意义的对照是论文给的 base model 无 RAG 基线 **28.5%**，
但那个数也是端到端准确率，和本文的 Hit@k 不同量纲，不能并排。

**当前只测了检索，没有测端到端答题。** 下一步是把检索结果喂给模型做 A–F 选择，
算 Set-Match / F1，才能和论文口径对齐。

**单文档题与三文档题差距不大**（向量 H@1：43.8% vs 34.8%），多文档题的难度主要体现在
「要同时命中多篇」，而当前指标是「命中任一」，对多文档题偏宽松。

**未做的消融**：chunk 大小（400 / 1200）、overlap、rerank_depth（10 / 50）、
是否加入 r0–r4 关系分层统计。

## 六、复现

```bash
export HF_ENDPOINT=https://hf-mirror.com
export WEBAPP_DATABASE_URL=postgresql://kb:kb_demo_only@127.0.0.1:5432/kb

python evalfmt/industrial/baseline_bm25.py        # 页级 BM25
python evalfmt/industrial/baseline_bm25_chunk.py  # chunk 级 BM25
python evalfmt/industrial/embed_corpus.py         # 23,617 chunk 向量（断点续跑）
python evalfmt/industrial/retrieval_eval.py       # 向量检索
python evalfmt/industrial/hybrid_eval.py          # 等权 RRF
python evalfmt/industrial/rrf_weights.py          # 加权扫描
python evalfmt/industrial/rerank_eval.py          # 重排
```

产物（`gitignored`，可重建）：`.data/industrial-instruction/` 下的
`corpus_pages_clean.jsonl` / `chunks.jsonl` / `chunk_vectors.npy` / `query_vectors.npy`
以及 `baseline_*.json` 各阶段结果。
