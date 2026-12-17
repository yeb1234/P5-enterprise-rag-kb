# 工业语料基准评测脚本

用 [Industrial-Instruction](https://huggingface.co/datasets/Parssky/industrial-instruction-dataset)
（Panasonic 906 份技术文档 / 7,525 页）验证检索链路。结论与口径见
[`../../../docs/quality/industrial-instruction-benchmark.md`](../../../docs/quality/industrial-instruction-benchmark.md)。

## 跑的顺序

```bash
export HF_ENDPOINT=https://hf-mirror.com          # 直连 HF 在国内不通
export WEBAPP_DATABASE_URL=postgresql://kb:kb_demo_only@127.0.0.1:12505/kb

python evalfmt/industrial/prepare_corpus.py       # 下载 + 剥离 base64 + 落 jsonl
python evalfmt/industrial/baseline_bm25.py        # 页级 BM25
python evalfmt/industrial/baseline_bm25_chunk.py  # chunk 级 BM25
python evalfmt/industrial/embed_corpus.py         # 23,617 chunk 向量（断点续跑）
python evalfmt/industrial/retrieval_eval.py       # 向量检索
python evalfmt/industrial/hybrid_eval.py          # 等权 RRF
python evalfmt/industrial/rrf_weights.py          # 加权扫描
python evalfmt/industrial/rerank_eval.py          # bge-reranker 精排

# 端到端答题（要 LLM key；不传 --llm-* 就用 .env 里的项目配置）
python evalfmt/industrial/mcqa_eval.py            # 带 RAG
python evalfmt/industrial/mcqa_eval.py --no-context --out mcqa_results_norag.jsonl

# 图片资产与图片检索（deepseek-flash 原生支持读图）
python evalfmt/industrial/extract_images.py       # 解码内联 base64 → assets/
python evalfmt/industrial/build_image_qa.py --n 150   # 双模型交叉验证造图依赖题
python evalfmt/industrial/eval_image_qa.py        # 描述索引 vs 文本索引 + 多模态直读
```

## 每个脚本负责什么

| 脚本 | 产出 | 耗时量级 |
|---|---|---|
| `prepare_corpus.py` | `corpus_pages_clean.jsonl` / `qa_test_pana_v1.jsonl` | 下载 ~1GB，几分钟 |
| `baseline_bm25.py` | 页级 Hit@k | 15 秒 |
| `baseline_bm25_chunk.py` | chunk 级 Hit@k | 40 秒 |
| `embed_corpus.py` | `chunk_vectors.npy`（memmap，可续跑） | ~7 分钟 |
| `retrieval_eval.py` | 向量 Hit@k | 1 分钟（含 query 嵌入） |
| `hybrid_eval.py` | 三路对照 | 1 分钟 |
| `rrf_weights.py` | 权重扫描 | 1 分钟 |
| `rerank_eval.py` | 重排前后对照 | ~7 分钟（1,000 次 API） |
| `mcqa_eval.py` | 端到端 Set-Match / F1 / Jaccard | ~7 分钟（877 次 LLM 调用） |
| `extract_images.py` | 9,143 张 PNG + `image_manifest.jsonl` | ~5 分钟，732MB |
| `build_image_qa.py` | 图依赖题 `image_qa.jsonl` | ~15 分钟（150 张 × 2 模型） |
| `eval_image_qa.py` | 描述索引/文本索引检索 + 多模态直读 | ~10 分钟 |

## 图片这条线的两个坑

- **别再把图整段删掉**。`prepare_corpus.py` 早期把 `![alt](data:image/...)` 连图带 alt
  一起换成空串，而 alt 在这批数据里 100% 是空串，等于图片连一点文本残渣都没留。
  要做图片检索，用 `extract_images.py` 先把图落成文件；`corpus_pages_imganchored.jsonl`
  里保留 `![图N](asset:...)` 占位符，至少有锚点可追溯。
- **读图必须显式关思考**。`deepseek-flash` 默认思考模式下，`max_tokens` 会被
  `reasoning_content` 吃光，返回 `finish_reason="length"` 且 `content` 为空——
  看起来像"模型不会看图"，实际是正文还没轮到生成。`build_image_qa.py` 与
  `eval_image_qa.py` 的 `call_vision` 都已写死 `thinking={"type":"disabled"}`。

## 注意

- **不要跳过 `prepare_corpus.py`**。原始语料 99% 的体积是内联 base64 图片（单页最大 5MB），
  不剥离直接向量化，成本和噪声都会失控。
- `chunk_vectors.npy` 是 `np.memmap` 落的**裸二进制**，没有 `.npy` 头，
  读取必须按 `(n, dim)` 手动构造 memmap，不能用 `np.load`。
- 所有产物落在 `.data/industrial-instruction/`（已被 `.gitignore` 覆盖），可随时重算。
- `mcqa_eval.py` 会先洗评测集（剔除无选项与 gold 污染的题，877/1,000 有效），
  失败题不落盘、限流退避重试；换模型用 `--llm-base/--llm-model/--llm-key`，
  不要改 `.env`，否则会污染主服务的配置。
- 官方 DeepSeek 必须让 `thinking_disabled=True`（脚本里写死）。实测关掉思考档反而
  只输出推理片段（`We need answer only letter...`），`max_tokens=16` 被思考吃光。
